from typing import Any


def bad_direct_mode(FrequencyMode: Any) -> Any:
    # ruleid: sonicshield-bypass-band-registry
    return FrequencyMode(name="custom", f0=50.0, f1=60.0)


def good_registry_resolution(resolve_band: Any) -> Any:
    # ok: sonicshield-bypass-band-registry
    return resolve_band("custom", f0=4200.0, f1=5100.0, sample_rate=48000)
