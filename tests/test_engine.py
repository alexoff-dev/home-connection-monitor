"""Engine tests: feed synthetic one-second ticks and check how incidents are classified."""
import os
import tempfile
import unittest

from netmon import explain, report
from netmon.monitor import Monitor
from netmon.simulate import SimBackend
from netmon.store import Store

UP = {"gw": 3.0, "isp": 9.0, "i1": 15.0, "i2": 18.0, "i3": 22.0}
ROUTER_DOWN = {"gw": None, "isp": None, "i1": None, "i2": None, "i3": None}
ISP_DOWN = {"gw": 3.0, "isp": None, "i1": None, "i2": None, "i3": None}


class Engine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.tmp, "t.db"))
        self.mon = Monitor(self.store, SimBackend())
        m = self.mon
        m._reset_live()
        m.running = True
        m.sid = self.store.new_session("test", "dev", {})
        m.started = 1000.0
        m.targets = {"gw": {"host": "192.168.1.1", "role": "router", "label": "Your router", "method": "ping"},
                     "isp": {"host": "10.0.0.1", "role": "isp", "label": "Provider", "method": "ping"},
                     "i1": {"host": "1.1.1.1"}, "i2": {"host": "8.8.8.8"}, "i3": {"host": "9.9.9.9"}}
        m.net = {"iface_type": "wifi", "gateway": "192.168.1.1"}
        m.wifi_now = {"connected": True, "rssi": -60, "bssid": "aa"}
        self.t = 1000.0

    def tearDown(self):
        self.mon.pool.shutdown(wait=False)
        self.store.db.close()

    def feed(self, vals, n, has_ip=True):
        for _ in range(n):
            self.mon._on_tick(self.t, has_ip, dict(vals))
            self.t += 1

    def kinds(self):
        return [(e["kind"], e["cause"]) for e in self.mon.events]

    def test_live_list_keeps_old_outages(self):
        self.feed(UP, 10); self.feed(ROUTER_DOWN, 6); self.feed(UP, 5)
        for i in range(600):   # a long session full of small slowdowns after the outage
            self.mon.events.append({"kind": "packet_loss", "severity": "warning", "start": self.t + i,
                                    "end": self.t + i + 30, "cause": "isp", "title": "Packet loss", "values": {"loss": 3.0}})
        evs, counts = self.mon._events_for_live()
        self.assertEqual(counts, {"problems": 601, "outage": 1, "all": 601})
        self.assertLessEqual(len(evs), self.mon.MAX_LIVE_EVENTS)
        self.assertEqual(evs[-1]["kind"], "outage")       # oldest, still listed
        self.assertGreater(evs[0]["start"], evs[1]["start"])   # newest first

    def test_one_lossy_test_server_is_ignored(self):
        flaky = dict(UP); flaky["i3"] = None
        for i in range(300):   # 9.9.9.9 drops every 7th ping, the others answer every time
            self.feed(flaky if i % 7 == 0 else UP, 1)
        self.assertEqual([e for e in self.mon.events if e["kind"] == "packet_loss"], [])
        st = explain.window_stats(list(self.mon.ticks), self.mon.targets)
        self.assertEqual(st["loss"], 0)
        self.assertEqual(st["unreliable"], ["i3"])
        self.assertGreater(st["loss_by_target"]["i3"], 10)
        self.store.end_session(self.mon.sid, self.t)
        r = report.build(self.store, self.mon.sid)
        self.assertTrue(any("ignored" in f["title"] for f in r["findings"]))
        self.assertEqual(r["stats"]["loss"], 0)

    def test_real_loss_still_counts(self):
        for i in range(300):   # every server loses 1 ping in 10, at random moments: that's the line
            v = dict(UP)
            for k, off in (("i1", 0), ("i2", 3), ("i3", 6)):
                if i % 10 == off:
                    v[k] = None
            self.feed(v, 1)
        st = explain.window_stats(list(self.mon.ticks), self.mon.targets)
        self.assertAlmostEqual(st["loss"], 10, delta=0.5)
        self.assertEqual(st["unreliable"], [])

    def test_router_outage_on_wifi(self):
        self.feed(UP, 10); self.feed(ROUTER_DOWN, 6); self.feed(UP, 5)
        self.assertEqual(self.kinds(), [("outage", "router")])
        ev = self.mon.events[0]
        self.assertAlmostEqual(ev["end"] - ev["start"], 6, delta=0.01)
        self.assertIn("Wi-Fi", ev["title"])

    def test_isp_outage(self):
        self.feed(UP, 10); self.feed(ISP_DOWN, 30); self.feed(UP, 5)
        self.assertEqual(self.kinds(), [("outage", "isp_edge")])
        self.assertIn("provider", self.mon.events[0]["title"])

    def test_wifi_disconnect_is_local(self):
        self.feed(UP, 5)
        self.mon.wifi_now = {"connected": False}
        self.feed(ROUTER_DOWN, 5)
        self.mon.wifi_now = {"connected": True}
        self.feed(UP, 3)
        self.assertEqual(self.kinds(), [("outage", "local")])

    def test_blip(self):
        self.feed(UP, 5); self.feed(ISP_DOWN, 2); self.feed(UP, 3)
        self.assertEqual(self.kinds(), [("blip", "isp_edge")])

    def test_sleep_not_an_outage(self):
        self.feed(UP, 10)
        self.t += 600  # computer slept for 10 minutes
        self.feed(ROUTER_DOWN, 8)  # reconnecting after wake
        self.feed(UP, 10)
        self.assertEqual(self.kinds(), [("sleep", "device_sleep")])
        live = self.mon.live()
        self.assertEqual(live["totals"]["outages"], 0)

    def test_report(self):
        self.feed(UP, 60); self.feed(ISP_DOWN, 20); self.feed(UP, 60); self.feed(ROUTER_DOWN, 5); self.feed(UP, 30)
        self.mon.running = False
        self.store.update_session_meta(self.mon.sid, self.mon._meta())
        self.store.end_session(self.mon.sid, self.t)
        r = report.build(self.store, self.mon.sid)
        self.assertEqual(r["totals"]["outages"], 2)
        self.assertEqual(r["totals"]["home_outages"], 1)
        self.assertEqual(r["totals"]["provider_outages"], 1)
        self.assertIn(r["grade"], "ABCDF")
        self.assertTrue(r["findings"][0]["level"] == "bad")
        self.assertTrue(r["incidents"][0]["what"])


