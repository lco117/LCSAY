"""扬声器（系统混音）采集能力探测 —— 不装任何新依赖也能跑。

用途：确认这台机器上"哪条输入设备能拿到正在播放的声音"。
  1) 列出所有输入设备，标出疑似系统混音（Stereo Mix / VB-Cable / VoiceMeeter / PC Speaker）；
  2) 逐个录 3 秒，报 RMS 与峰值（播放点东西，有声音的那条 RMS 会明显更高）；
  3) 若已安装 PyAudioWPatch，额外用真正的 WASAPI loopback 枚举一遍。

用法：
  python docs/snippets/loopback_probe.py            # 只列设备
  python docs/snippets/loopback_probe.py --record    # 每个疑似混音设备录 3 秒
  python docs/snippets/loopback_probe.py --record --dev 52
"""
from __future__ import annotations

import argparse
import sys

import numpy as np

MIX_HINTS = ("cable output", "voicemeeter", "stereo mix", "立体声混音",
             "what u hear", "wave out mix", "混音", "loopback", "pc speaker")


def looks_like_mix(name: str) -> bool:
    low = (name or "").lower()
    return any(h in low for h in MIX_HINTS)


def list_inputs() -> list[dict]:
    import sounddevice as sd
    out = []
    for idx, info in enumerate(sd.query_devices()):
        if int(info.get("max_input_channels") or 0) < 1:
            continue
        out.append({
            "index": idx,
            "name": str(info.get("name") or ""),
            "hostapi": str(sd.query_hostapis(info["hostapi"]).get("name") or ""),
            "channels": int(info["max_input_channels"]),
            "samplerate": int(float(info.get("default_samplerate") or 0) or 48000),
        })
    return out


def record_rms(device: int, seconds: float = 3.0) -> dict:
    """按设备原生采样率录一段，返回 RMS / 峰值 / 是否截幅。"""
    import sounddevice as sd
    info = sd.query_devices(device, "input")
    rate = int(float(info.get("default_samplerate") or 0) or 48000)
    ch = max(1, min(2, int(info.get("max_input_channels") or 1)))
    try:
        data = sd.rec(int(seconds * rate), samplerate=rate, channels=ch,
                      dtype="float32", device=device, blocking=True)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    pcm = np.asarray(data, dtype=np.float32).reshape(-1)
    if not pcm.size:
        return {"error": "没采到样本"}
    return {"rms": float(np.sqrt(np.mean(pcm ** 2))),
            "peak": float(np.max(np.abs(pcm))),
            "rate": rate, "channels": ch, "seconds": round(pcm.size / ch / rate, 2)}


def probe_pyaudiowpatch() -> None:
    try:
        import pyaudiowpatch as pa_mod
    except ImportError:
        print(
            "\n[WASAPI loopback] 未安装 PyAudioWPatch；"
            "pip install PyAudioWPatch 后可零配置抓扬声器回环。"
        )
        return
    print("\n[WASAPI loopback] PyAudioWPatch 枚举：")
    pa = pa_mod.PyAudio()
    try:
        wasapi = pa.get_host_api_info_by_type(pa_mod.paWASAPI)
        default_out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        print(f"  默认输出：{default_out['name']}")
        for lb in pa.get_loopback_device_info_generator():
            mark = " <== 与默认输出同名，首选" if default_out["name"] in lb["name"] else ""
            print(f"  #{lb['index']:>3} {lb['name']}  {int(lb['defaultSampleRate'])} Hz"
                  f"  ch={int(lb['maxInputChannels'])}{mark}")
    finally:
        pa.terminate()


def main() -> int:
    try:                       # Windows 控制台默认 cp1252，中文直接炸
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true", help="逐个录制疑似混音设备")
    ap.add_argument("--dev", type=int, default=None, help="只测指定设备 index")
    ap.add_argument("--seconds", type=float, default=3.0)
    args = ap.parse_args()

    inputs = list_inputs()
    print(f"输入设备 {len(inputs)} 个（* = 疑似系统混音）：")
    for d in inputs:
        star = "*" if looks_like_mix(d["name"]) else " "
        print(f" {star} #{d['index']:>3} {d['name'][:56]:<56} {d['hostapi']:<18}"
              f" in {d['channels']}  {d['samplerate']} Hz")

    probe_pyaudiowpatch()

    if not args.record:
        print("\n加 --record 逐个录 3 秒看 RMS（先放点音乐/视频）。")
        return 0

    targets = [args.dev] if args.dev is not None else [
        d["index"] for d in inputs if looks_like_mix(d["name"])]
    if not targets:
        print("\n没有疑似混音设备；用 --dev <index> 指定一个再试。")
        return 1
    print()
    for idx in targets:
        name = next((d["name"] for d in inputs if d["index"] == idx), f"#{idx}")
        r = record_rms(idx, args.seconds)
        if "error" in r:
            print(f"#{idx:>3} {name[:44]:<44} 打开失败：{r['error'][:70]}")
            continue
        verdict = "有声音" if r["rms"] > 0.002 else "安静/无声"
        print(f"#{idx:>3} {name[:44]:<44} RMS={r['rms']:.5f} peak={r['peak']:.3f}"
              f" {r['rate']}Hz x{r['channels']} → {verdict}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
