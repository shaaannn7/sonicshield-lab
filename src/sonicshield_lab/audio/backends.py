"""Cross-platform audio playback and capture backends (CLI subprocess + optional sounddevice)."""

from __future__ import annotations

import logging
import queue
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from sonicshield_lab.core.modem import float_to_pcm16, read_wav

logger = logging.getLogger(__name__)

PLAYBACK_CLI_TOOLS = ("pw-play", "paplay", "aplay")
CAPTURE_CLI_TOOLS = ("parecord", "pw-record", "arecord")


class AudioBackendError(RuntimeError):
    """Raised when audio capture or playback fails at runtime."""


class AudioBackendUnavailable(AudioBackendError):
    """Raised when no requested/supported audio backend is installed."""


@dataclass(frozen=True)
class DeviceInfo:
    """Normalized audio input or output device metadata."""

    backend: str
    id: str
    name: str
    direction: str  # "input" or "output"
    is_monitor: bool = False
    default_sample_rate: int | None = None
    note: str = ""


class CaptureStream(Protocol):
    """Active live capture stream yielding mono S16_LE PCM byte chunks."""

    def raw_chunks(self) -> Iterator[bytes]:
        """Yield raw mono S16_LE byte buffers."""

    def pcm_chunks(self) -> Iterator[np.ndarray]:
        """Yield float64 arrays normalized in [-1.0, 1.0]."""

    def check_exit(self) -> None:
        """Raise ``AudioBackendError`` if capture terminated abnormally."""


class PlaybackBackend(Protocol):
    """Audio output backend interface."""

    name: str
    display_label: str

    def play_wav(
        self,
        wav_path: Path,
        *,
        sample_rate: int,
        progress_cb: Callable[[float], None] | None = None,
    ) -> None:
        """Play a WAV file synchronously, calling ``progress_cb(elapsed_sec)`` periodically."""


class CaptureBackend(Protocol):
    """Audio input backend interface."""

    name: str
    display_label: str

    def open_stream(
        self,
        sample_rate: int,
        chunk_samples: int,
    ) -> AbstractContextManager[CaptureStream]:
        """Open a live mono capture stream."""


def _import_sounddevice() -> Any:
    try:
        import sounddevice as sd  # type: ignore[import-not-found]
    except (ImportError, OSError) as exc:
        raise AudioBackendUnavailable(
            "PortAudio backend requires optional package 'sounddevice' and the system PortAudio library. "
            "Install with: pip install \"sonicshield-lab[audio]\""
        ) from exc
    return sd


def sounddevice_available() -> bool:
    """Return True if optional ``sounddevice`` package can be imported."""
    try:
        _import_sounddevice()
        return True
    except AudioBackendUnavailable:
        return False


def build_playback_cmd(tool: str, exe_path: str) -> list[str]:
    """Return CLI invocation prefix for a Linux audio player."""
    if tool == "aplay":
        return [exe_path, "-q"]
    return [exe_path]


def build_capture_cmd(
    tool: str,
    exe_path: str,
    sample_rate: int,
    source: str | None = None,
) -> list[str]:
    """Return CLI invocation arguments for raw mono S16_LE capture."""
    if tool == "parecord":
        cmd = [
            exe_path,
            "--raw",
            f"--rate={sample_rate}",
            "--channels=1",
            "--format=s16le",
            "--latency-msec=20",
        ]
        if source:
            cmd.append(f"--device={source}")
        return cmd
    if tool == "pw-record":
        cmd = [
            exe_path,
            "--container",
            "raw",
            "--latency",
            "20ms",
            "--rate",
            str(sample_rate),
            "--channels",
            "1",
            "--format",
            "s16",
        ]
        if source:
            cmd.extend(["--target", source])
        cmd.append("-")
        return cmd
    if tool == "arecord":
        cmd = [exe_path, "-q", "-f", "S16_LE", "-r", str(sample_rate), "-c", "1", "-t", "raw"]
        if source:
            cmd.extend(["-D", source])
        cmd.append("-")
        return cmd
    raise ValueError(f"Unsupported CLI capture tool: {tool!r}")


