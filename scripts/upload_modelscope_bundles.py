"""把几组小模型和 Cohere 2 Nano 原样镜像到魔搭（Qwen3-ASR 用 upload_modelscope.py）。

文件清单、大小和 SHA-256 都取自程序里钉的值，对不上就不传；说明页也由清单生成。
Token 的取法同 upload_modelscope.py。

    python scripts/upload_modelscope_bundles.py tts 模型文件夹 --dry-run
    python scripts/upload_modelscope_bundles.py speaker 模型文件夹
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from upload_modelscope import resolve_token, say, sha256_of, whoami  # noqa: E402

from lcsay import speaker_models, tts_local  # noqa: E402
from lcsay.models import COHERE_NANO  # noqa: E402

EXTRA = ROOT / "docs" / "modelscope" / "bundles"


@dataclass(frozen=True)
class Bundle:
    repo: str
    title: str
    task: str
    sources: tuple[str, ...]
    files: tuple[tuple[str, int, str], ...]      # 文件名、字节数、SHA-256
    notices: tuple[str, ...] = ()


def _url_name(url: str) -> str:
    return url.rsplit("/", 1)[1]


BUNDLES = {
    "tts": Bundle(
        "lcsay-tts", "本机小模型朗读：chibi-tts（日语）与 mili-tts（普通话）", "text-to-speech",
        ("chibi-tts：https://huggingface.co/simulacra-inc/chibi-tts（Apache-2.0）",
         "chibi-yomi 与 words.tsv：https://huggingface.co/simulacra-inc/chibi-yomi（Apache-2.0）",
         "mili-tts 与 mili-yomi-zh：https://huggingface.co/kevinzhow/mili-tts"
         "（Apache-2.0，声明见 mili-tts-NOTICE.txt）"),
        tuple((f.name, f.size, f.sha256) for files in tts_local.FILES.values() for f in files),
        ("mili-tts-NOTICE.txt",)),
    "speaker": Bundle(
        "lcsay-speaker-models", "说话人识别：CAM++ 声纹与 pyannote 分段模型（ONNX）",
        "speaker-verification",
        ("CAM++（3D-Speaker）：https://github.com/modelscope/3D-Speaker（Apache-2.0）",
         "pyannote segmentation-3.0：https://huggingface.co/pyannote/segmentation-3.0"
         "（MIT，全文见 pyannote-LICENSE.txt）",
         "ONNX 文件取自 sherpa-onnx 发布页：https://github.com/k2-fsa/sherpa-onnx/releases"),
        (*((_url_name(m.url), m.size, m.sha256) for m in speaker_models.EMBED_MODELS.values()),
         (_url_name(speaker_models.SEG_URL), speaker_models.SEG_ARCHIVE_SIZE,
          speaker_models.SEG_ARCHIVE_SHA256)),
        ("pyannote-LICENSE.txt",)),
    "cohere-nano": Bundle(
        "cohere-transcribe-2.0-nano-gguf", "Cohere Transcribe 2.0 Nano（GGUF，Q8_0）",
        "automatic-speech-recognition",
        ("GGUF 转换与量化（handy-computer）："
         "https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf（Apache-2.0）",
         "基础模型：https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano（Apache-2.0）"),
        ((COHERE_NANO.file, COHERE_NANO.size, COHERE_NANO.sha256),)),
}


def card(bundle: Bundle) -> str:
    rows = "\n".join(f"| `{name}` | {size} | `{sha}` |" for name, size, sha in bundle.files)
    sources = "\n".join(f"- {line}" for line in bundle.sources)
    return f"""---
license: apache-2.0
pipeline_tag: {bundle.task}
tags:
  - lcsay-mirror
---

# {bundle.title}（LCSAY 国内加速镜像）

> **这不是我们的模型。** 本仓库只是 [LCSAY](https://github.com/lco117/LCSAY) 的下载镜像，
> 把上游文件原样放到国内，没有重新量化、微调或改名。LCSAY 与上游作者没有从属或背书关系。

## 来源与许可

{sources}

Apache-2.0 全文见 `LICENSE`。按“现状”提供，不附带任何担保。

## 文件

| 文件 | 大小（字节） | SHA-256 |
|---|---|---|
{rows}
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="把一组模型原样镜像到魔搭")
    parser.add_argument("bundle", choices=BUNDLES)
    parser.add_argument("folder", type=Path, help="放着这组文件的文件夹")
    parser.add_argument("--dry-run", action="store_true", help="只核对，不上传")
    args = parser.parse_args()
    bundle = BUNDLES[args.bundle]
    with tempfile.TemporaryDirectory(prefix="lcsay-ms-", dir=args.folder) as temp:
        stage = Path(temp)
        for name, size, sha in bundle.files:
            source = args.folder / name
            if source.stat().st_size != size or sha256_of(source) != sha:
                raise SystemExit(f"{name} 和程序里钉的大小或 SHA-256 不一致，拒绝上传")
            (stage / name).hardlink_to(source)
        (stage / "README.md").write_text(card(bundle), encoding="utf-8", newline="\n")
        shutil.copy2(ROOT / "docs" / "modelscope" / "LICENSE", stage / "LICENSE")
        for name in bundle.notices:
            shutil.copy2(EXTRA / name, stage / name)
        say(f"核对通过：{', '.join(sorted(p.name for p in stage.iterdir()))}")
        if args.dry_run:
            return 0
        from modelscope.hub.api import HubApi

        token = resolve_token(None)
        repo = f"{whoami(token)}/{bundle.repo}"
        api = HubApi()
        api.login(token)
        if not api.repo_exists(repo, token=token):
            api.create_model(repo, visibility=5, license="Apache License 2.0")
        api.upload_folder(repo_id=repo, folder_path=stage, path_in_repo="", token=token,
                          commit_message="mirror of upstream files (unmodified)")
        say(f"上传完成：https://www.modelscope.cn/models/{repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