if __name__ == "__main__":
    unittest.main()


class Compare(unittest.TestCase):
    """A Wi-Fi laptop and a wired Pi recorded at the same time, then compared (including via export/import)."""

    def _session(self, store, kind, timeline):
        mon = Monitor(store, SimBackend(kind))
        mon._reset_live()
        mon.running = True
        mon.sid = store.new_session(kind, "pc" if kind == "wifi" else "pi", {})
        mon.started = 1000.0
        mon.targets = {"gw": {"host": "192.168.1.1"}, "isp": {"host": "10.0.0.1"},
                       "i1": {"host": "1.1.1.1"}, "i2": {"host": "8.8.8.8"}, "i3": {"host": "9.9.9.9"}}
        mon.net = {"iface_type": kind, "gateway": "192.168.1.1", "public_ip": "203.0.113.5",
                   "ssid": "HomeNet" if kind == "wifi" else None}
        mon.net["connection"] = "Wi-Fi HomeNet" if kind == "wifi" else "Ethernet"
        mon.wifi_now = {"connected": True, "rssi": -60} if kind == "wifi" else None
        t = 1000.0
        for vals, n in timeline:
            for _ in range(n):
                mon._on_tick(t, True, dict(vals))
                t += 1
        mon.running = False
        store.update_session_meta(mon.sid, mon._meta())
        store.end_session(mon.sid, t)
        mon.pool.shutdown(wait=False)
        return mon.sid

    def test_wifi_vs_ethernet(self):
        from netmon import compare
        tmp = tempfile.mkdtemp()
        pc_store = Store(os.path.join(tmp, "pc.db"))
        pi_store = Store(os.path.join(tmp, "pi.db"))
        wifi = self._session(pc_store, "wifi", [(UP, 60), (ROUTER_DOWN, 8), (UP, 60), (ROUTER_DOWN, 6), (UP, 40),
                                                (ISP_DOWN, 20), (UP, 60)])
        eth = self._session(pi_store, "ethernet", [(UP, 60), (UP, 8), (UP, 60), (UP, 6), (UP, 40),
                                                   (ISP_DOWN, 20), (UP, 60)])
        # Move the Pi's session to the PC, as the user would by download + upload
        imported = pc_store.import_session(pi_store.export_session(eth), "pi_Ethernet.netmon.json")
        c = compare.build(pc_store, imported, wifi)  # order shouldn't matter
        self.assertEqual(c["a"]["kind"], "wifi")
        self.assertEqual(c["main_cause"], "wifi")
        self.assertEqual(c["counts"]["a_only"], 14)
        self.assertEqual(c["counts"]["both_down"], 20)
        verdicts = [i["verdict"] for i in c["incidents"]]
        self.assertEqual(verdicts, ["Wi-Fi", "Wi-Fi", "Provider"])
        self.assertIn("Wi-Fi", c["headline"])
        pc_store.db.close()
        pi_store.db.close()
