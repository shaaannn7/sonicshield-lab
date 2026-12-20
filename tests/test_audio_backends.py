"""Tests for cross-platform audio backends, PortAudio mock fallback, and monitor detection."""

from __future__ import annotations

import builtins
import io
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from sonicshield_lab.audio import backends
from sonicshield_lab.core.modem import MODE_PRESETS, synthesize_fsk_samples, write_wav


def test_sounddevice_missing_raises_clear_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "sounddevice":
            raise ImportError("no sounddevice installed")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.delitem(sys.modules, "sounddevice", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)

    assert backends.sounddevice_available() is False
    with pytest.raises(backends.AudioBackendUnavailable, match=r"sonicshield-lab\[audio\]"):
        backends.resolve_playback_backend("sounddevice")
    with pytest.raises(backends.AudioBackendUnavailable, match=r"sonicshield-lab\[audio\]"):
        backends.resolve_capture_backend("sounddevice")


def test_mocked_sounddevice_playback_capture_and_device_listing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written_blocks: list[bytes] = []
    recorded_audio = (np.sin(np.linspace(0, 20, 480)) * 5000).astype(np.int16).tobytes()

    class FakeOutputStream:
        def __init__(self, *, samplerate, channels, dtype, device=None) -> None:
            self.samplerate = samplerate
            self.channels = channels
            self.dtype = dtype
            self.device = device

        def __enter__(self) -> FakeOutputStream:
            return self

        def write(self, data: np.ndarray) -> None:
            written_blocks.append(data.tobytes())

        def __exit__(self, *_: object) -> None:
            return None

    class FakeRawInputStream:
        def __init__(self, *, samplerate, blocksize, channels, dtype, device=None, callback=None) -> None:
            self.callback = callback
            self.samplerate = samplerate
            self.blocksize = blocksize

        def start(self) -> None:
            assert self.callback is not None
            self.callback(recorded_audio, len(recorded_audio) // 2, None, None)

        def stop(self) -> None:
            return None

        def close(self) -> None:
            return None

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.OutputStream = FakeOutputStream  # type: ignore[attr-defined]
    fake_sd.RawInputStream = FakeRawInputStream  # type: ignore[attr-defined]
    fake_sd.query_devices = lambda: [  # type: ignore[attr-defined]
        {"name": "Built-in Mic", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0},
        {"name": "Speakers", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0},
    ]

    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    wav_path = tmp_path / "tone.wav"
    sig = synthesize_fsk_samples(b"PORT", MODE_PRESETS["audible"], sample_rate=48000, bit_ms=40)
    write_wav(wav_path, sig, 48000)

    pb = backends.resolve_playback_backend("sounddevice")
    seen_elapsed: list[float] = []
    pb.play_wav(wav_path, sample_rate=48000, progress_cb=seen_elapsed.append)
    assert len(written_blocks) >= 2
    assert len(seen_elapsed) >= 2

    cap = backends.resolve_capture_backend("sounddevice", 48000, source="0")
    with cap.open_stream(48000, 240) as stream:
        chunk = next(stream.raw_chunks())
        assert chunk == recorded_audio
        stream.check_exit()

    report, found = backends.format_device_report()
    assert found is True
    assert "Built-in Mic" in report


def test_list_audio_devices_marks_monitor_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name == "pactl" else None

    def fake_run(cmd, capture_output=True, text=True, timeout=10, check=False):
        if "sources" in cmd:
            stdout = "1\talsa_output.pci.analog-stereo.monitor\tPipeWire\ts16le\tRUNNING\n2\talsa_input.usb-mic\tPipeWire\ts16le\tSUSPENDED\n"
        else:
            stdout = "1\talsa_output.pci.analog-stereo\tPipeWire\ts16le\tRUNNING\n"
        return types.SimpleNamespace(stdout=stdout, stderr=io.StringIO(), returncode=0)

    monkeypatch.setattr(backends.shutil, "which", fake_which)
    monkeypatch.setattr(backends.subprocess, "run", fake_run)
    monkeypatch.setattr(backends, "sounddevice_available", lambda: False)

    devs = backends.list_audio_devices()
    monitors = [d for d in devs if d.is_monitor]
    mics = [d for d in devs if d.direction == "input" and not d.is_monitor]
    assert len(monitors) == 1 and "monitor" in monitors[0].name
    assert len(mics) == 1 and mics[0].name == "alsa_input.usb-mic"


def test_command_builders_for_linux_cli_tools() -> None:
    assert backends.build_playback_cmd("aplay", "/usr/bin/aplay") == ["/usr/bin/aplay", "-q"]
    assert backends.build_playback_cmd("pw-play", "/usr/bin/pw-play") == ["/usr/bin/pw-play"]
    pa_cmd = backends.build_capture_cmd("parecord", "/usr/bin/parecord", 48000, "mic0")
    assert "--rate=48000" in pa_cmd and "--device=mic0" in pa_cmd
    pw_cmd = backends.build_capture_cmd("pw-record", "/usr/bin/pw-record", 44100, "42")
    assert "--target" in pw_cmd and pw_cmd[-1] == "-"
