"""Network probes: ping, TCP connect, DNS, HTTP timing, hop discovery, public IP, speed test."""
import json
import os
import random
import re
import shutil
import socket
import ssl
import struct
import threading
import time
import urllib.request

from .util import IS_LINUX, IS_MAC, IS_WIN, is_private, median, run, run_rc

USER_AGENT = "Mozilla/5.0 (home-connection-monitor)"


# --------------------------------------------------------------------------- ping

def _checksum(data):
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return ~s & 0xFFFF


class Pinger:
    """Sends ICMP echo requests.

    Uses an unprivileged ICMP socket where the OS allows it (Linux, macOS), otherwise the
    system `ping` command, otherwise a TCP connect to port 443/80/53 as a last resort.
    """

    def __init__(self):
        self.method = None
        self._seq = random.randint(0, 30000)
        self._lock = threading.Lock()
        if not IS_WIN:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
                s.close()
                self.method = "icmp-socket"
            except OSError:
                pass
        if self.method is None and shutil.which("ping"):
            self.method = "ping-command"
        if self.method is None:
            self.method = "tcp"

    def _next_seq(self):
        with self._lock:
            self._seq = (self._seq + 1) & 0xFFFF
            return self._seq

    def ping(self, host, timeout=1.0):
        """Return the round-trip time in ms, or None if there was no reply."""
        try:
            if self.method == "icmp-socket":
                return self._ping_socket(host, timeout)
            if self.method == "ping-command":
                return self._ping_cmd(host, timeout)
            return tcp_ping(host, timeout=timeout)
        except Exception:  # noqa: BLE001
            return None

    def _ping_socket(self, host, timeout):
        seq = self._next_seq()
        payload = struct.pack("!d", time.time()) + b"netmon-probe-pad-"
        hdr = struct.pack("!BBHHH", 8, 0, 0, 0, seq)
        pkt = struct.pack("!BBHHH", 8, 0, _checksum(hdr + payload), 0, seq) + payload
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
        try:
            s.settimeout(timeout)
            t0 = time.perf_counter()
            s.sendto(pkt, (host, 0))
            deadline = t0 + timeout
            while True:
                left = deadline - time.perf_counter()
                if left <= 0:
                    return None
                s.settimeout(left)
                try:
                    data, addr = s.recvfrom(2048)
                except socket.timeout:
                    return None
                rtt = (time.perf_counter() - t0) * 1000
                if data and data[0] >> 4 == 4 and len(data) >= 20:  # macOS includes the IP header
                    data = data[(data[0] & 0x0F) * 4:]
                if len(data) >= 8 and data[0] == 0:
                    rseq = struct.unpack("!H", data[6:8])[0]
                    if rseq == seq:
                        return round(rtt, 2)
        finally:
            s.close()

    def _ping_cmd(self, host, timeout):
        if IS_WIN:
            cmd = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), host]
        elif IS_MAC:
            cmd = ["ping", "-c", "1", "-W", str(int(timeout * 1000)), host]
        else:
            cmd = ["ping", "-c", "1", "-W", str(max(1, int(round(timeout)))), host]
        t0 = time.perf_counter()
        rc, out = run_rc(cmd, timeout=timeout + 1.5)
        wall = (time.perf_counter() - t0) * 1000
        if rc != 0:
            return None
        if IS_WIN and ("TTL=" not in out.upper()):
            return None  # "Destination host unreachable" returns rc 0 on Windows
        # "time=12 ms" / "time<1ms" in English. Windows in other languages translates the unit
        # ("время=12мс"), so also accept the number written just before "TTL=". Falling back to the wall-clock
        # time would add the tens of milliseconds it takes to start ping.exe to every reading.
        m = (re.search(r"[=<]\s*([\d.,]+)\s*ms\b", out, re.I)
             or re.search(r"[=<]\s*([\d.,]+)\s*\S{0,6}\s+TTL[=:]", out, re.I))
        if m:
            v = float(m.group(1).replace(",", "."))
            return 0.5 if "<" in m.group(0) else round(v, 2)
        return round(min(wall, timeout * 1000), 2)


def tcp_ping(host, ports=(443, 80, 53), timeout=1.0):
    """Time a TCP handshake. A refused connection still proves the host is reachable."""
    for port in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        t0 = time.perf_counter()
        try:
            s.connect((host, port))
            return round((time.perf_counter() - t0) * 1000, 2)
        except ConnectionRefusedError:
            return round((time.perf_counter() - t0) * 1000, 2)
        except OSError:
            continue
        finally:
            s.close()
    return None