class SubprocessPlaybackBackend:
    """WAV playback via system CLI player (``pw-play``, ``paplay``, or ``aplay``)."""

    def __init__(self, tool: str, cmd: list[str]) -> None:
        self.name = tool
        self.cmd = list(cmd)
        self.display_label = Path(cmd[0]).name

    def play_wav(
        self,
        wav_path: Path,
        *,
        sample_rate: int,
        progress_cb: Callable[[float], None] | None = None,
    ) -> None:
        del sample_rate  # WAV header already carries sample rate
        logger.debug("Playing %s via CLI backend: %s", wav_path, self.cmd)
        # Send stderr to a temp file rather than a pipe so chatty audio drivers cannot stall playback.
        with tempfile.TemporaryFile() as err_file:
            proc = subprocess.Popen(
                [*self.cmd, str(wav_path)],
                stdout=subprocess.DEVNULL,
                stderr=err_file,
            )
            started = time.monotonic()
            try:
                while proc.poll() is None:
                    if progress_cb is not None:
                        progress_cb(time.monotonic() - started)
                    time.sleep(0.05)
                proc.wait()
                if proc.returncode != 0:
                    err_file.seek(0)
                    err_msg = err_file.read().decode("utf-8", errors="replace").strip()
                    raise AudioBackendError(
                        f"Playback failed ({proc.returncode}): {err_msg or 'no stderr output'}"
                    )
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                raise


class _SubprocessCaptureStream:
    """Managed live capture subprocess reading raw mono S16_LE PCM bytes."""

    def __init__(self, cmd: list[str], chunk_bytes: int, err_file: Any) -> None:
        self.cmd = cmd
        self.chunk_bytes = chunk_bytes
        self._err = err_file
        self.proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> _SubprocessCaptureStream:
        logger.debug("Starting capture subprocess: %s", self.cmd)
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=self._err)
        return self

    def raw_chunks(self) -> Iterator[bytes]:
        assert self.proc is not None and self.proc.stdout is not None
        while True:
            raw = self.proc.stdout.read(self.chunk_bytes)
            if not raw:
                return
            usable = len(raw) - (len(raw) % 2)
            if usable > 0:
                yield raw[:usable]

    def pcm_chunks(self) -> Iterator[np.ndarray]:
        for raw in self.raw_chunks():
            yield np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0

    def error_text(self) -> str:
        self._err.seek(0)
        raw_err = bytes(self._err.read())
        return raw_err.decode("utf-8", errors="replace").strip()

    def check_exit(self) -> None:
        assert self.proc is not None
        try:
            rc = self.proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            return
        if rc not in (0, -15):
            raise AudioBackendError(f"Audio capture exited ({rc}): {self.error_text() or 'no error message'}")

    def __exit__(self, *_: object) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


class SubprocessCaptureBackend:
    """Live microphone capture via system CLI recorder (``parecord``, ``pw-record``, ``arecord``)."""

    def __init__(self, tool: str, cmd: list[str]) -> None:
        self.name = tool
        self.cmd = list(cmd)
        self.display_label = tool

    @contextmanager
    def open_stream(self, sample_rate: int, chunk_samples: int) -> Iterator[CaptureStream]:
        del sample_rate  # baked into self.cmd by resolve_capture_backend
        with tempfile.TemporaryFile() as err_file, _SubprocessCaptureStream(
            self.cmd, chunk_samples * 2, err_file
        ) as stream:
            yield stream


class SoundDevicePlaybackBackend:
    """Cross-platform PortAudio playback backend using optional ``sounddevice``."""

    def __init__(self, device: str | int | None = None) -> None:
        self.name = "sounddevice"
        self.device = device
        self.display_label = "sounddevice"

    def play_wav(
        self,
        wav_path: Path,
        *,
        sample_rate: int,
        progress_cb: Callable[[float], None] | None = None,
    ) -> None:
        del sample_rate  # Use the sample rate from the WAV file directly
        sd = _import_sounddevice()
        wav_rate, samples = read_wav(wav_path)
        pcm = float_to_pcm16(samples)
        block_samples = max(256, int(round(wav_rate * 0.05)))
        logger.debug("Playing %s via sounddevice (%d Hz, %d samples)", wav_path, wav_rate, pcm.size)
        started = time.monotonic()
        try:
            with sd.OutputStream(
                samplerate=wav_rate,
                channels=1,
                dtype="int16",
                device=self.device,
            ) as stream:
                for offset in range(0, pcm.size, block_samples):
                    if progress_cb is not None:
                        progress_cb(time.monotonic() - started)
                    stream.write(pcm[offset : offset + block_samples].reshape(-1, 1))
                if progress_cb is not None:
                    progress_cb(time.monotonic() - started)
        except Exception as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise AudioBackendError(f"PortAudio playback failed: {exc}") from exc


