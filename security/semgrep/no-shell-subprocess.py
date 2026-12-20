import os
import subprocess


def bad_calls(arg: str) -> None:
    # ruleid: sonicshield-no-shell-subprocess
    subprocess.run(f"echo {arg}", shell=True, check=False)
    # ruleid: sonicshield-no-shell-subprocess
    subprocess.Popen(f"cat {arg}", shell=True)
    # ruleid: sonicshield-no-shell-subprocess
    os.system(f"ls {arg}")


def safe_calls(arg: str) -> None:
    # ok: sonicshield-no-shell-subprocess
    subprocess.run(["echo", arg], check=False)
    # ok: sonicshield-no-shell-subprocess
    subprocess.Popen(["cat", arg], stdout=subprocess.PIPE)
