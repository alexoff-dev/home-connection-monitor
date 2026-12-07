"""The monitoring engine: runs probes on a schedule, detects incidents, keeps live state."""
import collections
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import VERSION, explain, netinfo, networks, probes, windows
from .util import IS_MAC, eprint, jitter, median, percentile

INTERNET_TARGETS = [("i1", "1.1.1.1", "Cloudflare"), ("i2", "8.8.8.8", "Google"), ("i3", "9.9.9.9", "Quad9")]
PUBLIC_DNS = "1.1.1.1"

OUTAGE_START_TICKS = 3   # seconds of total failure before we call it an outage
OUTAGE_END_TICKS = 2     # good seconds needed to call it over
PING_TIMEOUT = 0.9
SLEEP_GAP = 15           # a pause this long between one-second ticks means the computer was asleep
WAKE_GRACE = 30          # seconds after waking during which reconnecting is not counted as an outage
DEGR_END_CHECKS = 3      # good 10-second checks in a row before a slowdown is called over
DEGR_MERGE_GAP = 300     # a slowdown that returns within 5 minutes continues the same incident

# How "close to you" each failure is: the closest failing link is the root cause.
LOCALITY = ["local", "router", "modem", "isp_edge", "isp_core", "isp", "internet"]


class RealBackend:
    """Talks to the real network."""

    def __init__(self, lookup_isp=True):
        self.pinger = probes.Pinger()
        self.lookup_isp = lookup_isp

    @property
    def ping_method(self):
        return self.pinger.method

    def ping(self, host, timeout=PING_TIMEOUT):
        return self.pinger.ping(host, timeout)

    def tcp_ping(self, host, timeout=PING_TIMEOUT):
        return probes.tcp_ping(host, ports=(80, 443, 53), timeout=timeout)

    def local_ip(self):
        return netinfo.local_ip()

    def netinfo(self):
        return netinfo.snapshot()

    def wifi(self, iface):
        return netinfo.wifi_info(iface)

    def dns(self, server, name):
        return probes.dns_query(server, name)

    def system_resolve(self, name):
        return probes.system_resolve(name)

    def http(self, host, path):
        return probes.http_probe(host, path)

    def public_info(self):
        return probes.public_info(self.lookup_isp)

    def trace(self):
        return probes.trace_hops()

    def path_targets(self, gateway, hops):
        return probes.pick_path_targets(gateway, hops, self.pinger)

    def speedtest(self, progress):
        return probes.SpeedTest(self.pinger, progress=progress).run()


