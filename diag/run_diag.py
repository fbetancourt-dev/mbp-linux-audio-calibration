#!/usr/bin/env python3
"""Diagnostic tool to reproduce audio (440 Hz sine & MP3) while recording
both PipeWire monitor (digital) and microphone/receiver input to isolate
clicks/pops/frequency spikes across ALSA (CS4208), Bluetooth, and AoIP/Wi-Fi.
"""

import argparse
from dataclasses import dataclass, field
import json
import math
import os
import subprocess
import time
import wave
import numpy as np

DEFAULT_OUT_DIR = "/home/fbetancourt/Gemini/audio-glitch-diag"
MP3_PATH = "/home/fbetancourt/Music/Fly Me To The Moon - Claire.mp3"
SAMPLE_RATE = 48000


@dataclass(frozen=True)
class TransportPreset:
    name: str
    sink_prefixes: tuple[str, ...]
    mic_prefixes: tuple[str, ...]
    measurement_scope: str


PRESETS: dict[str, TransportPreset] = {
    "cs4208": TransportPreset(
        name="cs4208",
        sink_prefixes=("alsa_output.pci-0000_00_1b.0.",),
        mic_prefixes=("alsa_input.pci-0000_00_1b.0.",),
        measurement_scope="local_alsa_and_acoustic",
    ),
    "bluetooth": TransportPreset(
        name="bluetooth",
        sink_prefixes=("bluez_output.",),
        mic_prefixes=("alsa_input.pci-0000_00_1b.0.", "bluez_input."),
        measurement_scope="sender_monitor_plus_acoustic",
    ),
    "aoip": TransportPreset(
        name="aoip",
        sink_prefixes=("roc_sink", "rtp", "raop_sink", "pipewire-aes67"),
        mic_prefixes=("alsa_input.pci-0000_00_1b.0.",),
        measurement_scope="sender_monitor_plus_receiver_or_mic",
    ),
}


@dataclass(frozen=True)
class ResolvedEndpoints:
    preset: str
    sink_name: str
    monitor_source: str
    mic_source: str | None
    measurement_scope: str


@dataclass
class SineAnalysisResult:
    label: str
    path: str
    duration_s: float
    rms: float
    peak: float
    fundamental_hz: float
    max_dx: float
    expected_dx: float
    impulse_events: list[tuple[float, float]] = field(default_factory=list)
    spurious_peaks: list[tuple[float, float]] = field(default_factory=list)
    complete: bool = True
    valid_signal: bool = True
    failure_reason: str | None = None


@dataclass
class Mp3AnalysisResult:
    label: str
    path: str
    duration_s: float
    rms: float
    peak: float
    d2_events: list[tuple[float, float]] = field(default_factory=list)
    hf_bursts: list[tuple[float, float]] = field(default_factory=list)
    complete: bool = True
    valid_signal: bool = True
    failure_reason: str | None = None


def resolve_endpoints(
    preset_name: str,
    pw_dump_raw: str | None = None,
    sink_override: str | None = None,
    mic_override: str | None = None,
) -> ResolvedEndpoints:
    """Resolve active sink, monitor, and mic node names from `pw-dump`."""
    if preset_name not in PRESETS:
        raise ValueError(f"Unknown preset '{preset_name}'. Choose from: {list(PRESETS)}")
    preset = PRESETS[preset_name]

    if pw_dump_raw is None:
        proc = subprocess.run(["pw-dump"], capture_output=True, text=True, check=True)
        pw_dump_raw = proc.stdout

    objects = json.loads(pw_dump_raw)
    sinks: list[str] = []
    sources: list[str] = []
    for obj in objects:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = obj.get("info", {}).get("props", {})
        media_class = props.get("media.class", "")
        node_name = props.get("node.name", "")
        if not node_name:
            continue
        if media_class == "Audio/Sink":
            sinks.append(node_name)
        elif media_class == "Audio/Source":
            sources.append(node_name)

    if sink_override:
        sink_name = sink_override
    else:
        matched_sinks = [
            s for s in sinks if any(s.startswith(pfx) for pfx in preset.sink_prefixes)
        ]
        if not matched_sinks:
            raise RuntimeError(
                f"No active Audio/Sink found for preset '{preset_name}' "
                f"(prefixes={preset.sink_prefixes}, available={sinks})"
            )
        sink_name = matched_sinks[0]

    if mic_override:
        mic_source: str | None = mic_override
    else:
        matched_mics = [
            m for m in sources if any(m.startswith(pfx) for pfx in preset.mic_prefixes)
        ]
        mic_source = matched_mics[0] if matched_mics else None

    return ResolvedEndpoints(
        preset=preset_name,
        sink_name=sink_name,
        monitor_source=f"{sink_name}.monitor",
        mic_source=mic_source,
        measurement_scope=preset.measurement_scope,
    )


