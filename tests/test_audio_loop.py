"""系统声音采集里与硬件无关的纯逻辑：选设备、下混、切块。"""
from __future__ import annotations

import numpy as np

from lcsay.audio_loop import (LoopDevice, chunk_stream, downmix, pick_device)


def dev(index, name, channels=2, samplerate=48000, loopback=False, hostapi="Windows WASAPI"):
    return LoopDevice(index=index, name=name, channels=channels,
                      samplerate=samplerate, is_loopback=loopback, hostapi=hostapi)


def test_pick_prefers_explicitly_chosen_name():
    devices = [dev(1, "CABLE Output (VB-Audio Virtual Cable)"),
               dev(2, "Stereo Mix (Realtek HD Audio)")]
    got = pick_device(devices, "Speakers (Realtek)", "Stereo Mix (Realtek HD Audio)")
    assert got is not None and got.index == 2


def test_pick_tolerates_renamed_device():
    # 拔插过设备后名字可能被系统补上 "(2)"：用子串仍能认出同一条线
    devices = [dev(5, "CABLE Output (VB-Audio Virtual Cable) (2)")]
    got = pick_device(devices, "", "cable output (vb-audio virtual cable)")
    assert got is not None and got.index == 5


def test_pick_matches_default_output_name_for_loopback():
    devices = [dev(7, "Speakers (Realtek(R) Audio) [Loopback]", loopback=True),
               dev(8, "Microphone Array (Realtek(R) Audio)")]
    got = pick_device(devices, "Speakers (Realtek(R) Audio)", "")
    assert got is not None and got.index == 7


def test_pick_falls_back_to_mix_hint_never_to_a_microphone():
    devices = [dev(9, "Microphone Array (Realtek Audio)"),
               dev(10, "Stereo Mix (Realtek Audio)")]
    got = pick_device(devices, "", "")
    assert got is not None and got.index == 10


def test_pick_returns_none_instead_of_grabbing_a_microphone():
    devices = [dev(9, "Microphone Array (Realtek Audio)")]
    assert pick_device(devices, "", "") is None
    assert pick_device([], "anything", "") is None


def test_downmix_mono_passthrough():
    pcm = np.linspace(-0.5, 0.5, 64, dtype=np.float32)
    assert np.allclose(downmix(pcm, 1), pcm)


def test_downmix_stereo_averages_both_channels():
    # 只有左声道有声音时，平均下来是 0.5（-6 dB）。取平均而不是取第 0 路，
    # 是为了让"只有右声道有声音"的素材同样不会被整段丢成静音。
    frames = np.zeros((4, 2), dtype=np.float32)
    frames[:, 0] = 1.0
    assert np.allclose(downmix(frames, 2), 0.5)
    frames[:] = 0.0
    frames[:, 1] = 1.0          # 换成右声道，结果必须相同
    assert np.allclose(downmix(frames, 2), 0.5)


def test_downmix_uses_first_two_of_many_channels():
    # MME 下的虚拟声卡报 16 通道，实际只有前两路有信号：
    # 整排平均会把音量摊成 1/8，这里必须还是 1.0
    frames = np.zeros((8, 16), dtype=np.float32)
    frames[:, 0] = 1.0
    frames[:, 1] = 1.0
    out = downmix(frames, 16)
    assert out.shape == (8,)
    assert np.allclose(out, 1.0)


def test_chunk_stream_accumulates_across_calls():
    buf = np.zeros(0, dtype=np.float32)
    chunks, buf = chunk_stream(np.arange(300, dtype=np.float32), buf, 1024)
    assert chunks == [] and buf.size == 300
    chunks, buf = chunk_stream(np.arange(800, dtype=np.float32), buf, 1024)
    assert len(chunks) == 1 and chunks[0].size == 1024 and buf.size == 76


def test_chunk_stream_splits_even_multiple():
    buf = np.zeros(0, dtype=np.float32)
    chunks, buf = chunk_stream(np.arange(4096, dtype=np.float32), buf, 1024)
    assert len(chunks) == 4 and buf.size == 0
    assert all(c.shape == (1024,) for c in chunks)
    # 块与块之间必须连续，不能重排
    assert np.allclose(np.concatenate(chunks), np.arange(4096))


def test_chunk_stream_keeps_dtype():
    buf = np.zeros(0, dtype=np.float32)
    chunks, _ = chunk_stream(np.ones(2048, dtype=np.float32), buf, 1024)
    assert chunks and chunks[0].dtype == np.float32