class _SoundDeviceCaptureStream:
    """Context-managed PortAudio ``RawInputStream`` yielding mono S16_LE PCM bytes."""

    def __init__(
        self,
        sample_rate: int,
        chunk_samples: int,
        source: str | None = None,
    ) -> None:
        self._sd = _import_sounddevice()
        self._sample_rate = sample_rate
        self._chunk_samples = chunk_samples
        self._source: int | str | None = int(source) if (source and source.isdigit()) else source
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=128)
        self._overflows = 0
        self._stream: Any = None
        self._closed = False

    def __enter__(self) -> _SoundDeviceCaptureStream:
        def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            del frames, time_info
            if status:
                self._overflows += 1
            try:
                self._queue.put_nowait(bytes(indata))
            except queue.Full:
                self._overflows += 1

        try:
            self._stream = self._sd.RawInputStream(
                samplerate=self._sample_rate,
                blocksize=self._chunk_samples,
                channels=1,
                dtype="int16",
                device=self._source,
                callback=_callback,
            )
            self._stream.start()
        except Exception as exc:
            raise AudioBackendError(f"PortAudio capture open failed: {exc}") from exc
        return self

    def raw_chunks(self) -> Iterator[bytes]:
        while not self._closed:
            try:
                chunk = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if chunk is None:
                return
            if chunk:
                yield chunk

    def pcm_chunks(self) -> Iterator[np.ndarray]:
        for raw in self.raw_chunks():
            yield np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0

    def check_exit(self) -> None:
        if self._overflows > 0:
            logger.warning("PortAudio reported %d input overflow(s)", self._overflows)

    def __exit__(self, *_: object) -> None:
        self._closed = True
        with suppress(queue.Full):
            self._queue.put_nowait(None)
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as exc:
                logger.debug("Error closing sounddevice stream: %s", exc)


class SoundDeviceCaptureBackend:
    """Cross-platform microphone capture using optional ``sounddevice`` (PortAudio)."""

    def __init__(self, source: str | None = None) -> None:
        self.name = "sounddevice"
        self.source = source
        self.display_label = "sounddevice"

    @contextmanager
    def open_stream(self, sample_rate: int, chunk_samples: int) -> Iterator[CaptureStream]:
        with _SoundDeviceCaptureStream(sample_rate, chunk_samples, source=self.source) as stream:
            yield stream


def resolve_playback_backend(backend: str = "auto", device: str | int | None = None) -> PlaybackBackend:
    """Select playback backend matching ``backend`` ('auto', 'pw-play', 'paplay', 'aplay', 'sounddevice')."""
    if backend == "sounddevice":
        _import_sounddevice()
        return SoundDevicePlaybackBackend(device=device)

    candidates = list(PLAYBACK_CLI_TOOLS) if backend == "auto" else [backend]
    for tool in candidates:
        if tool not in PLAYBACK_CLI_TOOLS:
            raise AudioBackendUnavailable(f"Unknown playback backend {tool!r}")
        exe = shutil.which(tool)
        if exe:
            return SubprocessPlaybackBackend(tool, build_playback_cmd(tool, exe))

    if backend == "auto" and sounddevice_available():
        return SoundDevicePlaybackBackend(device=device)

    hint = (
        "Use --save-wav --no-play, install pipewire/pulseaudio/alsa-utils (Linux), "
        "or install optional PortAudio support with: pip install \"sonicshield-lab[audio]\""
    )
    raise AudioBackendUnavailable(f"No audio playback backend found (tried {', '.join(candidates)}). {hint}")


def resolve_capture_backend(
    backend: str = "auto",
    sample_rate: int = 48000,
    source: str | None = None,
) -> CaptureBackend:
    """Select live microphone capture backend ('auto', 'parecord', 'pw-record', 'arecord', 'sounddevice')."""
    if backend == "sounddevice":
        _import_sounddevice()
        return SoundDeviceCaptureBackend(source=source)

    candidates = list(CAPTURE_CLI_TOOLS) if backend == "auto" else [backend]
    for tool in candidates:
        if tool not in CAPTURE_CLI_TOOLS:
            raise AudioBackendUnavailable(f"Unknown capture backend {tool!r}")
        exe = shutil.which(tool)
        if exe:
            cmd = build_capture_cmd(tool, exe, sample_rate, source)
            return SubprocessCaptureBackend(tool, cmd)

    if backend == "auto" and sounddevice_available():
        return SoundDeviceCaptureBackend(source=source)

    raise AudioBackendUnavailable(
        f"No audio capture backend found (tried {', '.join(candidates)}). "
        "Install pulseaudio-utils, pipewire-bin, or alsa-utils (Linux), or install optional "
        "PortAudio support with: pip install \"sonicshield-lab[audio]\""
    )


