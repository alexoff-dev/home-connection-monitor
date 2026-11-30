"""Engine tests: feed synthetic one-second ticks and check how incidents are classified."""
import os
import tempfile
import unittest

from netmon import report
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
