import tempfile
from pathlib import Path


def bad_temp() -> None:
    # ruleid: sonicshield-insecure-tempfile
    p = tempfile.mktemp()
    # ruleid: sonicshield-insecure-tempfile
    Path("/tmp/sonic_secret.wav").write_bytes(b"123")
    del p


def safe_temp() -> None:
    # ok: sonicshield-insecure-tempfile
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp).joinpath("safe.wav").write_bytes(b"123")