def _query_sounddevice_devices() -> list[DeviceInfo]:
    if not sounddevice_available():
        return []
    devices: list[DeviceInfo] = []
    sd = _import_sounddevice()
    try:
        queried = sd.query_devices()
        for idx, entry in enumerate(queried):
            max_in = int(entry.get("max_input_channels", 0))
            max_out = int(entry.get("max_output_channels", 0))
            sr = entry.get("default_samplerate")
            sr_int = int(round(float(sr))) if sr else None
            name = str(entry.get("name", f"Device {idx}"))
            if max_in > 0:
                devices.append(
                    DeviceInfo(
                        backend="sounddevice",
                        id=str(idx),
                        name=name,
                        direction="input",
                        default_sample_rate=sr_int,
                    )
                )
            if max_out > 0:
                devices.append(
                    DeviceInfo(
                        backend="sounddevice",
                        id=str(idx),
                        name=name,
                        direction="output",
                        default_sample_rate=sr_int,
                    )
                )
    except Exception as exc:
        logger.debug("sounddevice query failed: %s", exc)
    return devices


def list_audio_devices() -> list[DeviceInfo]:
    """Discover available audio input/output devices across installed CLI tools and sounddevice."""
    devices: list[DeviceInfo] = []

    if shutil.which("pactl"):
        for kind, flag in (("input", "sources"), ("output", "sinks")):
            proc = subprocess.run(
                ["pactl", "list", "short", flag],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            for line in proc.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                dev_name = parts[1].strip()
                is_mon = dev_name.endswith(".monitor")
                devices.append(
                    DeviceInfo(
                        backend="parecord" if kind == "input" else "paplay",
                        id=parts[0].strip(),
                        name=dev_name,
                        direction=kind,
                        is_monitor=is_mon,
                        note="speaker loopback monitor (not a physical mic)" if is_mon else "",
                    )
                )

    if shutil.which("arecord"):
        proc = subprocess.run(["arecord", "-l"], capture_output=True, text=True, timeout=10, check=False)
        for line in proc.stdout.splitlines():
            if line.startswith("card "):
                devices.append(
                    DeviceInfo(
                        backend="arecord",
                        id=line.split(":", 1)[0].strip(),
                        name=line.strip(),
                        direction="input",
                    )
                )

    devices.extend(_query_sounddevice_devices())
    return devices


def format_device_report() -> tuple[str, bool]:
    """Build human-readable listing of capture & playback tools/devices.

    Returns ``(report_text, found_any_tool)``.
    """
    sections: list[str] = []
    printed = False

    def run(title: str, cmd: list[str], hint: str) -> None:
        nonlocal printed
        if shutil.which(cmd[0]) is None:
            return
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        out = proc.stdout.strip()
        if not out:
            return
        printed = True
        sections.append(f"== {title} ==\n{out}\n   {hint}\n")

    run(
        "PulseAudio / PipeWire-pulse inputs",
        ["pactl", "list", "short", "sources"],
        "Use the 2nd column as  --backend parecord --source NAME  (skip *.monitor entries: those are outputs)",
    )
    run("PipeWire nodes", ["wpctl", "status"], "For pw-record use  --backend pw-record --source <node name or id>")
    run("ALSA capture hardware", ["arecord", "-l"], "Use e.g.  --backend arecord --source plughw:1,0  (card 1, device 0)")

    sd_devices = _query_sounddevice_devices()
    if sd_devices:
        printed = True
        lines = ["== PortAudio / sounddevice devices =="]
        for dev in sd_devices:
            sr_txt = f" ({dev.default_sample_rate} Hz)" if dev.default_sample_rate else ""
            lines.append(f"  [{dev.id:>2}] {dev.direction:<6} {dev.name}{sr_txt}")
        lines.append("   Use  --backend sounddevice --source <id-or-name>\n")
        sections.append("\n".join(lines))

    if not printed:
        return (
            "No audio tools found (tried pactl, wpctl, arecord, sounddevice). "
            "Install pulseaudio-utils, pipewire-bin, alsa-utils, or pip install \"sonicshield-lab[audio]\".",
            False,
        )
    return "\n".join(sections), True
