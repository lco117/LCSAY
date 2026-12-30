"""本机小模型朗读：日语用 chibi-tts，普通话用 mili-tts。不联网，只用 CPU 一个线程。

两种模型同源，由同一个 Rust 库（`chibi_tts_ffi.dll`，见 scripts/build_tts_native.ps1）来跑。
库随程序带，模型第一次选用时下载。中文模型会把英文单词拆成字母念，见 `fluent`。
"""

from __future__ import annotations

import ctypes
import re
import threading
from collections.abc import Callable, Iterator
from ctypes import POINTER, byref, c_char_p, c_float, c_int32, c_size_t, c_uint32, c_void_p
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from .downloader import download_file
from .i18n import tr
from .paths import model_home, models_dir, require_model_home

DLL = Path(__file__).resolve().parent / "assets" / "chibi_tts_ffi.dll"
WAV_HEADER = 44                             # 库固定返回 44 字节头 + 16 位单声道

#: 我们自己的魔搭仓库，文件平铺；空 = 还没有镜像
MODELSCOPE_REPO = ""
MODELSCOPE_API = "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={path}"

_CHIBI = "simulacra-inc/chibi-tts/resolve/f1d97065f3bd87586e2af41aef24e9acc8569c95/chibi-runtime"
_YOMI = "simulacra-inc/chibi-yomi/resolve/d76d99c3c193db5bdd3086cb1723e80fb70749fd"
_MILI = "kevinzhow/mili-tts/resolve/71f78eee0a7c6c8b4baec279e146149ae69ad8e4"


class ModelFile(NamedTuple):
    name: str
    folder: str                             # HuggingFace 上的仓库、版本和目录
    size: int
    sha256: str


FILES: dict[str, tuple[ModelFile, ...]] = {
    "ja": (
        ModelFile("chibi-tts-int8.gguf", _CHIBI, 5_050_656,
                  "38b778d93e4defa6567f4ecf976be129b7e39ae456b16996d4a2fe670a248b66"),
        ModelFile("chibi-yomi-int4.gguf", f"{_YOMI}/chibi-runtime", 6_764_960,
                  "a3257c28c7c8666c9918bcd59e9865098d94382af58bb515198816bade85a873"),
        ModelFile("words.tsv", _YOMI, 193_974,
                  "81fe65501b38d1428b8b23b721163d4cd80a2add9789f30fa1b66f799c0e5c3e"),
    ),
    "zh": (
        ModelFile("mili-tts-zh-suqing-q8_0.gguf", f"{_MILI}/mili-tts-zh", 5_054_688,
                  "37d2f9f1754fe12b677038dc17d2cbfef2ca4c29d0d1af244312efb31af5c8f0"),
        ModelFile("mili-tts-zh-linxi-q8_0.gguf", f"{_MILI}/mili-tts-zh", 5_054_688,
                  "8896fa5bcf90febedffa89674152c9da0a23a58ae4e03b5997af30d185a0c12e"),
        ModelFile("mili-tts-zh-luchuan-q8_0.gguf", f"{_MILI}/mili-tts-zh", 5_054_688,
                  "4628d5b23f1f43fc59fee7ba1264cd3b62963849cc3648ccb3e2e3e2db86193e"),
        ModelFile("mili-yomi-zh-q8_0.gguf", f"{_MILI}/mili-yomi-zh", 3_003_648,
                  "3b0047ca00e52fbb7b19c74f8d8ccabff23720aa92dfbd1479df695614a54003"),
    ),
}
SIZES = {lang: sum(f.size for f in files) for lang, files in FILES.items()}

#: 语言 → (存进设置的值, 中文文案)；第一个是默认
VOICES = {
    "ja": (("mio", "Mio（声音较高）"), ("yamato", "Yamato（声音较低）")),
    "zh": (("suqing", "苏晴（女声）"), ("linxi", "林溪（女声）"), ("luchuan", "陆川（男声）")),
}

_WORD = re.compile(r"[A-Za-z]{3,}")
_SENTENCE = re.compile(r"[^。！？!?\n]*[。！？!?\n]*")


def lang_of(code: str) -> str:
    """这种语言归哪个模型；都不会说返回空串。粤语不算（只会普通话）。"""
    family = (code or "").lower().split("-")[0]
    return family if family in FILES else ""


def fluent(text: str, lang: str) -> bool:
    """中文模型只会把英文逐个字母念出来：VR、NPC 没事，VRChat、Alex 就听不懂了。"""
    return lang != "zh" or not any(not w.isupper() for w in _WORD.findall(text))


def sentences(text: str) -> list[str]:
    """一句一句合成，第一句好了就能先放。没有字的（只剩标点、表情）不要。"""
    return [part.strip() for part in _SENTENCE.findall(text) if any(c.isalnum() for c in part)]


# ---------------------------------------------------------------- 模型文件
def model_dir() -> Path:
    return model_home("tts", Path(models_dir()) / "tts")


def _present(file: ModelFile) -> bool:
    path = model_dir() / file.name
    return path.is_file() and path.stat().st_size == file.size


def installed(lang: str) -> bool:
    return all(_present(file) for file in FILES[lang])


