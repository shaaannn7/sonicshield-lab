"""Audio playback and capture backend abstractions."""

from sonicshield_lab.audio.backends import (
    AudioBackendError,
    AudioBackendUnavailable,
    CaptureBackend,
    CaptureStream,
    DeviceInfo,
    PlaybackBackend,
    SoundDeviceCaptureBackend,
    SoundDevicePlaybackBackend,
    SubprocessCaptureBackend,
    SubprocessPlaybackBackend,
    format_device_report,
    list_audio_devices,
    resolve_capture_backend,
    resolve_playback_backend,
)

__all__ = [
    "AudioBackendError",
    "AudioBackendUnavailable",
    "CaptureBackend",
    "CaptureStream",
    "DeviceInfo",
    "PlaybackBackend",
    "SoundDeviceCaptureBackend",
    "SoundDevicePlaybackBackend",
    "SubprocessCaptureBackend",
    "SubprocessPlaybackBackend",
    "format_device_report",
    "list_audio_devices",
    "resolve_capture_backend",
    "resolve_playback_backend",
]
