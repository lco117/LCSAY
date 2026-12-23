"""密钥加密、目录权限、音效解码与设备选择、OCR 字符表、在线朗读：出错分支。

icacls / whoami / DPAPI / 声卡全部换成假的，不改真实权限、不出声。
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import ocr_models, secrets, soundpad, tts_online, tts_route


# ---------------------------------------------------------------- 密钥和权限
def test_protect_failures(monkeypatch):
    monkeypatch.setattr(secrets, "encrypt_available", lambda: True)

    def broken(*_a):
        raise OSError("dpapi")

    monkeypatch.setattr(secrets, "_crypt", broken)
    told: list = []

    def handler(message):
        told.append(message)
        raise RuntimeError("界面已经关了")

    monkeypatch.setattr(secrets, "_FAILURE_HANDLER", handler)
    assert secrets.protect("key") == "" and told
    assert secrets.unprotect(secrets.PREFIX + "!!!") == ""
    monkeypatch.setattr(secrets, "encrypt_available", lambda: False)
    assert secrets.protect("key") == "key"
    assert secrets.unprotect(secrets.PREFIX + "abc") == ""


def test_acl_helpers(monkeypatch, tmp_path):
    code = [1]

    def run(args, **_kw):
        if args[0] == "whoami":
            return SimpleNamespace(stdout='"pc\\user","S-1-5-21-1"\n', returncode=0)
        if code[0] is None:
            raise OSError("no icacls")
        return SimpleNamespace(returncode=code[0], stdout=b"denied", stderr=b"")

    monkeypatch.setattr(secrets.subprocess, "run", run)
    monkeypatch.setattr(secrets, "_SID", None)
    assert secrets.current_user_sid() == "S-1-5-21-1"
    target = tmp_path / "secret.txt"
    target.write_text("x")
    secrets.harden(target, force=True)                  # icacls 失败
    code[0] = None
    secrets.harden(target, force=True)                  # icacls 跑不起来
    code[0] = 0
    secrets.harden(target, force=True)
    secrets.harden(target)                              # 做过了
    secrets.harden(tmp_path)                            # 目录跳过
    secrets.harden(tmp_path / "none")
    assert not secrets.repair_dir(tmp_path / "none")
    assert secrets.repair_dir(tmp_path)
    assert not secrets.replace_keeping_acl(target, tmp_path / "none")

    missing = tmp_path / "gone"
    assert not secrets.ensure_writable(missing)         # 写不了、也修不了
    monkeypatch.setattr(secrets, "repair_dir", lambda _p: True)
    assert not secrets.ensure_writable(missing)         # 说修好了但还是写不了
    monkeypatch.setattr(secrets, "repair_dir", lambda p: missing.mkdir() or True)
    assert secrets.ensure_writable(missing)

    def whoami_broken(*_a, **_k):
        raise OSError

    monkeypatch.setattr(secrets.subprocess, "run", whoami_broken)
    monkeypatch.setattr(secrets, "_SID", None)
    assert secrets.current_user_sid() == ""


# ---------------------------------------------------------------- 音效板
def wave_file(path, seconds=0.1):
    import wave

    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(48000)
        fh.writeframes(b"\x10\x00" * int(48000 * seconds))
    return path


def test_soundpad_import_and_decode(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    good = wave_file(tmp_path / "ok.wav")
    assert soundpad.decode(good).shape[1] == 2
    monkeypatch.setattr(soundpad, "MAX_SECONDS", 0.01)
    with pytest.raises(ValueError):
        soundpad.decode(good)
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"nope")
    added, failed = soundpad.import_files([good, bad, tmp_path / "x.txt"], [])
    assert not added and len(failed) == 3
    fake = lambda _p: np.zeros((480, 2), np.float32)    # noqa: E731
    monkeypatch.setattr(soundpad, "LIMIT", 1)
    added, failed = soundpad.import_files([good, good], [], decoder=fake)
    assert len(added) == 1 and failed

    def no_copy(*_a):
        raise OSError("full")

    monkeypatch.setattr(soundpad.shutil, "copyfile", no_copy)
    assert soundpad.import_files([good], [], decoder=fake)[1]
    soundpad.remove_file(added[0])
    soundpad.remove_file({"file": ""})                  # 删的是目录：只记日志
    assert soundpad.loudness_gain(np.zeros((0, 2), np.float32)) == 1.0
    assert soundpad.loudness_gain(np.zeros((100, 2), np.float32)) == 1.0


def test_soundpad_device_choice(monkeypatch):
    opened: list = []
    fake_sd = SimpleNamespace(OutputStream=lambda **kw: opened.append(kw) or "stream",
                              WasapiSettings=lambda **_kw: "wasapi")
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    long_name = "_SPEAK_APP_LIS_4 (ASIOVADPRO Driver)"
    outputs = [{"name": "喇叭", "index": 1}, {"name": long_name, "index": 3},
               {"name": "CABLE Input", "index": 2}]
    monkeypatch.setattr(tts_route, "wasapi_devices", lambda _kind: outputs)
    monkeypatch.setattr(tts_route, "default_cable", lambda _o: "CABLE Input")
    for name in (soundpad.SYSTEM_DEFAULT, "喇叭", ""):
        assert soundpad.SoundPad._open_device(name, None) == "stream"
    assert opened[-1]["device"] == 2
    soundpad.SoundPad._open_device(long_name[:31], None)       # 设置里存的是截短的名字
    assert opened[-1]["device"] == 3
    with pytest.raises(RuntimeError):
        soundpad.SoundPad._open_device("拔掉了", None)


# ---------------------------------------------------------------- OCR 字符表
def test_ocr_charset_and_download(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    yml = tmp_path / "inference.yml"
    cache = tmp_path / "charset.txt"
    monkeypatch.setattr(ocr_models, "_yml_path", lambda _kind: yml)
    monkeypatch.setattr(ocr_models, "charset_path", lambda: cache)
    assert ocr_models.extract_charset() == []
    yml.write_text("nothing: here\n", encoding="utf-8")
    assert ocr_models.extract_charset() == []
    yml.write_text("x:\n  character_dict:\n  - a\n  - '#'\n  - \"\\\"\"\n  - \u3000\nend: 1\n",
                   encoding="utf-8")
    chars = ocr_models.extract_charset()
    assert chars[0] == "a" and len(chars) == 4 and chars[-1] == "\u3000"
    assert ocr_models.extract_charset() == chars        # 读缓存

    present = tmp_path / "have.bin"
    present.write_bytes(b"12")
    targets = {"a": present, "b": tmp_path / "want.bin"}
    monkeypatch.setattr(ocr_models, "FILES", [("a", "r", "n", 2, "h"), ("b", "r", "m", 3, "h")])
    monkeypatch.setattr(ocr_models, "_target_for", lambda kind, _n: targets[kind])
    monkeypatch.setattr(ocr_models, "require_model_home", lambda _k: None)
    monkeypatch.setattr(ocr_models, "download_file",
                        lambda _u, _t, progress=None, **_k: progress and progress(3, 3))
    seen: list = []
    done = ocr_models.download(lambda have, total: seen.append(have))
    assert done["ok"] and seen == [2, 5]


# ---------------------------------------------------------------- 在线朗读
def test_online_voice_helpers(monkeypatch):
    import edge_tts

    async def voices(**_kw):
        return [{"ShortName": "sw-KE-X", "Locale": "sw-KE"}]

    monkeypatch.setattr(edge_tts, "list_voices", voices)
    monkeypatch.setattr(tts_online, "_edge_cache", [])
    assert tts_online.edge_voice_for("sw") == "sw-KE-X"
    assert tts_online.edge_voice_for("zh", "zh-CN-Me") == "zh-CN-Me"

    async def broken(**_kw):
        raise OSError

    monkeypatch.setattr(edge_tts, "list_voices", broken)
    monkeypatch.setattr(tts_online, "_edge_cache", [])
    assert tts_online.edge_voice_for("sw") == ""

    class Talk:
        chunks: tuple = ()

        def __init__(self, *_a, **_kw):
            pass

        async def stream(self):
            for chunk in self.chunks:
                yield chunk

    monkeypatch.setattr(edge_tts, "Communicate", Talk)
    with pytest.raises(RuntimeError):
        list(tts_online.stream_edge("hi", "v"))
    import miniaudio

    Talk.chunks = [{"type": "audio", "data": b"123"}, {"type": "word"}]
    monkeypatch.setattr(miniaudio, "decode",
                        lambda *_a, **_k: SimpleNamespace(samples=b"\x00\x10" * 2400))
    assert list(tts_online.stream_edge("hi", "v"))

    def get(_url, **_kw):
        raise OSError

    assert tts_online.fish_title("0" * 32, "key", client=SimpleNamespace(get=get)) == ""
    reply = SimpleNamespace(status_code=404)
    assert tts_online.fish_title("0" * 32, "key",
                                 client=SimpleNamespace(get=lambda *_a, **_k: reply)) == ""
    assert tts_online.fish_title("bad", "key") == ""
    monkeypatch.setattr(tts_online, "fish_key", lambda _k: "")
    with pytest.raises(RuntimeError):
        list(tts_online.stream_fish("hi", "", "r", "m"))
    assert tts_online._client("") is tts_online._client("")


def test_fish_key_from_registry(monkeypatch):
    for name in tts_online.FISH_KEY_ENV:
        monkeypatch.delenv(name, raising=False)

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    values = iter([OSError(), ("  from-registry ", 1)])

    def query(_key, _name):
        value = next(values)
        if isinstance(value, Exception):
            raise value
        return value

    fake = SimpleNamespace(HKEY_CURRENT_USER=0, OpenKey=lambda *_a: Key(), QueryValueEx=query)
    monkeypatch.setitem(sys.modules, "winreg", fake)
    found = tts_online.fish_key("")
    assert found in ("from-registry", "")