def urls_for(file: ModelFile) -> list[str]:
    path = f"{file.folder}/{file.name}"
    mirror = ([MODELSCOPE_API.format(repo=MODELSCOPE_REPO, path=file.name)]
              if MODELSCOPE_REPO else [])
    return [*mirror, f"https://hf-mirror.com/{path}", f"https://huggingface.co/{path}"]


def download(lang: str, progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> None:
    """下这种语言缺的文件。中断抛 `DownloadCanceled`，半截 `.part` 留着续传。"""
    require_model_home("tts")
    done = 0
    for file in FILES[lang]:
        if not _present(file):
            def report(have: int, _total: int, base: int = done) -> None:
                if progress is not None:
                    progress(base + have, SIZES[lang])

            download_file(urls_for(file), model_dir() / file.name, size=file.size,
                          sha256=file.sha256, progress=report, cancel=cancel)
        done += file.size


# ---------------------------------------------------------------- 合成
@lru_cache(maxsize=1)
def library() -> Any:
    try:
        lib = ctypes.CDLL(str(DLL))
    except OSError as exc:
        raise RuntimeError(tr("朗读组件缺失，请重新安装 LCSAY")) from exc
    lib.chibi_tts_create.restype = c_void_p
    lib.chibi_tts_create.argtypes = [c_char_p, c_char_p, c_char_p, POINTER(c_void_p)]
    lib.chibi_tts_create_mandarin.restype = c_void_p
    lib.chibi_tts_create_mandarin.argtypes = [c_char_p, c_char_p, POINTER(c_void_p)]
    for speak in (lib.chibi_tts_synthesize_wav, lib.chibi_tts_synthesize_mandarin_wav):
        speak.restype = c_int32
        speak.argtypes = [c_void_p, c_char_p, c_char_p, c_float, c_float, c_uint32,
                          POINTER(c_void_p), POINTER(c_size_t), POINTER(c_void_p)]
    lib.chibi_tts_sample_rate.restype = c_int32
    lib.chibi_tts_sample_rate.argtypes = [c_void_p]
    for free, args in ((lib.chibi_tts_free_buffer, [c_void_p, c_size_t]),
                       (lib.chibi_tts_free_string, [c_void_p]),
                       (lib.chibi_tts_destroy, [c_void_p])):
        free.restype = None
        free.argtypes = args
    return lib


class SmallVoice:
    """装着一个声音。换语言或换声音时先放掉旧的（每个约 35 MB 内存）。只在朗读线程里用。"""

    def __init__(self, lib: Callable[[], Any] = library) -> None:
        self._lib = lib
        self._key: tuple[str, str] | None = None
        self._handle: int | None = None

    def close(self) -> None:
        if self._handle:
            self._lib().chibi_tts_destroy(self._handle)
        self._handle = self._key = None

    def stream(self, text: str, lang: str, voice: str,
               rate: float = 1.0) -> Iterator[tuple[np.ndarray, int]]:
        if not installed(lang):
            raise RuntimeError(tr("朗读模型还没下载"))
        names = [value for value, _label in VOICES[lang]]
        voice = voice if voice in names else names[0]
        self._load(lang, voice)
        for part in sentences(text):
            yield self._say(part, lang, voice, rate)

    def _load(self, lang: str, voice: str) -> None:
        if self._key == (lang, voice):
            return
        self.close()
        lib, error, home = self._lib(), c_void_p(), model_dir()

        def path(name: str) -> bytes:
            return str(home / name).encode("utf-8")

        if lang == "ja":
            handle = lib.chibi_tts_create(path("chibi-tts-int8.gguf"),
                                          path("chibi-yomi-int4.gguf"), path("words.tsv"),
                                          byref(error))
        else:
            handle = lib.chibi_tts_create_mandarin(path(f"mili-tts-zh-{voice}-q8_0.gguf"),
                                                   path("mili-yomi-zh-q8_0.gguf"), byref(error))
        if not handle:
            raise RuntimeError(self._message(error))
        self._handle, self._key = handle, (lang, voice)

    def _say(self, text: str, lang: str, voice: str, rate: float) -> tuple[np.ndarray, int]:
        lib = self._lib()
        speak = (lib.chibi_tts_synthesize_wav if lang == "ja"
                 else lib.chibi_tts_synthesize_mandarin_wav)
        data, size, error = c_void_p(), c_size_t(), c_void_p()
        code = speak(self._handle, text.encode("utf-8"), voice.encode("ascii"), rate, 0.0, 0,
                     byref(data), byref(size), byref(error))
        if code != 0 or not data.value:
            raise RuntimeError(self._message(error))
        try:
            raw = ctypes.string_at(data.value, size.value)
        finally:
            lib.chibi_tts_free_buffer(data, size)
        pcm = np.frombuffer(raw, dtype="<i2", offset=WAV_HEADER).astype(np.float32) / 32768.0
        return pcm, int(lib.chibi_tts_sample_rate(self._handle))

    def _message(self, error: c_void_p) -> str:
        if not error.value:
            return "chibi-tts"
        text = ctypes.string_at(error.value).decode("utf-8", "replace")
        self._lib().chibi_tts_free_string(error)
        return text
