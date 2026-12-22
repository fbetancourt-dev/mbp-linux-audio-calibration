#!/usr/bin/env python3
"""Unit and configuration verification tests for audio-glitch-diag."""

import os
import subprocess
import wave
from unittest.mock import MagicMock, patch
import numpy as np
import pytest

import run_diag


def _write_stereo_wav(path: str, left: np.ndarray, right: np.ndarray, sr: int = 48000, sw: int = 2) -> None:
    if sw == 2:
        l_pcm = np.clip(left * 32767.0, -32768, 32767).astype("<i2")
        r_pcm = np.clip(right * 32767.0, -32768, 32767).astype("<i2")
    elif sw == 4:
        l_pcm = np.clip(left * 2147483647.0, -2147483648, 2147483647).astype("<i4")
        r_pcm = np.clip(right * 2147483647.0, -2147483648, 2147483647).astype("<i4")
    else:
        raise ValueError(f"Unsupported width {sw}")
    interleaved = np.column_stack((l_pcm, r_pcm)).flatten()
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(sw)
        wf.setframerate(sr)
        wf.writeframes(interleaved.tobytes())


class TestWavGenerationAndDecoding:
    def test_generate_sine_wav_standard(self, tmp_path):
        out = tmp_path / "sine.wav"
        run_diag.generate_sine_wav(str(out), freq=440.0, duration=1.0, amp=0.2)
        sr, data = run_diag.read_wav_channels(str(out))
        assert sr == 48000
        assert data.shape == (48000, 2)
        assert np.allclose(data[:, 0], data[:, 1])
        assert 0.19 < np.max(np.abs(data)) <= 0.21

    @pytest.mark.parametrize("dur", [0.02, 0.05, 0.08])
    def test_generate_sine_wav_short_duration_no_broadcast_error(self, tmp_path, dur):
        out = tmp_path / f"short_{dur}.wav"
        run_diag.generate_sine_wav(str(out), freq=440.0, duration=dur, amp=0.1)
        sr, data = run_diag.read_wav_channels(str(out))
        assert sr == 48000
        assert data.shape == (int(round(48000 * dur)), 2)

    def test_read_wav_pcm32_and_channel_separation(self, tmp_path):
        out = tmp_path / "pcm32.wav"
        n = 4800
        left = np.full(n, 0.5)
        right = np.full(n, -0.25)
        _write_stereo_wav(str(out), left, right, sw=4)
        sr, data = run_diag.read_wav_channels(str(out))
        assert sr == 48000
        assert np.allclose(data[:, 0], 0.5, atol=1e-4)
        assert np.allclose(data[:, 1], -0.25, atol=1e-4)

    def test_read_wav_unsupported_width_raises(self, tmp_path):
        out = tmp_path / "bad.wav"
        with wave.open(str(out), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(1)
            wf.setframerate(48000)
            wf.writeframes(b"\x80" * 100)
        with pytest.raises(ValueError, match="Unsupported sample width"):
            run_diag.read_wav_channels(str(out))


class TestSignalAnalysis:
    def test_clean_sine_passes_with_zero_clicks(self, tmp_path):
        out = tmp_path / "clean.wav"
        run_diag.generate_sine_wav(str(out), freq=440.0, duration=3.0, amp=0.1)
        res = run_diag.analyze_sine(str(out), "clean", min_expected_s=2.9)
        assert res.complete is True
        assert res.valid_signal is True
        assert abs(res.fundamental_hz - 440.0) < 1.0
        assert len(res.impulse_events) == 0

    def test_opposite_polarity_single_channel_glitch_detected(self, tmp_path):
        out = tmp_path / "op_glitch.wav"
        sr = 48000
        t = np.arange(sr * 3) / sr
        sig = 0.1 * np.sin(2 * np.pi * 440.0 * t)
        left = sig.copy()
        right = sig.copy()
        # Inject opposite-polarity impulses that would cancel in mono average
        left[sr + 100] += 0.4
        right[sr + 100] -= 0.4
        _write_stereo_wav(str(out), left, right, sr=sr)
        res = run_diag.analyze_sine(str(out), "op_glitch")
        assert len(res.impulse_events) >= 1

    def test_silence_fails_signal_validation(self, tmp_path):
        out = tmp_path / "silence.wav"
        zeros = np.zeros(48000 * 3)
        _write_stereo_wav(str(out), zeros, zeros)
        res = run_diag.analyze_sine(str(out), "silence")
        assert res.valid_signal is False
        assert "Silence" in (res.failure_reason or "")

    def test_incomplete_capture_flagged(self, tmp_path):
        out = tmp_path / "short_cap.wav"
        run_diag.generate_sine_wav(str(out), freq=440.0, duration=2.5, amp=0.1)
        res = run_diag.analyze_sine(str(out), "short", min_expected_s=5.5)
        assert res.complete is False
        assert "Incomplete capture" in (res.failure_reason or "")

    def test_mp3_analysis_detects_injected_discontinuity(self, tmp_path):
        out = tmp_path / "mp3_sim.wav"
        sr = 48000
        t = np.arange(sr * 3) / sr
        sig = 0.05 * np.sin(2 * np.pi * 300.0 * t) + 0.03 * np.sin(2 * np.pi * 700.0 * t)
        sig[int(1.5 * sr)] += 0.35
        _write_stereo_wav(str(out), sig, sig, sr=sr)
        res = run_diag.analyze_mp3_capture(str(out), "mp3_sim", min_expected_s=2.9)
        assert res.complete is True
        assert len(res.d2_events) >= 1


class TestTelemetryAndLifecycle:
    def test_parse_pw_top_extracts_last_batch_errors(self):
        sample = """\
S   ID  QUANT   RATE    WAIT    BUSY   W/Q   B/Q  ERR FORMAT           NAME
R   44   1024  48000  50.0us  10.0us  0.01  0.00    2    S32LE 2 48000 alsa_output.pci-0000_00_1b.0.analog-stereo
S   ID  QUANT   RATE    WAIT    BUSY   W/Q   B/Q  ERR FORMAT           NAME
R   44   1024  48000  50.0us  10.0us  0.01  0.00    5    S32LE 2 48000 alsa_output.pci-0000_00_1b.0.analog-stereo
R   78      0  48000  15.0us   5.0us  0.00  0.00    0     F32P 2 48000 mpv
"""
        parsed = run_diag.parse_pw_top(sample)
        assert parsed["alsa_output.pci-0000_00_1b.0.analog-stereo"] == 5
        assert parsed["mpv"] == 0

    def test_run_capture_terminates_recorders_on_player_failure(self, tmp_path):
        rec_mon = MagicMock()
        rec_mon.poll.return_value = None
        rec_mic = MagicMock()
        rec_mic.poll.return_value = None
        player = MagicMock()
        player.poll.return_value = None
        player.wait.return_value = 1
        player.stderr.read.return_value = b"decode error"

        with patch("run_diag.subprocess.Popen", side_effect=[rec_mon, rec_mic, player]), \
             patch("run_diag.subprocess.run", return_value=MagicMock(stdout="")), \
             patch("run_diag.time.sleep"):
            with pytest.raises(RuntimeError, match="Playback command"):
                run_diag.run_capture("fail", ["mpv", "bad.mp3"], 1.0, out_dir=str(tmp_path))

        rec_mon.terminate.assert_called_once()
        rec_mic.terminate.assert_called_once()


class TestSystemAudioConfig:
    def test_wireplumber_lua_syntax_and_cs4208_scope(self):
        lua_path = "/home/fbetancourt/.config/wireplumber/main.lua.d/51-alsa-headroom.lua"
        assert os.path.exists(lua_path)
        res = subprocess.run(["luac", "-p", lua_path], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr
        text = open(lua_path, encoding="utf-8").read()
        assert "alsa_output.pci-0000_00_1b.0.*" in text
        assert '["session.suspend-timeout-seconds"] = 0' in text

    def test_pipewire_min_quantum_config_present(self):
        conf = "/home/fbetancourt/.config/pipewire/pipewire.conf.d/10-min-quantum.conf"
        assert os.path.exists(conf)
        text = open(conf, encoding="utf-8").read()
        assert "default.clock.min-quantum = 256" in text
        assert "default.clock.rate = 48000" in text

    def test_fluidsynth_user_unit_masked(self):
        res = subprocess.run(
            ["systemctl", "--user", "is-enabled", "fluidsynth.service"],
            capture_output=True,
            text=True,
        )
        assert res.stdout.strip() == "masked"


class TestPresetAndEndpointRouting:
    SAMPLE_PW_DUMP = """[
      {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "alsa_output.pci-0000_00_1b.0.analog-stereo"}}},
      {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.pci-0000_00_1b.0.analog-stereo"}}},
      {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.AA_BB_CC_DD_EE_FF.1"}}},
      {"type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "roc_sink"}}}
    ]"""

    @pytest.mark.parametrize(
        "preset,expected_sink",
        [
            ("cs4208", "alsa_output.pci-0000_00_1b.0.analog-stereo"),
            ("bluetooth", "bluez_output.AA_BB_CC_DD_EE_FF.1"),
            ("aoip", "roc_sink"),
        ],
    )
    def test_resolve_endpoints_by_preset(self, preset, expected_sink):
        ep = run_diag.resolve_endpoints(preset, pw_dump_raw=self.SAMPLE_PW_DUMP)
        assert ep.sink_name == expected_sink
        assert ep.monitor_source == f"{expected_sink}.monitor"
        assert ep.mic_source == "alsa_input.pci-0000_00_1b.0.analog-stereo"

    def test_resolve_endpoints_missing_sink_raises(self):
        with pytest.raises(RuntimeError, match="No active Audio/Sink"):
            run_diag.resolve_endpoints("bluetooth", pw_dump_raw="[]")

    def test_build_play_command_pins_explicit_target(self):
        wav_cmd = run_diag.build_play_command("wav", "/tmp/a.wav", "bluez_output.1")
        assert wav_cmd == ["pw-play", "--target", "bluez_output.1", "/tmp/a.wav"]
        mp3_cmd = run_diag.build_play_command("mp3", "/tmp/a.mp3", "roc_sink", duration=5.0)
        assert "--audio-device=pipewire/roc_sink" in mp3_cmd
