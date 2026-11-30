"""A simulated network for demos and tests (run with --demo).

It plays a repeating 6-minute script with each kind of problem so you can see how the
dashboard and reports explain them, without touching your real network.
"""
import random
import time

# (start second, end second, problem) within each 360 s cycle
SCRIPT = [
    (40, 47, "wifi_drop"),       # Wi-Fi link to router lost (still associated)
    (70, 72, "blip_isp"),        # 2 s hiccup at the provider
    (100, 130, "weak_signal"),
    (118, 124, "roam_drop"),     # device roams to another access point and drops
    (160, 200, "congestion"),    # Wi-Fi congestion: router ping high
    (230, 262, "isp_down"),      # provider outage
    (290, 310, "dns_down"),      # router's DNS fails
    (330, 334, "disassoc"),      # Wi-Fi fully disconnected
    (345, 352, "router_reboot"), # the router itself stops answering (affects every device)
]
WIFI_ONLY = {"wifi_drop", "weak_signal", "roam_drop", "congestion", "disassoc"}


class SimBackend:
    ping_method = "simulated"

    def __init__(self, kind="wifi"):
        self.kind = kind
        # Aligned to the clock so a Wi-Fi demo and an Ethernet demo started apart still share one timeline.
        self.t0 = time.time() // 360 * 360
        self.bssid_a, self.bssid_b = "a4:2b:b0:11:22:33", "a4:2b:b0:11:22:34"
        self.roamed = False

    def _phase(self):
        sec = (time.time() - self.t0) % 360
        ph = {p for a, b, p in SCRIPT if a <= sec < b}
        return ph - WIFI_ONLY if self.kind == "ethernet" else ph

    # ------------------------------------------------------------------ probes
    def ping(self, host, timeout=0.9):
        ph = self._phase()
        time.sleep(0.01)
        if "disassoc" in ph or "wifi_drop" in ph or "roam_drop" in ph or "router_reboot" in ph:
            return None
        loss = 0.002
        gw_base = random.gauss(3, 1)
        if "weak_signal" in ph:
            loss, gw_base = 0.04, random.gauss(9, 5)
        if "congestion" in ph:
            gw_base = random.gauss(60, 35)
            loss = 0.03
        if random.random() < loss:
            return None
        if self.kind == "ethernet":
            gw_base = random.gauss(0.6, 0.15)
        gw = max(0.3, gw_base)
        if host == "192.168.1.1":
            return round(gw, 2)
        if host == "10.20.0.1":  # provider edge
            if "isp_down" in ph:
                return None
            return round(gw + random.gauss(6, 1.5), 2)
        if "isp_down" in ph or "blip_isp" in ph:
            return None
        base = {"1.1.1.1": 14, "8.8.8.8": 17, "9.9.9.9": 21}.get(host, 25)
        return round(gw + base + abs(random.gauss(0, 2.5)), 2)

    def tcp_ping(self, host, timeout=0.9):
        return self.ping(host, timeout)

    def local_ip(self):
        return None if "disassoc" in self._phase() else "192.168.1.23"

    def netinfo(self):
        if self.kind == "ethernet":
            return {"gateway": "192.168.1.1", "iface": "eth0", "iface_type": "ethernet",
                    "iface_desc": "Simulated Ethernet", "local_ip": "192.168.1.40", "dns_servers": ["192.168.1.1"],
                    "hostname": "demo-pi"}
        return {"gateway": "192.168.1.1", "iface": "wlan0", "iface_type": "wifi", "iface_desc": "Simulated Wi-Fi",
                "local_ip": "192.168.1.23", "dns_servers": ["192.168.1.1"], "hostname": "demo"}

    def wifi(self, iface):
        if self.kind == "ethernet":
            return None
        ph = self._phase()
        if "disassoc" in ph:
            return {"iface": "wlan0", "connected": False}
        rssi = random.gauss(-58, 2)
        if "weak_signal" in ph:
            rssi = random.gauss(-76, 2)
        if "roam_drop" in ph and not self.roamed:
            self.roamed = True
        elif not ph & {"weak_signal", "roam_drop"} and self.roamed and random.random() < 0.3:
            self.roamed = False
        return {"iface": "wlan0", "connected": True, "ssid": "HomeNet", "rssi": round(rssi),
                "bssid": self.bssid_b if self.roamed else self.bssid_a, "channel": 36, "band": "5 GHz",
                "freq": 5180, "tx_rate": round(random.choice([866.7, 780, 650]) if rssi > -70 else 144.4, 1),
                "phy": "Wi-Fi 5", "quality": int(2 * (rssi + 100))}

    def dns(self, server, name):
        ph = self._phase()
        if ph & {"disassoc", "wifi_drop", "roam_drop", "isp_down", "router_reboot"}:
            return None, "timeout"
        if server == "192.168.1.1" and "dns_down" in ph:
            return None, "timeout"
        return round(abs(random.gauss(18 if server == "1.1.1.1" else 25, 6)) + 2, 2), "ok"

    def system_resolve(self, name):
        return self.dns("192.168.1.1", name)[0]

    def http(self, host, path):
        ph = self._phase()
        if ph & {"disassoc", "wifi_drop", "isp_down", "dns_down", "router_reboot"}:
            return {"url": f"https://{host}{path}", "ok": False, "error": "timed out"}
        c = abs(random.gauss(20, 4))
        return {"url": f"https://{host}{path}", "ok": True, "status": 204, "dns_ms": 1.0, "connect_ms": c,
                "tls_ms": c * 2, "ttfb_ms": c * 1.2, "total_ms": c * 4.4}

    def public_info(self):
        return {"public_ip": "203.0.113.45", "isp": "Demo Telecom", "country": "BG", "city": "Sofia"}

    def trace(self):
        return [(1, "192.168.1.1"), (2, "10.20.0.1"), (3, "203.0.113.1")]

    def path_targets(self, gateway, hops):
        return {"modem": None, "isp": "10.20.0.1", "double_nat": False}

    def speedtest(self, progress):
        idle = 18.0
        fast = self.kind == "ethernet"
        for phase, mbps in (("download", 940.0 if fast else 312.0), ("upload", 480.0 if fast else 41.0)):
            for i in range(16):
                time.sleep(0.25)
                progress({"phase": phase, "mbps": round(mbps * min(1, (i + 1) / 6) + random.gauss(0, 4), 1),
                          "elapsed": (i + 1) / 4, "seconds": 4})
        res = {"idle_ms": idle, "down_mbps": 936.8 if fast else 312.4, "up_mbps": 471.5 if fast else 41.2,
               "down_loaded_ms": 39.5, "up_loaded_ms": 96.0, "server": "simulated"}
        from .probes import bufferbloat_grade
        res["bloat_ms"], res["grade"] = bufferbloat_grade(idle, 39.5, 96.0)
        progress({"phase": "done", "result": res})
        return res
