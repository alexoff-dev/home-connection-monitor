"""Small helpers shared by all modules."""
import ipaddress
import os
import platform
import subprocess
import sys

SYSTEM = platform.system()  # 'Linux', 'Darwin', 'Windows'
IS_WIN = SYSTEM == "Windows"
IS_MAC = SYSTEM == "Darwin"
IS_LINUX = SYSTEM == "Linux"

_NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW


def run(cmd, timeout=5.0):
    """Run a command and return its stdout as text ('' on any failure)."""
    try:
        out = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            creationflags=_NO_WINDOW, stdin=subprocess.DEVNULL,
        )
        raw = out.stdout or b""
        for enc in ("utf-8", "cp866", "cp1251", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def run_rc(cmd, timeout=5.0):
    """Run a command and return (returncode, text)."""
    try:
        out = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            creationflags=_NO_WINDOW, stdin=subprocess.DEVNULL,
        )
        return out.returncode, (out.stdout or b"").decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError, ValueError):
        return -1, ""


def is_private(ip):
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a in ipaddress.ip_network("100.64.0.0/10")
    except ValueError:
        return False


def is_cgnat(ip):
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10")
    except ValueError:
        return False


def data_dir():
    if os.environ.get("NETMON_DATA"):
        d = os.environ["NETMON_DATA"]
    elif IS_WIN:
        d = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "netmon")
    else:
        d = os.path.join(os.path.expanduser("~"), ".netmon")
    os.makedirs(d, exist_ok=True)
    return d


def percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def median(values):
    return percentile(values, 50)


def mean(values):
    return sum(values) / len(values) if values else None


def jitter(rtts):
    """Mean absolute difference between consecutive successful round trips (ms)."""
    vals = [r for r in rtts if r is not None]
    if len(vals) < 2:
        return None
    return sum(abs(vals[i] - vals[i - 1]) for i in range(1, len(vals))) / (len(vals) - 1)


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)