class Monitor:
    def __init__(self, store, backend=None, device_name=None):
        self.store = store
        self.backend = backend or RealBackend()
        self.device = device_name or socket.gethostname()
        self.lock = threading.RLock()
        self.running = False
        self.sid = None
        self._stop = threading.Event()
        self._threads = []
        self.pool = ThreadPoolExecutor(max_workers=16)
        self._reset_live()
        self.speed = {"running": False, "progress": None, "last": None}
        self.preparing = False
        store.close_dangling_sessions()

    # ------------------------------------------------------------------ state
    def _reset_live(self):
        self.net = {}
        self.targets = {}           # key -> {"host", "role", "label", "method"}
        self.ticks = collections.deque(maxlen=3600)    # last hour, for live charts and detectors
        self.wifi_hist = collections.deque(maxlen=720)
        self.dns_hist = collections.deque(maxlen=720)
        self.http_hist = collections.deque(maxlen=120)
        self.wifi_now = None
        self.events = []            # this session's events (dicts), newest last
        self.down_streak = 0
        self.up_streak = 0
        self.down_ticks = []        # statuses during the current failure run
        self.outage = None          # open outage event
        self.degr = {}              # kind -> open degradation event
        self.degr_recent = {}       # kind -> last finished degradation event (to merge quick returns)
        self.dns_fail_streak = 0
        self.dns_ok_streak = 0
        self.dns_event = None
        self.weak_streak = 0
        self.total_ticks = 0
        self.down_seconds = 0.0
        self.baseline = {}
        self.started = None
        self.last_tick_wall = None
        self.first_tick_ts = None   # uptime counts from the first measurement, not from pressing Start
        self._win_cache = {}
        self.segments = []          # the networks used in this session: [{start, end, kind, label, key, ...}]
        self.net_refresh = threading.Event()
        self.rebase_at = None       # tick count at which to re-learn the normal ping after a network switch
        self.expect_ip_change_until = 0.0
        self.wifi_refresh = threading.Event()
        self.ip_check_at = 0
        self.last_status = "starting"
        self.asleep_seconds = 0.0
        self.wake_grace_until = 0.0

    # ------------------------------------------------------------------ control
    def start(self, name=None):
        with self.lock:
            if self.running:
                return self.sid
            self._reset_live()
            self.running = True
            self.preparing = True
            self._stop = threading.Event()
            self.started = time.time()
            self.auto_name = not (name or "").strip()
            name = (name or "").strip() or time.strftime("Session %d %b %H:%M")
            self.sid = self.store.new_session(name, self.device, {})
            t = threading.Thread(target=self._prepare_and_run, name="netmon-main", daemon=True)
            t.start()
            self._threads = [t]
            return self.sid

    def stop(self):
        with self.lock:
            if not self.running:
                return None
            self._stop.set()
            self.running = False
        deadline = time.time() + 3
        for t in self._threads:
            t.join(max(0.1, deadline - time.time()))
        now = time.time()
        with self.lock:
            if self.outage:
                self._finish_outage(now)
            for kind in list(self.degr):
                self._end_degradation(kind, now)
            if self.dns_event:
                self._end_dns_event(now)
            if self.segments:
                self.segments[-1]["end"] = now
            self.store.update_session_meta(self.sid, self._meta())
            self.store.end_session(self.sid, now)
            sid, self.sid = self.sid, None
        return sid

    def shutdown(self):
        if self.running:
            self.stop()
        self.store.commit()

    def _meta(self):
        return {"net": self.net, "targets": self.targets, "ping_method": self.backend.ping_method,
                "baseline": self.baseline, "segments": self.segments}

    # ------------------------------------------------------------------ which network
    def _net_tag(self):
        seg = self.segments[-1] if self.segments else None
        return {"net_kind": seg["kind"], "network": seg["label"]} if seg else {}

    def _describe_net(self):
        ssid = (self.wifi_now or {}).get("ssid") if self.net.get("iface_type") != "ethernet" else None
        return networks.describe(self.net.get("gateway"), ssid, self.net.get("iface_type"))

    def _begin_segment(self, ts):
        d = self._describe_net()
        if self.segments and self.segments[-1]["key"] == d["key"]:
            return None
        prev = self.segments[-1] if self.segments else None
        if prev:
            prev["end"] = ts
        ssid = (self.wifi_now or {}).get("ssid") if d["kind"] != "ethernet" else None
        seg = dict(d, start=ts, end=None, ssid=ssid, gateway=self.net.get("gateway"))
        self.segments.append(seg)
        self.net["net_kind"], self.net["connection"] = d["kind"], d["label"]
        return prev

    def _on_network_switch(self, ts):
        """This device moved to another network (e.g. from home Wi-Fi to the phone's hotspot).

        Everything learned about the old network is now wrong: the provider's router we were pinging, the
        normal ping, open slowdowns. Start a new segment, forget those, and look up the new route."""
        prev = self._begin_segment(ts)
        if prev is None:
            return
        cur = self.segments[-1]
        for kind in [k for k in self.degr if k != "weak_signal"]:
            self._end_degradation(kind, ts)
        self.degr_recent = {}
        self.baseline = {}
        self.rebase_at = self.total_ticks + 120
        # The old provider hop and "modem" belong to the other network: stop testing them until rediscovered.
        self.targets = {k: v for k, v in self.targets.items() if k not in ("modem", "isp")}
        self.expect_ip_change_until = ts + 600
        self.ip_check_at = time.time() + 15
        ev = self._point_event("network_change", "info", "local", {
            "what": "network", "from": prev["label"], "to": cur["label"], "kind_to": cur["kind"],
            "gateway_from": prev.get("gateway"), "gateway_to": cur.get("gateway"),
            "ssid_from": prev.get("ssid"), "ssid_to": cur.get("ssid"),
            "iface_from": None, "iface_to": self.net.get("iface_type")}, ts)
        self.store.update_session_meta(self.sid, self._meta())
        threading.Thread(target=self._rediscover_path, args=(cur["key"],), name="rediscover", daemon=True).start()
        return ev

    def _rediscover_path(self, key):
        gw = self.net.get("gateway")
        try:
            hops = self.backend.trace() if gw else []
            path = self.backend.path_targets(gw, hops) if hops else {}
        except Exception as e:  # noqa: BLE001
            eprint("route discovery after network switch failed:", e)
            return
        with self.lock:
            if not self.running or not self.segments or self.segments[-1]["key"] != key:
                return
            tg = dict(self.targets)
            if path.get("modem"):
                tg["modem"] = {"host": path["modem"], "role": "modem", "label": "Modem / 2nd router", "method": "ping"}
            if path.get("isp"):
                tg["isp"] = {"host": path["isp"], "role": "isp", "label": "Provider's router", "method": "ping"}
            self.targets = tg
            self.net["hops"] = hops
            self.net["double_nat"] = path.get("double_nat", False)
            self.store.update_session_meta(self.sid, self._meta())

    # ------------------------------------------------------------------ setup
    def _prepare_and_run(self):
        try:
            self._discover()
        except Exception as e:  # noqa: BLE001
            eprint("discovery failed:", e)
        self.preparing = False
        workers = [self._tick_loop, self._dns_loop, self._http_loop, self._wifi_loop, self._net_loop,
                   self._public_loop]
        for w in workers:
            t = threading.Thread(target=self._guard(w), name=w.__name__, daemon=True)
            t.start()
            self._threads.append(t)

    def _guard(self, fn):
        stop = self._stop

        def wrapper():
            while not stop.is_set():
                try:
                    fn()
                    return
                except Exception as e:  # noqa: BLE001 - keep monitoring whatever happens
                    eprint(f"{fn.__name__} error: {e!r}; restarting")
                    stop.wait(2)
        return wrapper

    def _discover(self):
        net = self.backend.netinfo()
        self.net = net
        gw = net.get("gateway")
        targets = {}
        if gw:
            method = None
            if any(self.backend.ping(gw, 1.0) is not None for _ in range(3)):
                method = "ping"
            elif self.backend.tcp_ping(gw, 1.0) is not None:
                method = "tcp"
            if method:
                targets["gw"] = {"host": gw, "role": "router", "label": "Your router", "method": method}
            else:
                net["gateway_silent"] = True
        hops = self.backend.trace() if gw else []
        net["hops"] = hops
        path = self.backend.path_targets(gw, hops) if hops else {}
        net["double_nat"] = path.get("double_nat", False)
        if path.get("modem"):
            targets["modem"] = {"host": path["modem"], "role": "modem", "label": "Modem / 2nd router",
                                "method": "ping"}
        if path.get("isp"):
            targets["isp"] = {"host": path["isp"], "role": "isp", "label": "Provider's router",
                              "method": "ping"}
        for key, host, label in INTERNET_TARGETS:
            targets[key] = {"host": host, "role": "internet", "label": label, "method": "ping"}
        self.targets = targets
        if net.get("iface_type") == "wifi" or net.get("iface_type") == "unknown":
            w = self.backend.wifi(net.get("iface"))
            if w and net.get("iface_type") == "unknown" and w.get("connected"):
                net["iface_type"] = "wifi"
            self.wifi_now = w
        if self.wifi_now and self.wifi_now.get("ssid"):
            net["ssid"] = self.wifi_now["ssid"]
        net.update(self.backend.public_info() or {})
        self.ip_check_at = time.time() + 900
        net["connection"] = explain.connection_label(net)
        self._begin_segment(self.started or time.time())
        if getattr(self, "auto_name", False):
            # e.g. "raspberrypi · Ethernet · 30 Nov 18:50" or "LAPTOP · Wi-Fi HomeNet · 30 Nov 18:50"
            self.store.rename_session(self.sid, f"{self.device} · {net['connection']} · "
                                                f"{time.strftime('%d %b %H:%M', time.localtime(self.started))}")
        self.store.update_session_meta(self.sid, self._meta())

    # ------------------------------------------------------------------ ping loop
    def _probe(self, key):
        t = self.targets.get(key)
        if t is None:   # removed by a network switch while this second's pings were starting
            return None
        if t.get("method") == "tcp":
            return self.backend.tcp_ping(t["host"], PING_TIMEOUT)
        return self.backend.ping(t["host"], PING_TIMEOUT)

    def _tick_loop(self):
        stop = self._stop
        nxt = time.time()
        while not stop.is_set():
            ts = time.time()
            keys = list(self.targets)
            futs = {k: self.pool.submit(self._probe, k) for k in keys}
            has_ip = self.backend.local_ip() is not None
            vals = {}
            for k, f in futs.items():
                try:
                    vals[k] = f.result(timeout=PING_TIMEOUT + 1.5)
                except Exception:  # noqa: BLE001
                    vals[k] = None
            self._on_tick(ts, has_ip, vals)
            nxt += 1.0
            delay = nxt - time.time()
            if delay < -2:
                nxt = time.time()
                delay = 0
            stop.wait(max(0.0, delay))

    def _classify(self, has_ip, v):
        inet = [v.get(k) for k, _, _ in INTERNET_TARGETS]
        if any(x is not None for x in inet):
            return "up"
        wifi_down = (self.net.get("iface_type") == "wifi" and self.wifi_now is not None
                     and self.wifi_now.get("connected") is False)
        if not has_ip or wifi_down:
            return "local"
        if "gw" in self.targets and v.get("gw") is None:
            return "router"
        if "modem" in self.targets and v.get("modem") is None:
            return "modem"
        if "isp" in self.targets:
            return "isp_core" if v.get("isp") is not None else "isp_edge"
        if "gw" in self.targets:
            return "isp"
        return "internet"

    def _on_tick(self, ts, has_ip, vals):
        status = self._classify(has_ip, vals)
        with self.lock:
            if not self.running:
                return
            if self.ticks and ts - self.ticks[-1][0] > SLEEP_GAP:
                self._on_wake(self.ticks[-1][0], ts)
            if status != "up" and ts < self.wake_grace_until:
                status = "waking"  # the network is still reconnecting after sleep: not an outage
            self.total_ticks += 1
            if self.first_tick_ts is None:
                self.first_tick_ts = ts
            self.last_tick_wall = time.time()
            self.ticks.append((ts, status, has_ip, vals))
            self.store.add_tick(self.sid, ts, status, has_ip, vals)
            self.last_status = status
            if status == "waking":
                pass
            elif status != "up":
                if self.down_streak == 0:
                    self.wifi_refresh.set()  # look at the Wi-Fi radio right away
                    self.down_start = ts
                    self.pre_wifi = dict(self.wifi_now or {})
                self.down_streak += 1
                self.up_streak = 0
                self.down_ticks.append(status)
                if self.outage is None and self.down_streak >= OUTAGE_START_TICKS:
                    self._open_outage()
                elif self.outage is not None:
                    self.outage["statuses"] = list(self.down_ticks)
            else:
                self.up_streak += 1
                if self.outage is not None:
                    if self.up_streak >= OUTAGE_END_TICKS:
                        end_ts = self.ticks[-OUTAGE_END_TICKS][0]
                        self._finish_outage(end_ts)
                        self.down_streak = 0
                        self.down_ticks = []
                elif self.down_streak:
                    self._record_blip(ts)
                    self.down_streak = 0
                    self.down_ticks = []
            if self.total_ticks % 10 == 0:
                self._check_degradation(ts)
            if self.total_ticks == 120 or self.total_ticks % 600 == 0 or self.total_ticks == self.rebase_at:
                self._update_baseline(since_switch=self.total_ticks == self.rebase_at)

    def _on_wake(self, last_ts, ts):
        """The clock jumped: this computer was asleep (or the program was frozen)."""
        gap_start = last_ts + 1
        if self.outage:
            self._finish_outage(gap_start)
        self.down_streak = self.up_streak = 0
        self.down_ticks = []
        for kind in list(self.degr):
            self._end_degradation(kind, gap_start)
        self.degr_recent = {}  # don't join slowdowns across a period that wasn't measured
        self.asleep_seconds += ts - gap_start
        self.wake_grace_until = ts + WAKE_GRACE
        ev = {"kind": "sleep", "severity": "info", "start": gap_start, "end": ts, "cause": "device_sleep",
              "iface_type": self.net.get("iface_type"), **self._net_tag()}
        ev["title"] = explain.title(ev)
        ev["id"] = self.store.add_event(self.sid, "sleep", "info", gap_start, ts, "device_sleep", ev["title"], {})
        self.events.append(ev)
        self.wifi_refresh.set()

    # ------------------------------------------------------------------ outages
    def _open_outage(self):
        self.degr_recent = {}  # a slowdown after an outage is a new incident
        cause = explain.root_cause(self.down_ticks)
        ev = {"kind": "outage", "severity": "critical", "start": self.down_start, "end": None,
              "cause": cause, "statuses": list(self.down_ticks), "wifi_before": self.pre_wifi,
              "iface_type": self.net.get("iface_type"), **self._net_tag()}
        ev["title"] = explain.title(ev)
        ev["id"] = self.store.add_event(self.sid, "outage", "critical", ev["start"], None, cause, ev["title"],
                                        self._event_detail(ev))
        self.outage = ev
        self.events.append(ev)

    def _event_detail(self, ev):
        return {k: ev.get(k) for k in ("statuses", "wifi_before", "wifi_after", "iface_type", "ip_before",
                                        "ip_after", "context", "values", "where", "net_kind", "network")
                if ev.get(k) is not None}

    def _finish_outage(self, end_ts):
        ev = self.outage
        self.outage = None
        ev["end"] = end_ts
        ev["statuses"] = list(self.down_ticks)
        ev["cause"] = explain.root_cause(self.down_ticks)
        ev["wifi_after"] = dict(self.wifi_now or {})
        ev["context"] = explain.outage_context(ev)
        ev["title"] = explain.title(ev)
        self.down_seconds += end_ts - ev["start"]
        self.store.update_event(ev["id"], end=end_ts, cause=ev["cause"], title=ev["title"],
                                detail=self._event_detail(ev))
        self.store.commit()
        # A provider reconnect often hands out a new public address: check soon.
        self.ip_check_at = time.time() + 20
        self.ip_check_event = ev

    def _record_blip(self, ts):
        cause = explain.root_cause(self.down_ticks)
        ev = {"kind": "blip", "severity": "info", "start": self.down_start, "end": ts, "cause": cause,
              "statuses": list(self.down_ticks), "iface_type": self.net.get("iface_type"), **self._net_tag()}
        ev["title"] = explain.title(ev)
        ev["id"] = self.store.add_event(self.sid, "blip", "info", ev["start"], ts, cause, ev["title"],
                                        self._event_detail(ev))
        self.events.append(ev)

    def _point_event(self, kind, severity, cause, values, ts=None):
        ts = ts or time.time()
        ev = {"kind": kind, "severity": severity, "start": ts, "end": ts, "cause": cause, "values": values,
              "iface_type": self.net.get("iface_type"), **self._net_tag()}
        ev["title"] = explain.title(ev)
        ev["id"] = self.store.add_event(self.sid, kind, severity, ts, ts, cause, ev["title"],
                                        self._event_detail(ev))
        self.events.append(ev)
        return ev

    # ------------------------------------------------------------------ degradation
    def _update_baseline(self, since_switch=False):
        start = self.segments[-1]["start"] if self.segments else 0
        rows = [t for t in self.ticks if t[1] == "up" and t[0] >= start]
        best = [min(x for x in (t[3].get(k) for k, _, _ in INTERNET_TARGETS) if x is not None)
                for t in rows if any(t[3].get(k) is not None for k, _, _ in INTERNET_TARGETS)]
        gw = [t[3].get("gw") for t in rows if t[3].get("gw") is not None]
        if best:
            self.baseline["internet"] = round(percentile(best, 20), 2)
        if gw:
            self.baseline["gw"] = round(percentile(gw, 20), 2)

    def window_stats(self, seconds=30):
        now = time.time()
        rows = [t for t in self.ticks if t[0] >= now - seconds]
        return explain.window_stats(rows, self.targets)

    def _check_degradation(self, ts):
        if self.speed["running"] or ts < getattr(self, "speed_quiet_until", 0) or self.outage \
                or "internet" not in self.baseline:
            return
        rows = [t for t in list(self.ticks)[-30:] if t[1] == "up"]
        if len(rows) < 20:
            return
        st = explain.window_stats(rows, self.targets)
        base = self.baseline["internet"]
        gw_base = self.baseline.get("gw")
        local = (st.get("gw_loss") or 0) >= 3 or (
            gw_base is not None and st.get("gw_med") is not None and st["gw_med"] > gw_base + 25)
        where = "local" if local else "isp"
        checks = {
            "packet_loss": (st.get("loss") or 0) >= 5,
            "high_latency": st.get("med") is not None and st["med"] > max(base * 2.5, base + 50),
            "jitter": (st.get("jitter") or 0) > 30,
        }
        # A slowdown ends only once the value is clearly back to normal, not as soon as it dips just under
        # the alarm level. Without this gap, a connection hovering around the limit opened a new incident
        # every minute or two (hundreds per day for one steady problem).
        cleared = {
            "packet_loss": (st.get("loss") or 0) < 2,
            "high_latency": st.get("med") is None or st["med"] <= max(base * 2, base + 35),
            "jitter": (st.get("jitter") or 0) <= 20,
        }
        for kind, bad in checks.items():
            ev = self.degr.get(kind)
            if bad and ev is None:
                prev = self.degr_recent.get(kind)
                if prev is not None and prev.get("end") is not None and rows[0][0] - prev["end"] <= DEGR_MERGE_GAP:
                    # The same problem came back after a short pause: continue that incident.
                    ev = prev
                    ev["end"] = None
                    ev["good_checks"] = 0
                    self._accumulate(ev, st)
                    self.store.reopen_event(ev["id"])
                    self.degr[kind] = ev
                    continue
                ev = {"kind": kind, "severity": "warning", "start": rows[0][0], "end": None, "cause": where,
                      "where": where, "values": dict(st), "iface_type": self.net.get("iface_type"), **self._net_tag(), "good_checks": 0}
                self._accumulate(ev, st, first=True)
                ev["title"] = explain.title(ev)
                ev["id"] = self.store.add_event(self.sid, kind, "warning", ev["start"], None, where, ev["title"],
                                                self._event_detail(ev))
                self.degr[kind] = ev
                self.events.append(ev)
            elif ev is not None:
                self._accumulate(ev, st)
                if bad or not cleared[kind]:
                    ev["good_checks"] = 0
                else:
                    ev["good_checks"] = ev.get("good_checks", 0) + 1
                    if ev["good_checks"] >= DEGR_END_CHECKS:
                        self._end_degradation(kind, ts)

    DEGR_KEYS = ("loss", "med", "jitter", "gw_loss", "gw_med")

    @classmethod
    def _accumulate(cls, ev, st, first=False):
        """Keep a slowdown's figures as the average over its whole duration, plus the worst half-minute.

        The text used to show only the worst 30-second window, so a steady 3% loss was reported as "about
        10% lost" (one unlucky half-minute) while the packet loss tile, averaging 5 minutes, said 3%."""
        v = ev["values"]
        sums = ev.setdefault("_sums", {})
        n = ev["_n"] = ev.get("_n", 0) + 1
        peak = v.setdefault("peak", {})
        for k in cls.DEGR_KEYS:
            x = st.get(k)
            if x is None:
                continue
            cnt_key = "_cnt_" + k
            sums[k] = (0 if first else sums.get(k, 0)) + x
            ev[cnt_key] = (0 if first else ev.get(cnt_key, 0)) + 1
            v[k] = round(sums[k] / ev[cnt_key], 2)
            if peak.get(k) is None or x > peak[k]:
                peak[k] = x
        return n

    def _end_degradation(self, kind, ts):
        ev = self.degr.pop(kind)
        ev["end"] = ts
        self.degr_recent[kind] = ev
        ev["title"] = explain.title(ev)
        self.store.update_event(ev["id"], end=ts, title=ev["title"], detail=self._event_detail(ev))

    # ------------------------------------------------------------------ DNS
    def _dns_loop(self):
        stop = self._stop
        names = probes.DNS_TEST_NAMES
        i = 0
        while not stop.wait(5):
            name = names[i % len(names)]
            i += 1
            ts = time.time()
            servers = [(s, "system") for s in (self.net.get("dns_servers") or [])[:3]]
            if PUBLIC_DNS not in [s for s, _ in servers]:
                servers.append((PUBLIC_DNS, "public"))
            futs = [(s, role, self.pool.submit(self.backend.dns, s, name)) for s, role in servers]
            results = []
            for s, role, f in futs:
                try:
                    ms, res = f.result(timeout=4)
                except Exception:  # noqa: BLE001
                    ms, res = None, "error"
                results.append((s, role, ms, res))
            sys_rows = [r for r in results if r[1] == "system"]
            if sys_rows and not any(r[2] is not None for r in sys_rows) and self.last_status == "up":
                # Before raising a DNS alarm, ask the operating system's own resolver (what browsers use).
                # If it works, the listed servers simply aren't the ones really in use (VPN adapters,
                # resolvers that only accept DNS-over-HTTPS...), so we stop testing them directly.
                ms = self.backend.system_resolve(name)
                if ms is not None:
                    self.dns_bypass_streak = getattr(self, "dns_bypass_streak", 0) + 1
                    results = [r for r in results if r[1] != "system"]
                    results.append(("system", "system", ms, "ok"))
                    if self.dns_bypass_streak >= 2:
                        with self.lock:
                            self.net["dns_unreachable"] = [r[0] for r in sys_rows]
                            self.net["dns_servers"] = []
            elif sys_rows:
                self.dns_bypass_streak = 0
            if not sys_rows:
                ms = self.backend.system_resolve(name)
                results.append(("system", "system", ms, "ok" if ms is not None else "failed"))
            with self.lock:
                if not self.running:
                    return
                for s, role, ms, res in results:
                    self.store.add_dns(self.sid, ts, s, role, name, ms, res)
                self.dns_hist.append((ts, results))
                self._check_dns(ts, results)

    def _check_dns(self, ts, results):
        sys_res = [r for r in results if r[1] == "system"]
        pub_res = [r for r in results if r[1] == "public"]
        sys_ok = any(r[2] is not None for r in sys_res)
        pub_ok = any(r[2] is not None for r in pub_res) if pub_res else None
        internet_up = self.last_status == "up"
        if not sys_ok and internet_up:
            self.dns_fail_streak += 1
            self.dns_ok_streak = 0
            if self.dns_event is None and self.dns_fail_streak >= 2:
                ev = {"kind": "dns", "severity": "critical", "start": ts - 5, "end": None,
                      "cause": "dns_system" if pub_ok else "dns_all",
                      "values": {"servers": [r[0] for r in sys_res], "public_ok": pub_ok},
                      "iface_type": self.net.get("iface_type"), **self._net_tag()}
                ev["title"] = explain.title(ev)
                ev["id"] = self.store.add_event(self.sid, "dns", "critical", ev["start"], None, ev["cause"],
                                                ev["title"], self._event_detail(ev))
                self.dns_event = ev
                self.events.append(ev)
        else:
            self.dns_ok_streak += 1
            self.dns_fail_streak = 0
            if self.dns_event is not None and self.dns_ok_streak >= 2:
                self._end_dns_event(ts)

    def _end_dns_event(self, ts):
        ev = self.dns_event
        self.dns_event = None
        ev["end"] = ts
        ev["title"] = explain.title(ev)
        self.store.update_event(ev["id"], end=ts, title=ev["title"], detail=self._event_detail(ev))

    # ------------------------------------------------------------------ HTTP
    def _http_loop(self):
        stop = self._stop
        i = 0
        while not stop.wait(30 if i else 3):
            host, path = probes.HTTP_TARGETS[i % len(probes.HTTP_TARGETS)]
            i += 1
            if self.speed["running"]:
                continue
            r = self.backend.http(host, path)
            ts = time.time()
            with self.lock:
                if not self.running:
                    return
                self.store.add_http(self.sid, ts, r)
                self.http_hist.append((ts, r))

    # ------------------------------------------------------------------ Wi-Fi
    def _wifi_loop(self):
        stop = self._stop
        interval = 15 if IS_MAC else 5
        while not stop.is_set():
            if self.net.get("iface_type") == "wifi":
                w = self.backend.wifi(self.net.get("iface"))
                if w is not None:
                    self._on_wifi(time.time(), w)
            self.wifi_refresh.wait(interval)
            self.wifi_refresh.clear()

    def _on_wifi(self, ts, w):
        with self.lock:
            if not self.running:
                return
            prev = self.wifi_now or {}
            self.wifi_now = w
            self.store.add_wifi(self.sid, ts, w)
            self.wifi_hist.append((ts, w))
            if w.get("connected") and w.get("ssid") and prev.get("ssid") and w["ssid"] != prev["ssid"]:
                # Another Wi-Fi network (e.g. the phone's hotspot): look up the new router address right away,
                # the network loop then records the switch. Not an access-point "roam".
                self.net_refresh.set()
            elif prev.get("connected") and w.get("connected"):
                if prev.get("bssid") and w.get("bssid") and prev["bssid"] != w["bssid"]:
                    self._point_event("roam", "info", "wifi",
                                      {"from": prev.get("bssid"), "to": w.get("bssid"),
                                       "rssi_before": prev.get("rssi"), "rssi_after": w.get("rssi"),
                                       "band_before": prev.get("band"), "band_after": w.get("band")}, ts)
                elif prev.get("channel") and w.get("channel") and prev["channel"] != w["channel"]:
                    self._point_event("channel_change", "info", "wifi",
                                      {"from": prev.get("channel"), "to": w.get("channel"),
                                       "band_before": prev.get("band"), "band_after": w.get("band")}, ts)
            rssi = w.get("rssi")
            ev = self.degr.get("weak_signal")
            if w.get("connected") and rssi is not None and rssi < -72:
                self.weak_streak += 1
                if ev is None and self.weak_streak >= 2:
                    ev = {"kind": "weak_signal", "severity": "warning", "start": ts, "end": None, "cause": "wifi",
                          "values": {"rssi": rssi, "min_rssi": rssi}, "iface_type": "wifi", **self._net_tag()}
                    ev["title"] = explain.title(ev)
                    ev["id"] = self.store.add_event(self.sid, "weak_signal", "warning", ts, None, "wifi",
                                                    ev["title"], self._event_detail(ev))
                    self.degr["weak_signal"] = ev
                    self.events.append(ev)
                elif ev is not None:
                    ev["values"]["min_rssi"] = min(ev["values"]["min_rssi"], rssi)
            else:
                self.weak_streak = 0
                if ev is not None and (rssi is None or rssi > -70):
                    self._end_degradation("weak_signal", ts)

    # ------------------------------------------------------------------ network changes
    def _net_loop(self):
        stop = self._stop
        while not stop.is_set():
            self.net_refresh.wait(15)
            self.net_refresh.clear()
            if stop.is_set():
                return
            n = self.backend.netinfo()
            with self.lock:
                if not self.running:
                    return
                old = self.net
                gw_changed = bool(n.get("gateway") and old.get("gateway") and n["gateway"] != old["gateway"])
                if gw_changed and "gw" in self.targets:
                    tg = dict(self.targets)
                    tg["gw"] = dict(tg["gw"], host=n["gateway"])
                    self.targets = tg
                if n.get("dns_servers") and old.get("dns_unreachable"):
                    n["dns_servers"] = [x for x in n["dns_servers"] if x not in old["dns_unreachable"]]
                for k in ("gateway", "iface", "iface_type", "iface_desc", "local_ip", "dns_servers"):
                    if n.get(k):
                        old[k] = n[k]
                if self._describe_net()["key"] != (self.segments[-1]["key"] if self.segments else None):
                    self._on_network_switch(time.time())

    def _public_loop(self):
        stop = self._stop
        while not stop.wait(5):
            if time.time() < self.ip_check_at or self.last_status != "up":
                continue
            self.ip_check_at = time.time() + 900
            info = self.backend.public_info() or {}
            ip = info.get("public_ip")
            with self.lock:
                if not self.running or not ip:
                    continue
                old = self.net.get("public_ip")
                if old and ip != old:
                    linked = getattr(self, "ip_check_event", None)
                    switched = time.time() < self.expect_ip_change_until
                    # Moving to another network (e.g. the phone's hotspot) always changes the public address:
                    # that is expected, not a sign of an unstable line.
                    self._point_event("ip_change", "info" if switched else "warning", "isp",
                                      {"from": old, "to": ip, "after_outage": bool(linked) and not switched,
                                       "after_switch": switched})
                    self.expect_ip_change_until = 0
                    if linked:
                        linked.setdefault("context", []).append("ip_changed")
                        self.store.update_event(linked["id"], detail=self._event_detail(linked))
                self.ip_check_event = None
                self.net.update({k: v for k, v in info.items() if v})
                self.store.update_session_meta(self.sid, self._meta())

    # ------------------------------------------------------------------ speed test
    def run_speedtest(self):
        with self.lock:
            if self.speed["running"]:
                return False
            self.speed = {"running": True, "progress": {"phase": "starting"}, "last": self.speed.get("last")}

        def progress(d):
            self.speed["progress"] = d

        def work():
            started = time.time()
            try:
                r = self.backend.speedtest(progress)
                r["started"] = started
                r["ts"] = time.time()
                if r.get("down_mbps") is None and r.get("up_mbps") is None:
                    r["error"] = explain.speed_error("; ".join(r.get("errors") or []))
                self.speed["last"] = r
                if self.sid:
                    self.store.add_speedtest(self.sid, r["ts"], r)
                    with self.lock:
                        self.events.append({"kind": "speedtest", "severity": "info", "start": r["ts"],
                                            "end": r["ts"], "cause": None, "values": r,
                                            "title": explain.title({"kind": "speedtest", "values": r})})
            except Exception as e:  # noqa: BLE001
                self.speed["last"] = {"error": explain.speed_error(str(e)), "raw_error": str(e), "ts": time.time()}
            finally:
                self.speed["running"] = False
                self.speed_quiet_until = time.time() + 30  # the next 30 s window still holds speed-test seconds

        threading.Thread(target=work, name="speedtest", daemon=True).start()
        return True

    # ------------------------------------------------------------------ live view
    def live(self, window=3600):
        with self.lock:
            now = time.time()
            ticks = list(self.ticks)
            out = {
                "version": VERSION,
                "running": self.running, "preparing": self.preparing, "now": now, "device": self.device,
                "session": None, "network": dict(self.net), "targets": self.targets,
                "ping_method": self.backend.ping_method, "speed": self.speed, "wifi": self.wifi_now,
            }
            if self.sid:
                s = self.store.session(self.sid)
                out["session"] = {"id": self.sid, "name": s["name"], "started": s["started"]}
            out["current"] = explain.current_state(self, ticks)
            out["kpi"] = {
                "last_minute": explain.window_stats([t for t in ticks if t[0] >= now - 60], self.targets),
                "last_5min": explain.window_stats([t for t in ticks if t[0] >= now - 300], self.targets),
            }
            dn = [r for _, res in list(self.dns_hist)[-12:] for r in res if r[1] == "system" and r[2] is not None]
            out["kpi"]["dns_ms"] = round(median([r[2] for r in dn]), 1) if dn else None
            last_dns = self.dns_hist[-1][1] if self.dns_hist else []
            out["dns_last"] = [{"server": r[0], "role": r[1], "ms": r[2], "result": r[3]} for r in last_dns]
            out["http_last"] = self.http_hist[-1][1] if self.http_hist else None
            elapsed = (now - self.started - self.asleep_seconds) if self.started and self.running else 0
            # Uptime is measured from the first measurement: the 5-20 s spent finding the router and the route
            # at the start were counted as "online" time before, which flattered short sessions.
            measured = (now - self.first_tick_ts - self.asleep_seconds) if self.first_tick_ts and self.running else 0
            down = self.down_seconds + ((now - self.outage["start"]) if self.outage else 0)
            outages = [e for e in self.events if e["kind"] == "outage"]
            out["totals"] = {
                "elapsed": elapsed,
                "uptime_pct": round(max(0.0, 100 * (1 - down / measured)), 2) if measured > 5 else None,
                "downtime": round(down, 1),
                "outages": len(outages),
                "blips": sum(1 for e in self.events if e["kind"] == "blip"),
                "asleep": round(self.asleep_seconds),
                "issues": sum(1 for e in self.events if e["severity"] in ("warning", "critical")),
            }
            out["wifi_series"] = [[round(ts, 1), w.get("rssi"), w.get("tx_rate")] for ts, w in list(self.wifi_hist)[-180:]]
            out["baseline"] = self.baseline
            out["health"] = explain.health(out["kpi"]["last_5min"], out["current"].get("level"))
            out["incident_counts"] = {
                "total": sum(1 for e in self.events if e["severity"] in ("critical", "warning")),
                "outages": sum(1 for e in self.events if e["kind"] == "outage"),
                "warnings": sum(1 for e in self.events if e["severity"] == "warning"),
                "slowdowns": sum(1 for e in self.events if e["kind"] in ("packet_loss", "high_latency", "jitter")),
                "dns": sum(1 for e in self.events if e["kind"] == "dns"),
                "blips": sum(1 for e in self.events if e["kind"] == "blip"),
            }
            out["timeline"] = self._timeline(now)
            out["events"], out["event_counts"] = self._events_for_live()
            if self.running and self.sid and ticks:
                out["window"] = windows.summary(self, ticks, now, window)
                if window and window <= 300 and out["current"].get("level") == "bad":
                    out["window"]["health"] = explain.health(out["window"]["stats"], "bad")
            return out

    MAX_LIVE_EVENTS = 400

    def _events_for_live(self):
        """Events for the Live list, newest first. Outages, DNS failures and sleep are always kept, however
        long the session runs; the many smaller notes are trimmed to the newest ones so the page stays light."""
        evs = self.events
        counts = {"problems": sum(1 for e in evs if e["severity"] in ("critical", "warning")),
                  "outage": sum(1 for e in evs if e["kind"] == "outage"), "all": len(evs)}
        if len(evs) <= self.MAX_LIVE_EVENTS:
            keep = evs
        else:
            pinned = {id(e) for e in evs if e["kind"] in ("outage", "dns", "sleep")}
            rest = [e for e in evs if id(e) not in pinned]
            room = max(self.MAX_LIVE_EVENTS - len(pinned), 100)
            pinned |= {id(e) for e in rest[-room:]}
            keep = [e for e in evs if id(e) in pinned]
        return [explain.event_view(e) for e in keep][::-1], counts

    def _timeline(self, now):
        """Per-minute summary of the whole session for the scrollable outage timeline (cached 10 s)."""
        if not self.sid:
            return None
        cache = getattr(self, "_tl_cache", None)
        if cache and cache[0] == self.sid and now - cache[1] < 10:
            return cache[2]
        rows = self.store.query(
            "SELECT CAST(ts / 60 AS INTEGER) AS m, COUNT(*) AS n, "
            "SUM(CASE WHEN status NOT IN ('up', 'waking') THEN 1 ELSE 0 END) AS down "
            "FROM ticks WHERE session_id=? GROUP BY m ORDER BY m", (self.sid,))
        tl = {"start": self.started, "minutes": [[r["m"] * 60, r["n"], r["down"]] for r in rows]}
        self._tl_cache = (self.sid, now, tl)
        return tl