# --------------------------------------------------------------------------- DNS

DNS_TEST_NAMES = [
    "google.com", "youtube.com", "facebook.com", "wikipedia.org", "amazon.com", "microsoft.com",
    "apple.com", "netflix.com", "cloudflare.com", "instagram.com", "whatsapp.com", "github.com",
]


def dns_query(server, name, timeout=2.0):
    """Send one A-record query straight to `server` (bypasses OS caches).

    Returns (ms or None, rcode or error text).
    """
    qid = random.randint(0, 0xFFFF)
    q = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    for label in name.strip(".").split("."):
        q += bytes([len(label)]) + label.encode()
    q += b"\0" + struct.pack("!HH", 1, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        s.sendto(q, (server, 53))
        while True:
            data, _ = s.recvfrom(4096)
            if len(data) >= 12 and struct.unpack("!H", data[:2])[0] == qid:
                ms = round((time.perf_counter() - t0) * 1000, 2)
                rcode = data[3] & 0x0F
                if rcode in (0, 3):
                    return ms, "ok" if rcode == 0 else "nxdomain"
                return None, {2: "servfail", 5: "refused"}.get(rcode, f"rcode{rcode}")
    except socket.timeout:
        return None, "timeout"
    except OSError as e:
        return None, "error: %s" % e.strerror if getattr(e, "strerror", None) else "error"
    finally:
        s.close()


def system_resolve(name, timeout=3.0):
    """Time a lookup through the operating system resolver (what browsers use)."""
    result = {}

    def work():
        t0 = time.perf_counter()
        try:
            socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)
            result["ms"] = round((time.perf_counter() - t0) * 1000, 2)
        except OSError:
            result["ms"] = None

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    return result.get("ms")


# --------------------------------------------------------------------------- HTTP

HTTP_TARGETS = [
    ("www.google.com", "/generate_204"),
    ("www.cloudflare.com", "/cdn-cgi/trace"),
]


def http_probe(host, path="/", timeout=5.0):
    """Time each phase of loading a web page over HTTPS."""
    r = {"url": f"https://{host}{path}", "ok": False}
    t0 = time.perf_counter()
    try:
        addr = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4]
        t1 = time.perf_counter()
        r["dns_ms"] = round((t1 - t0) * 1000, 1)
        raw = socket.create_connection(addr, timeout=timeout)
        t2 = time.perf_counter()
        r["connect_ms"] = round((t2 - t1) * 1000, 1)
        ctx = ssl.create_default_context()
        s = ctx.wrap_socket(raw, server_hostname=host)
        t3 = time.perf_counter()
        r["tls_ms"] = round((t3 - t2) * 1000, 1)
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: {USER_AGENT}\r\n"
                  f"Connection: close\r\n\r\n".encode())
        first = s.recv(64)
        t4 = time.perf_counter()
        r["ttfb_ms"] = round((t4 - t3) * 1000, 1)
        r["total_ms"] = round((t4 - t0) * 1000, 1)
        m = re.match(rb"HTTP/\d\.?\d? (\d{3})", first)
        r["status"] = int(m.group(1)) if m else None
        r["ok"] = bool(m) and int(m.group(1)) < 500
        s.close()
    except socket.gaierror:
        r["error"] = "name lookup failed"
    except socket.timeout:
        r["error"] = "timed out"
    except ssl.SSLError as e:
        r["error"] = "secure connection failed (%s)" % (e.reason or "ssl")
    except OSError as e:
        r["error"] = e.strerror or str(e)
    return r