def build_play_command(stim_type: str, media_path: str, sink_name: str, duration: float = 8.0) -> list[str]:
    """Build playback command explicitly pinned to `sink_name`."""
    if stim_type == "wav":
        return ["pw-play", "--target", sink_name, media_path]
    if stim_type == "mp3":
        return [
            "mpv",
            "--no-video",
            "--really-quiet",
            f"--length={duration}",
            f"--audio-device=pipewire/{sink_name}",
            media_path,
        ]
    raise ValueError(f"Unsupported stimulus type: {stim_type}")


def generate_sine_wav(
    path: str,
    freq: float = 440.0,
    duration: float = 6.0,
    amp: float = 0.1,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    """Generate a stereo 16-bit PCM sine wave with safe fade-in/fade-out."""
    if duration <= 0:
        raise ValueError("duration must be positive")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    n_samples = int(round(sample_rate * duration))
    t = np.arange(n_samples, dtype=np.float64) / sample_rate
    env = np.ones(n_samples, dtype=np.float64)
    fade = min(int(0.05 * sample_rate), n_samples // 2)
    if fade > 0:
        env[:fade] = np.linspace(0.0, 1.0, fade)
        env[-fade:] = np.linspace(1.0, 0.0, fade)
    sig = amp * env * np.sin(2.0 * np.pi * freq * t)
    pcm = np.clip(sig * 32767.0, -32768, 32767).astype(np.int16)
    stereo = np.column_stack((pcm, pcm)).flatten()
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(stereo.tobytes())


def read_wav_channels(path: str) -> tuple[int, np.ndarray]:
    """Read a WAV file and return (sample_rate, float64 array shaped (frames, channels))."""
    with wave.open(path, "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if sw == 2:
        dtype = np.dtype("<i2")
        scale = 32768.0
    elif sw == 4:
        dtype = np.dtype("<i4")
        scale = 2147483648.0
    else:
        raise ValueError(f"Unsupported sample width: {sw}")

    expected_bytes = nframes * nch * sw
    if len(raw) < expected_bytes or len(raw) == 0:
        raise ValueError(f"Truncated or empty WAV payload in {path}")

    data = np.frombuffer(raw[:expected_bytes], dtype=dtype).astype(np.float64) / scale
    return sr, data.reshape(-1, nch)


def _group_indices(indices: np.ndarray, min_gap: int) -> list[list[int]]:
    events: list[list[int]] = []
    for idx in indices:
        i = int(idx)
        if not events or i - events[-1][-1] > min_gap:
            events.append([i])
        else:
            events[-1].append(i)
    return events


def analyze_sine(
    path: str,
    label: str,
    target_freq: float = 440.0,
    min_expected_s: float = 0.0,
    trim_s: float = 0.6,
) -> SineAnalysisResult:
    """Analyze a sine capture preserving per-channel glitch detection."""
    sr, ch_data = read_wav_channels(path)
    total_dur = len(ch_data) / sr
    complete = total_dur >= min_expected_s

    trim = int(trim_s * sr)
    if len(ch_data) <= 2 * trim:
        return SineAnalysisResult(
            label=label,
            path=path,
            duration_s=total_dur,
            rms=0.0,
            peak=0.0,
            fundamental_hz=0.0,
            max_dx=0.0,
            expected_dx=0.0,
            complete=False,
            valid_signal=False,
            failure_reason=f"Capture too short ({total_dur:.2f}s)",
        )

    seg_ch = ch_data[trim:-trim]
    seg_mono = seg_ch.mean(axis=1)
    rms = float(np.sqrt(np.mean(seg_ch ** 2)))
    peak = float(np.max(np.abs(seg_ch)))

    if rms < 1e-5:
        return SineAnalysisResult(
            label=label,
            path=path,
            duration_s=total_dur,
            rms=rms,
            peak=peak,
            fundamental_hz=0.0,
            max_dx=0.0,
            expected_dx=0.0,
            complete=complete,
            valid_signal=False,
            failure_reason="Silence or missing reference tone",
        )

    d1_ch = np.abs(np.diff(seg_ch, axis=0))
    d1_max_per_frame = np.max(d1_ch, axis=1)
    med_d1 = float(np.median(d1_max_per_frame)) + 1e-12
    max_d1 = float(np.max(d1_max_per_frame))
    expected_d1 = 2.0 * math.pi * target_freq * peak / sr
    spike_thresh = max(expected_d1 * 3.0, med_d1 * 8.0, 1e-4)
    spike_idx = np.where(d1_max_per_frame > spike_thresh)[0]

    dropout_win = max(1, int(0.002 * sr))
    events_raw = _group_indices(spike_idx, int(0.02 * sr))
    impulse_events = [
        ((ev[0] + trim) / sr, float(np.max(d1_max_per_frame[ev])))
        for ev in events_raw
    ]

    if len(seg_mono) >= dropout_win * 2:
        sq = seg_mono ** 2
        kernel = np.ones(dropout_win) / dropout_win
        roll_rms = np.sqrt(np.convolve(sq, kernel, mode="valid"))
        drop_idx = np.where(roll_rms < rms * 0.05)[0]
        for ev in _group_indices(drop_idx, int(0.02 * sr)):
            t_sec = (ev[0] + trim) / sr
            impulse_events.append((t_sec, 0.0))

    win = np.hanning(len(seg_mono))
    spec = np.abs(np.fft.rfft(seg_mono * win))
    freqs = np.fft.rfftfreq(len(seg_mono), 1.0 / sr)
    fund_idx = int(np.argmax(spec))
    fund_freq = float(freqs[fund_idx])
    fund_mag = float(spec[fund_idx]) + 1e-12

    mask = (np.abs(freqs - fund_freq) > 15.0) & (freqs > 20.0)
    spur_spec = spec.copy()
    spur_spec[~mask] = 0.0
    top_bins = np.argsort(spur_spec)[-5:][::-1]
    spurious_peaks = [
        (float(freqs[b]), 20.0 * math.log10((float(spec[b]) + 1e-12) / fund_mag))
        for b in top_bins
    ]

    valid_signal = abs(fund_freq - target_freq) <= max(5.0, sr / len(seg_mono) * 2)
    failure_reason = None if complete else f"Incomplete capture ({total_dur:.2f}s < {min_expected_s:.2f}s)"
    if not valid_signal and failure_reason is None:
        failure_reason = f"Fundamental {fund_freq:.2f} Hz != {target_freq:.2f} Hz"

    return SineAnalysisResult(
        label=label,
        path=path,
        duration_s=len(seg_mono) / sr,
        rms=rms,
        peak=peak,
        fundamental_hz=fund_freq,
        max_dx=max_d1,
        expected_dx=expected_d1,
        impulse_events=impulse_events,
        spurious_peaks=spurious_peaks,
        complete=complete,
        valid_signal=valid_signal,
        failure_reason=failure_reason,
    )


def analyze_mp3_capture(
    path: str,
    label: str,
    min_expected_s: float = 0.0,
    trim_s: float = 0.6,
) -> Mp3AnalysisResult:
    """Analyze an MP3 capture for sharp d2 discontinuities and HF bursts."""
    sr, ch_data = read_wav_channels(path)
    total_dur = len(ch_data) / sr
    complete = total_dur >= min_expected_s
    trim = int(trim_s * sr)
    seg_ch = ch_data[trim:-trim] if len(ch_data) > 2 * trim else ch_data
    seg_mono = seg_ch.mean(axis=1)
    rms = float(np.sqrt(np.mean(seg_ch ** 2)))
    peak = float(np.max(np.abs(seg_ch)))

    if rms < 1e-5:
        return Mp3AnalysisResult(
            label=label,
            path=path,
            duration_s=total_dur,
            rms=rms,
            peak=peak,
            complete=complete,
            valid_signal=False,
            failure_reason="Silence detected in MP3 capture",
        )

    d2_ch = np.abs(np.diff(seg_ch, n=2, axis=0))
    d2 = np.max(d2_ch, axis=1)
    med_d2 = float(np.median(d2)) + 1e-12
    mad_d2 = float(np.median(np.abs(d2 - med_d2))) + 1e-12
    thresh = max(med_d2 + 25.0 * mad_d2, 0.02 * peak)
    spike_idx = np.where(d2 > thresh)[0]
    d2_events = [
        ((ev[0] + trim) / sr, float(np.max(d2[ev])))
        for ev in _group_indices(spike_idx, int(0.02 * sr))
    ]

    frame_len = int(0.01 * sr)
    n_frames = len(seg_mono) // frame_len
    hf_bursts: list[tuple[float, float]] = []
    if n_frames > 0:
        hf_energies = []
        fq = np.fft.rfftfreq(frame_len, 1.0 / sr)
        hf_mask = fq > 12000
        win = np.hanning(frame_len)
        for i in range(n_frames):
            fr = seg_mono[i * frame_len:(i + 1) * frame_len] * win
            sp = np.abs(np.fft.rfft(fr))
            hf_energies.append(float(np.mean(sp[hf_mask])))
        hf_arr = np.array(hf_energies)
        hf_med = float(np.median(hf_arr)) + 1e-12
        for fidx in np.where(hf_arr > hf_med * 6.0)[0]:
            hf_bursts.append(((int(fidx) * 0.01) + trim_s, float(hf_arr[fidx] / hf_med)))

    failure_reason = None if complete else f"Incomplete capture ({total_dur:.2f}s < {min_expected_s:.2f}s)"
    return Mp3AnalysisResult(
        label=label,
        path=path,
        duration_s=len(seg_mono) / sr,
        rms=rms,
        peak=peak,
        d2_events=d2_events,
        hf_bursts=hf_bursts,
        complete=complete,
        valid_signal=True,
        failure_reason=failure_reason,
    )


def parse_pw_top(output: str) -> dict[str, int]:
    """Parse the last batch of `pw-top -b` output and return {node_name: err_count}."""
    batches: list[dict[str, int]] = []
    current: dict[str, int] = {}
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("S   ID") or stripped.startswith("S\tID"):
            if current:
                batches.append(current)
            current = {}
            continue
        parts = stripped.split()
        if len(parts) >= 10 and parts[0] in ("R", "S", "C", "I"):
            try:
                err_val = int(parts[8])
            except ValueError:
                continue
            name = parts[-1]
            current[name] = err_val
    if current:
        batches.append(current)
    return batches[-1] if batches else {}


def _terminate_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


def run_capture(
    label: str,
    play_cmd: list[str],
    duration: float,
    out_dir: str = DEFAULT_OUT_DIR,
    monitor_src: str = "alsa_output.pci-0000_00_1b.0.analog-stereo.monitor",
    mic_src: str | None = "alsa_input.pci-0000_00_1b.0.analog-stereo",
) -> tuple[str, str | None, str]:
    """Run playback while capturing monitor and optional mic streams, reaping all children."""
    os.makedirs(out_dir, exist_ok=True)
    mon_wav = os.path.join(out_dir, f"{label}_monitor.wav")
    mic_wav = os.path.join(out_dir, f"{label}_mic.wav") if mic_src else None

    rec_mon = subprocess.Popen(
        [
            "parec", "-d", monitor_src,
            "--rate", str(SAMPLE_RATE), "--channels", "2",
            "--format=s16le", "--file-format=wav", mon_wav,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    rec_mic = (
        subprocess.Popen(
            [
                "parec", "-d", mic_src,
                "--rate", str(SAMPLE_RATE), "--channels", "2",
                "--format=s16le", "--file-format=wav", mic_wav,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if mic_src and mic_wav
        else None
    )
    player = None
    try:
        time.sleep(0.4)
        checks = [("monitor parec", rec_mon)]
        if rec_mic is not None:
            checks.append(("mic parec", rec_mic))
        for name, rec in checks:
            if rec.poll() is not None:
                err = rec.stderr.read().decode(errors="replace") if rec.stderr else ""
                raise RuntimeError(f"{name} exited early ({rec.returncode}): {err}")

        player = subprocess.Popen(play_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(duration)
        pw_top = subprocess.run(["pw-top", "-b", "-n", "2"], capture_output=True, text=True)
        rc = player.wait(timeout=5)
        if rc != 0:
            err = player.stderr.read().decode(errors="replace") if player.stderr else ""
            raise RuntimeError(f"Playback command {play_cmd[0]} failed ({rc}): {err}")
        time.sleep(0.3)
        return mon_wav, mic_wav, pw_top.stdout
    finally:
        if player is not None:
            _terminate_proc(player)
        _terminate_proc(rec_mon)
        if rec_mic is not None:
            _terminate_proc(rec_mic)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-transport PipeWire audio glitch diagnostic")
    parser.add_argument("--preset", choices=sorted(PRESETS), default="cs4208")
    parser.add_argument("--sink", default=None, help="Explicit PipeWire sink node.name override")
    parser.add_argument("--mic", default=None, help="Explicit PipeWire source node.name override")
    parser.add_argument("--duration", type=float, default=6.0, help="Sine duration in seconds")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    parser.add_argument("--no-mp3", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    endpoints = resolve_endpoints(args.preset, sink_override=args.sink, mic_override=args.mic)
    print(f"Preset: {endpoints.preset} | Sink: {endpoints.sink_name} | Scope: {endpoints.measurement_scope}")

    os.makedirs(args.out_dir, exist_ok=True)
    sine_wav = os.path.join(args.out_dir, "ref_440hz.wav")
    generate_sine_wav(sine_wav, freq=440.0, duration=args.duration, amp=0.1)

    play_a = build_play_command("wav", sine_wav, endpoints.sink_name, duration=args.duration)
    mon_a, mic_a, _ = run_capture(
        "sine440", play_a, args.duration,
        out_dir=args.out_dir, monitor_src=endpoints.monitor_source, mic_src=endpoints.mic_source,
    )
    res_mon_a = analyze_sine(mon_a, "Test A - Digital Monitor", min_expected_s=args.duration * 0.8)
    print(f"{res_mon_a.label}: clicks={len(res_mon_a.impulse_events)}, valid={res_mon_a.valid_signal}, complete={res_mon_a.complete}")
    if mic_a:
        res_mic_a = analyze_sine(mic_a, "Test A - Acoustic Mic", min_expected_s=args.duration * 0.8)
        print(f"{res_mic_a.label}: clicks={len(res_mic_a.impulse_events)}, valid={res_mic_a.valid_signal}, complete={res_mic_a.complete}")

    if not args.no_mp3 and os.path.exists(MP3_PATH):
        play_b = build_play_command("mp3", MP3_PATH, endpoints.sink_name, duration=8.0)
        mon_b, _, pw_b = run_capture(
            "mp3", play_b, 8.0,
            out_dir=args.out_dir, monitor_src=endpoints.monitor_source, mic_src=endpoints.mic_source,
        )
        res_mon_b = analyze_mp3_capture(mon_b, "Test B - Digital Monitor", min_expected_s=6.5)
        print(f"{res_mon_b.label}: d2_events={len(res_mon_b.d2_events)}, hf_bursts={len(res_mon_b.hf_bursts)}")
        print("pw-top ERR:", parse_pw_top(pw_b))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
