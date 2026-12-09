import os

os.environ["PYTHONUTF8"] = "1"


def wait_until(pred, timeout: float, interval: float = 0.05) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(interval)
    raise TimeoutError("condition not met in time")


def line_count(path) -> int:
    try:
        return open(path, "rb").read().count(b"\n")
    except OSError:
        return 0
