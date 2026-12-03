"""实测「说完 → chatbox 报文到达」的耗时。

用法：
    python scripts/bench_chatbox.py            # 每组 10 次
    python scripts/bench_chatbox.py --repeat 3

计时从整段音频交给识别开始（= 热键模式下按下结束键），到本机 UDP 端口收到
/chatbox/input 报文为止：识别 + 默认端点翻译 + OSC 发送。不含 VAD 静音等待、
气泡节流和 VRChat 自己的渲染。报文发到临时端口，不会打扰正在运行的 VRChat。
需要已下载识别模型，并且能联网访问默认翻译端点。
"""

from __future__ import annotations

import argparse
import socket
import statistics
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench import WAV, _read_wav

from lcsay.asr import Qwen3ASR
from lcsay.chunking import format_pair
from lcsay.models import qwen3_path
from lcsay.outputs import ChatboxSender, OscConfig
from lcsay.settings import ENGINE_PRESETS
from lcsay.translator import LLMTranslator, TranslatorConfig


def _first_sentence(pcm: np.ndarray, rate: int) -> np.ndarray:
    """在音频中段最安静处切一刀，得到只有第一句话的短样本。"""
    hop = rate // 20
    rms = np.array([np.sqrt(np.mean(pcm[i:i + hop] ** 2)) for i in range(0, len(pcm) - hop, hop)])
    low, high = int(len(rms) * 0.3), int(len(rms) * 0.8)
    return pcm[:(low + int(np.argmin(rms[low:high]))) * hop]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=10)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    model = qwen3_path()
    if model is None:
        print("没有找到识别模型，先跑 lcsay --fetch-model")
        return 1
    pcm, seconds = _read_wav(WAV)
    rate = round(len(pcm) / seconds)
    clips = [_first_sentence(pcm, rate), pcm]
    preset = ENGINE_PRESETS["index"]

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(5)
    sender = ChatboxSender(OscConfig(host="127.0.0.1", port=sock.getsockname()[1]))

    print("| ASR | Pair | Audio | ASR median | Translate median | Total median | Min / max |")
    print("|---|---|---|---|---|---|---|")
    for backend in ("vulkan", "cpu"):
        asr = Qwen3ASR(str(model), backend=backend)
        asr.warmup(1.0)
        for target in ("en", "ja"):
            translator = LLMTranslator(TranslatorConfig(
                base_url=preset["base_url"], model=preset["model"],
                api_key=preset["api_key"], user_agent=preset["user_agent"],
                source_lang="zh", target_lang=target, bili_mode=True,
            ))
            translator.warmup(5.0)
            for clip in clips:
                asr.transcribe(clip)
                rows = []
                for _ in range(max(1, args.repeat)):
                    start = time.perf_counter()
                    text = asr.transcribe(clip).text.strip()
                    recognized = time.perf_counter()
                    source, translated = translator.translate_batch([text])[0]
                    done = time.perf_counter()
                    sender.send(format_pair(translated, source))
                    sock.recvfrom(4096)
                    end = time.perf_counter()
                    rows.append((recognized - start, done - recognized, end - start))
                    time.sleep(0.8)
                asr_s, mt_s, total = (list(column) for column in zip(*rows, strict=True))
                print(f"| {backend} | zh->{target} | {len(clip) / rate:.1f} s "
                      f"| {statistics.median(asr_s):.2f} s | {statistics.median(mt_s):.2f} s "
                      f"| {statistics.median(total):.2f} s "
                      f"| {min(total):.2f} / {max(total):.2f} s |", flush=True)
            translator.close()
        asr.close()
    sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