def _get(url, timeout=6.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def public_info(lookup_isp=True):
    """Public IP address, nearest Cloudflare location and (optionally) the provider name."""
    info = {}
    try:
        txt = _get("https://www.cloudflare.com/cdn-cgi/trace", timeout=5)
        kv = dict(line.split("=", 1) for line in txt.splitlines() if "=" in line)
        info["public_ip"] = kv.get("ip")
        info["country"] = kv.get("loc")
        info["cf_colo"] = kv.get("colo")
    except Exception:  # noqa: BLE001
        pass
    if lookup_isp:
        try:
            j = json.loads(_get("https://ipinfo.io/json", timeout=5))
            info.setdefault("public_ip", j.get("ip"))
            org = j.get("org") or ""
            info["isp"] = re.sub(r"^AS\d+\s+", "", org) or None
            info["asn"] = (re.match(r"^(AS\d+)", org) or [None])[0] if org else None
            info["city"] = j.get("city")
        except Exception:  # noqa: BLE001
            pass
    return info


# --------------------------------------------------------------------------- hop discovery

def trace_hops(target="1.1.1.1", max_hops=8, timeout=1.0):
    """Find the first routers on the way to the internet using TTL-limited pings.

    Returns a list of (hop_number, ip or None).
    """
    if not shutil.which("ping"):
        return []
    hops = []
    for ttl in range(1, max_hops + 1):
        if IS_WIN:
            cmd = ["ping", "-n", "1", "-i", str(ttl), "-w", str(int(timeout * 1000)), target]
        elif IS_MAC:
            cmd = ["ping", "-c", "1", "-m", str(ttl), "-W", str(int(timeout * 1000)), target]
        else:
            cmd = ["ping", "-c", "1", "-t", str(ttl), "-W", str(max(1, int(timeout))), target]
        out = run(cmd, timeout=timeout + 2)
        ips = [ip for ip in re.findall(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])", out) if ip != target]
        hop_ip = ips[0] if ips else None
        if hop_ip is None and re.search(r"(time|время|време)[=<]", out, re.I) and target in out:
            hops.append((ttl, target))
            break
        hops.append((ttl, hop_ip))
    return hops


HOME_HOP_EXTRA_MS = 3.0   # a second box at home answers within this much of your own router


def pick_path_targets(gateway, hops, pinger):
    """From the traced hops choose the 'modem' (a second private router) and the 'isp' edge router."""
    modem = isp = None
    double_nat = False
    gw_rtt = None
    for _, ip in hops:
        if not ip or ip == gateway:
            continue
        if is_private(ip) and not ip.startswith("100."):
            if modem is None and not isp:
                # A private address right after your router is either a second box at home (modem/router:
                # answers within a few ms of your router) or one of the provider's internal routers, which
                # cable and some fibre providers number privately (noticeably further away). Only the first
                # is a real "double NAT"; the second used to raise a false warning.
                if gw_rtt is None and gateway:
                    g = [x for x in (pinger.ping(gateway, 1.0) for _ in range(3)) if x is not None]
                    gw_rtt = min(g) if g else 0.0
                h = [x for x in (pinger.ping(ip, 1.0) for _ in range(3)) if x is not None]
                if h and min(h) - (gw_rtt or 0.0) <= HOME_HOP_EXTRA_MS:
                    modem = ip
                    double_nat = True
            continue
        # First public (or carrier-grade NAT) hop: the provider's edge.
        replies = [pinger.ping(ip, 1.0) for _ in range(3)]
        if any(r is not None for r in replies):
            isp = ip
            break
    if modem and not any(pinger.ping(modem, 1.0) is not None for _ in range(2)):
        modem = None
    return {"modem": modem, "isp": isp, "double_nat": double_nat}


# --------------------------------------------------------------------------- speed test

LOADED_PING_TIMEOUT = 2.0
SPEED_DOWN = "https://speed.cloudflare.com/__down?bytes=%d"
SPEED_UP = "https://speed.cloudflare.com/__up"


class SpeedTest:
    """Download/upload throughput plus latency under load (bufferbloat).

    `progress(dict)` is called with phase updates for the live dashboard.
    """

    def __init__(self, pinger, ping_target="1.1.1.1", streams=4, seconds=8.0, progress=None):
        self.pinger = pinger
        self.ping_target = ping_target
        self.streams = streams
        self.seconds = seconds
        self.progress = progress or (lambda d: None)
        self._stop = threading.Event()

    def cancel(self):
        self._stop.set()

    def _latency_sampler(self, stop, out):
        while not stop.is_set():
            out.append(self.pinger.ping(self.ping_target, LOADED_PING_TIMEOUT))
            stop.wait(0.25)

    def _phase(self, name, worker):
        total = [0]
        lock = threading.Lock()
        stop = threading.Event()
        lat = []
        errors = []

        def add(n):
            with lock:
                total[0] += n

        def run_worker():
            try:
                worker(stop, add)
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))

        sampler = threading.Thread(target=self._latency_sampler, args=(stop, lat), daemon=True)
        sampler.start()
        threads = [threading.Thread(target=run_worker, daemon=True) for _ in range(self.streams)]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        warm = 1.5  # ignore TCP slow start
        warm_bytes = None
        while time.perf_counter() - t0 < self.seconds and not self._stop.is_set():
            time.sleep(0.25)
            el = time.perf_counter() - t0
            if warm_bytes is None and el >= warm:
                warm_bytes = total[0]
            if el > 0.5:
                self.progress({"phase": name, "mbps": round(total[0] * 8 / el / 1e6, 1),
                               "elapsed": round(el, 1), "seconds": self.seconds})
            if errors and len(errors) >= self.streams:
                break
        stop.set()
        el = time.perf_counter() - t0
        for t in threads:
            t.join(2)
        sampler.join(3)
        if warm_bytes is not None and el > warm + 1:
            mbps = (total[0] - warm_bytes) * 8 / (el - warm) / 1e6
        else:
            mbps = total[0] * 8 / max(el, 0.1) / 1e6
        ok = [x for x in lat if x is not None]
        # A ping that gets no answer within 2 s while the line is full is the worst case of bufferbloat, not a
        # sample to skip: skipping them made a badly bloated line grade better than it is. Count them as 2 s.
        loaded = sorted(x if x is not None else LOADED_PING_TIMEOUT * 1000 for x in lat)
        return {"mbps": round(mbps, 1) if total[0] else None, "bytes": total[0],
                "loaded_ms": round(median(loaded), 1) if ok else None,
                "loaded_p95_ms": round(loaded[int(len(loaded) * 0.95) - 1], 1) if len(loaded) > 3 and ok else None,
                "loaded_loss": round(100 * (len(lat) - len(ok)) / len(lat), 1) if lat else None,
                "errors": errors[:2]}

    def _download(self, stop, add):
        while not stop.is_set():
            req = urllib.request.Request(SPEED_DOWN % 25_000_000, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=10) as resp:
                while not stop.is_set():
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    add(len(chunk))

    def _upload(self, stop, add):
        block = os.urandom(65536)
        size = 10_000_000

        class Body:
            def __init__(self):
                self.sent = 0

            def read(self, n=65536):
                if stop.is_set() or self.sent >= size:
                    return b""
                n = min(n, len(block), size - self.sent)
                self.sent += n
                add(n)
                return block[:n]

        while not stop.is_set():
            req = urllib.request.Request(SPEED_UP, data=Body(), method="POST",
                                         headers={"User-Agent": USER_AGENT, "Content-Length": str(size),
                                                  "Content-Type": "application/octet-stream"})
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    resp.read()
            except Exception:  # noqa: BLE001
                if stop.is_set():
                    return
                raise

    def run(self):
        self.progress({"phase": "idle latency"})
        idle = []
        for _ in range(10):
            idle.append(self.pinger.ping(self.ping_target, 2.0))
            time.sleep(0.2)
        ok = [x for x in idle if x is not None]
        idle_ms = round(median(ok), 1) if ok else None
        down = self._phase("download", self._download)
        up = self._phase("upload", self._upload) if not self._stop.is_set() else {}
        res = {"idle_ms": idle_ms, "down_mbps": down.get("mbps"), "up_mbps": up.get("mbps"),
               "down_loaded_ms": down.get("loaded_ms"), "up_loaded_ms": up.get("loaded_ms"),
               "down_loaded_p95_ms": down.get("loaded_p95_ms"), "up_loaded_p95_ms": up.get("loaded_p95_ms"),
               "errors": (down.get("errors") or []) + (up.get("errors") or []),
               "server": "Cloudflare (speed.cloudflare.com)"}
        res["bloat_ms"], res["grade"] = bufferbloat_grade(idle_ms, down.get("loaded_ms"), up.get("loaded_ms"))
        self.progress({"phase": "done", "result": res})
        return res


def bufferbloat_grade(idle, down_loaded, up_loaded):
    """Grade the increase in latency under load (same scale as the Waveform test)."""
    if idle is None:
        return None, None
    inc = [x - idle for x in (down_loaded, up_loaded) if x is not None]
    if not inc:
        return None, None
    worst = max(0.0, max(inc))
    for limit, g in ((5, "A+"), (30, "A"), (60, "B"), (200, "C"), (400, "D")):
        if worst < limit:
            return round(worst, 1), g
    return round(worst, 1), "F"
