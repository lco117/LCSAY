"""实测数据采集：把本机各条路径真跑一遍，打印 Markdown 表格。

用法：
    python scripts/bench.py                 # 全跑（ASR 5 次、翻译 11 次）
    python scripts/bench.py --quick         # ASR 3 次、翻译 5 次
    python scripts/bench.py --json out.json # 同时落一份 JSON

测的是什么：
- VAD：Silero v4 ONNX 在 CPU 上每 512 采样点的耗时，换算成实时倍率。
- ASR：cpu 与 vulkan 两个后端的模型加载、首次推理（含着色器编译）、稳态 RTF。
- 翻译：Index-Translate（B 站默认端点）的握手、冷启动首句、热连接稳态往返。
- 端到端：6.86 s 音频 → ASR → 翻译，串起来一次的真实耗时。

只读本机环境，不改配置、不写用户数据目录。
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lcsay.settings import ENGINE_PRESETS  # noqa: E402

WAV = ROOT / "tests" / "assets" / "zh_test.wav"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _nvidia_vram_mb() -> int | None:
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    try:
        out = subprocess.run(
            [exe, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW,
        )
        return int(out.stdout.strip().splitlines()[0])
    except Exception:  # noqa: BLE001
        return None


def _read_wav(path: Path) -> tuple[np.ndarray, float]:
    with wave.open(str(path)) as w:
        frames = w.readframes(w.getnframes())
        rate = w.getframerate()
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return pcm, len(pcm) / rate


def _stats(values: list[float]) -> dict:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        "median": statistics.median(values),
        "mean": statistics.fmean(values),
        "min": ordered[0],
        "max": ordered[-1],
        "p95": ordered[max(0, int(round(len(ordered) * 0.95)) - 1)],
    }


def _env() -> dict:
    info = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu": platform.processor() or platform.machine(),
    }
    try:
        import transcribe_cpp

        info["transcribe_cpp"] = getattr(transcribe_cpp, "__version__", "?")
    except Exception:  # noqa: BLE001
        info["transcribe_cpp"] = "missing"
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW,
        )
        info["gpu"] = " / ".join(x.strip() for x in out.stdout.strip().splitlines() if x.strip())
    except Exception:  # noqa: BLE001
        info["gpu"] = "unknown"
    return info


def bench_vad(seconds: float = 10.0) -> dict:
    """Silero VAD v4：每帧 512 采样点的耗时，换算成「多少倍实时」。"""
    from lcsay.vad import BLOCK_SAMPLES, SAMPLE_RATE, SileroVadModel, default_model_path

    model = SileroVadModel(default_model_path())
    pcm, _ = _read_wav(WAV)
    need = int(seconds * SAMPLE_RATE)
    while len(pcm) < need:
        pcm = np.concatenate([pcm, pcm])
    pcm = pcm[:need]
    blocks = len(pcm) // BLOCK_SAMPLES
    frames = [pcm[i * BLOCK_SAMPLES:(i + 1) * BLOCK_SAMPLES] for i in range(blocks)]
    for frame in frames[:5]:          # 预热：避开首次 ONNX 图调度
        model.probability(frame)
    t0 = time.perf_counter()
    for frame in frames:
        model.probability(frame)
    dt = time.perf_counter() - t0
    audio_seconds = blocks * BLOCK_SAMPLES / SAMPLE_RATE
    return {
        "blocks": blocks,
        "audio_seconds": audio_seconds,
        "total_seconds": dt,
        "per_block_ms": dt / blocks * 1000.0,
        "cost_per_audio_second_ms": dt / audio_seconds * 1000.0,
        "realtime_factor": audio_seconds / dt,
    }


def bench_asr(backend: str, repeat: int) -> dict:
    from lcsay.asr import Qwen3ASR
    from lcsay.models import qwen3_path

    found = qwen3_path()
    if found is None:
        return {"backend": backend, "error": "本机没有 Qwen3-ASR 模型文件"}
    pcm, audio_seconds = _read_wav(WAV)

    vram_before = _nvidia_vram_mb()
    t0 = time.perf_counter()
    asr = Qwen3ASR(str(found), backend=backend)
    load_seconds = time.perf_counter() - t0
    vram_loaded = _nvidia_vram_mb()

    warmup = asr.warmup(1.0)              # 首次推理含着色器编译
    first = asr.transcribe(pcm)
    times, texts = [first.infer_seconds], [first.text]
    for _ in range(max(0, repeat - 1)):
        result = asr.transcribe(pcm)
        times.append(result.infer_seconds)
        texts.append(result.text)
    vram_peak = _nvidia_vram_mb()
    asr.close()

    stats = _stats(times[1:] or times)
    median = stats["median"] if stats else 0.0
    return {
        "backend": backend,
        "model": found.name,
        "model_mb": round(found.stat().st_size / 1024 / 1024, 1),
        "audio_seconds": audio_seconds,
        "load_seconds": load_seconds,
        "warmup_seconds": warmup,
        "first_infer_seconds": first.infer_seconds,
        "runs": len(times),
        "median_seconds": median,
        "min_seconds": stats.get("min") if stats else None,
        "max_seconds": stats.get("max") if stats else None,
        "rtf_median": median / audio_seconds if audio_seconds else 0.0,
        "x_realtime": audio_seconds / median if median else 0.0,
        "vram_before_mb": vram_before,
        "vram_loaded_mb": vram_loaded,
        "vram_peak_mb": vram_peak,
        # cpu 后端不碰显存：nvidia-smi 的差值只是别的进程的噪声，按 0 计
        "vram_delta_mb": 0 if backend == "cpu" else (
            vram_peak - vram_before
            if (vram_peak is not None and vram_before is not None) else None),
        "text": (texts[0] if texts else "")[:60],
        "texts_identical": len(set(texts)) <= 1,
    }


SENTENCES = ["今天天气不错，我们一起打游戏吧。", "这句是用来测往返延迟的。"]


def bench_translator(repeat: int, pairs: list[tuple[str, str]]) -> dict:
    from lcsay.translator import LLMTranslator, TranslatorConfig

    preset = ENGINE_PRESETS["index"]
    results = []
    for source_lang, target_lang in pairs:
        tr = LLMTranslator(TranslatorConfig(
            base_url=preset["base_url"], model=preset["model"],
            api_key=preset["api_key"], user_agent=preset["user_agent"],
            source_lang=source_lang, target_lang=target_lang, bili_mode=True,
        ))
        handshake = tr.warmup(5.0)
        t0 = time.perf_counter()
        first = tr.translate_batch([SENTENCES[0]])
        cold = time.perf_counter() - t0
        times = []
        for i in range(repeat):
            t0 = time.perf_counter()
            tr.translate_batch([SENTENCES[i % len(SENTENCES)]])
            times.append(time.perf_counter() - t0)
        tr.close()
        stats = _stats(times)
        results.append({
            "pair": f"{source_lang}->{target_lang}",
            "handshake_seconds": handshake,
            "cold_first_seconds": cold,
            "runs": len(times),
            "median_seconds": stats["median"] if stats else None,
            "min_seconds": stats.get("min"),
            "max_seconds": stats.get("max"),
            "p95_seconds": stats.get("p95"),
            "p50_seconds": stats.get("median"),
            "sample": first[0][1] if first else "",
        })
    return {"endpoint": preset["base_url"], "model": preset["model"], "pairs": results}


def bench_pipeline(backends: list[str]) -> list[dict]:
    from lcsay.asr import Qwen3ASR
    from lcsay.models import qwen3_path
    from lcsay.translator import LLMTranslator, TranslatorConfig

    found = qwen3_path()
    if found is None:
        return []
    pcm, audio_seconds = _read_wav(WAV)
    preset = ENGINE_PRESETS["index"]
    out = []
    for backend in backends:
        asr = Qwen3ASR(str(found), backend=backend)
        asr.warmup(1.0)
        tr = LLMTranslator(TranslatorConfig(
            base_url=preset["base_url"], model=preset["model"],
            api_key=preset["api_key"], user_agent=preset["user_agent"],
            bili_mode=True, source_lang="zh", target_lang="ja",
        ))
        tr.warmup(5.0)
        t0 = time.perf_counter()
        result = asr.transcribe(pcm)
        t_asr = time.perf_counter() - t0
        sentence = (result.text or "").strip() or SENTENCES[0]
        t0 = time.perf_counter()
        pairs = tr.translate_batch([sentence])
        t_mt = time.perf_counter() - t0
        asr.close()
        tr.close()
        out.append({
            "backend": backend,
            "audio_seconds": audio_seconds,
            "asr_seconds": t_asr,
            "translate_seconds": t_mt,
            "total_seconds": t_asr + t_mt,
            "total_rtf": (t_asr + t_mt) / audio_seconds,
            "recognized": (result.text or "")[:60],
            "translated": (pairs[0][1] if pairs else "")[:60],
        })
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--json", default="")
    parser.add_argument("--skip-translator", action="store_true")
    parser.add_argument("--skip-asr", action="store_true")
    args = parser.parse_args()

    repeat_asr = 3 if args.quick else 5
    repeat_mt = 5 if args.quick else 11
    report: dict = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "env": _env()}

    print("## 环境\n")
    for key, value in report["env"].items():
        print(f"- `{key}`: {value}")
    print()

    print("## VAD（Silero VAD v4 ONNX，CPU 单线程）\n")
    vad = bench_vad()
    report["vad"] = vad
    print(f"- 每帧 512 采样点（32 ms）耗时 **{vad['per_block_ms']:.3f} ms**")
    print(f"- 处理 1 秒音频耗时 **{vad['cost_per_audio_second_ms']:.1f} ms**"
          f"（约 {vad['realtime_factor']:.0f}× 实时）\n")

    if not args.skip_asr:
        print("## ASR（Qwen3-ASR 0.6B Q8_0，6.86 s 中文音频）\n")
        print("| 后端 | 模型加载 | 预热(首次推理) | 稳态中位 | RTF | 相对实时 | 显存增量 |")
        print("|---|---|---|---|---|---|---|")
        rows = []
        for backend in ("cpu", "vulkan"):
            try:
                row = bench_asr(backend, repeat_asr)
            except Exception as exc:  # noqa: BLE001
                row = {"backend": backend, "error": f"{type(exc).__name__}: {exc}"}
            rows.append(row)
            if "error" in row:
                print(f"| {backend} | — | — | — | — | — | {row['error']} |")
                continue
            vram = row["vram_delta_mb"]
            print(f"| {backend} | {row['load_seconds']:.2f} s | {row['warmup_seconds']:.2f} s | "
                  f"**{row['median_seconds']:.3f} s** | {row['rtf_median']:.3f} | "
                  f"{row['x_realtime']:.1f}× | "
                  f"{f'{vram} MB' if vram is not None else 'n/a'} |")
        report["asr"] = rows
        print()

    if not args.skip_translator:
        print("## 翻译（Index-Translate，B 站默认端点）\n")
        mt = bench_translator(repeat_mt, [("zh", "ja"), ("zh", "en")])
        report["translator"] = mt
        print("| 语言对 | 握手 GET /models | 冷启动首句 | 热连接中位 | 最小 | 最大 | p95 |")
        print("|---|---|---|---|---|---|---|")
        for row in mt["pairs"]:
            print(f"| {row['pair']} | {row['handshake_seconds']:.2f} s | "
                  f"{row['cold_first_seconds']:.2f} s | **{row['median_seconds']:.2f} s** | "
                  f"{row['min_seconds']:.2f} s | {row['max_seconds']:.2f} s | "
                  f"{row['p95_seconds']:.2f} s |")
        for row in mt["pairs"]:
            print(f"\n- `{row['pair']}` 样例：{row['sample']}")
        print()

        print("## 端到端（6.86 s 音频 → ASR → 翻译，各一次）\n")
        pipe = bench_pipeline(["cpu", "vulkan"])
        report["pipeline"] = pipe
        if pipe:
            print("| ASR 后端 | 识别 | 翻译 | 合计 | 端到端 RTF |")
            print("|---|---|---|---|---|")
            for row in pipe:
                print(f"| {row['backend']} | {row['asr_seconds']:.2f} s | "
                      f"{row['translate_seconds']:.2f} s | **{row['total_seconds']:.2f} s** | "
                      f"{row['total_rtf']:.3f} |")
            for row in pipe:
                print(f"\n- `{row['backend']}`：{row['recognized']} → {row['translated']}")
        print()

    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        print(f"\nJSON 已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
