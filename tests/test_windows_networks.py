"""Tests for the Live tab time windows, network (hotspot) detection, incident areas and this round's fixes."""
import os
import tempfile
import time
import unittest
from unittest import mock

from netmon import explain, netinfo, networks, probes, report, windows
from netmon.monitor import Monitor
from netmon.simulate import SimBackend
from netmon.store import Store

UP = {"gw": 3.0, "isp": 9.0, "i1": 15.0, "i2": 18.0, "i3": 22.0}
WIFI_DOWN = {"gw": None, "isp": None, "i1": None, "i2": None, "i3": None}
ISP_DOWN = {"gw": 3.0, "isp": None, "i1": None, "i2": None, "i3": None}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.tmp, "t.db"))
        self.mon = Monitor(self.store, SimBackend())
        m = self.mon
        m._reset_live()
        m.running = True
        m.sid = self.store.new_session("test", "dev", {})
        self.t = time.time() - 5900
        m.started = self.t
        self.store.query("UPDATE sessions SET started=? WHERE id=?", (self.t, m.sid))
        m.targets = {"gw": {"host": "192.168.0.1", "role": "router", "label": "Your router", "method": "ping"},
                     "isp": {"host": "85.196.152.2", "role": "isp", "label": "Provider", "method": "ping"},
                     "i1": {"host": "1.1.1.1"}, "i2": {"host": "8.8.8.8"}, "i3": {"host": "9.9.9.9"}}
        m.net = {"iface_type": "wifi", "gateway": "192.168.0.1"}
        m.wifi_now = {"connected": True, "rssi": -60, "bssid": "aa", "ssid": "A1_A5B6_5G"}
        m._begin_segment(self.t)

    def tearDown(self):
        self.mon.pool.shutdown(wait=False)
        self.store.db.close()

    def feed(self, vals, n):
        for _ in range(n):
            self.mon._on_tick(self.t, True, dict(vals))
            self.t += 1


class TimeWindows(Base):
    def test_sql_stats_match_memory_stats(self):
        flaky = dict(UP, i1=None)
        for i in range(1800):
            v = dict(UP, i2=15.0 + (i % 5), gw=3.0 + (i % 3) * 0.5)
            self.feed(flaky if i % 9 == 0 else v, 1)
        self.store.commit()
        rows = list(self.mon.ticks)
        mem = explain.window_stats(rows, self.mon.targets)
        sql = windows.sql_stats(self.store, self.mon.sid, rows[0][0], rows[-1][0], self.mon.targets)
        self.assertEqual(sql["samples"], mem["samples"])
        self.assertAlmostEqual(sql["loss"], mem["loss"], places=1)
        self.assertAlmostEqual(sql["med"], mem["med"], delta=0.5)
        self.assertAlmostEqual(sql["jitter"], mem["jitter"], delta=0.1)
        self.assertAlmostEqual(sql["gw_med"], mem["gw_med"], delta=0.2)
        self.assertEqual(sql["down_s"], mem["down_s"])

    def test_window_counts_only_incidents_inside_it(self):
        self.feed(UP, 300)
        self.feed(WIFI_DOWN, 6)        # an outage about 2 h ago...
        self.feed(UP, 5400)
        self.feed(ISP_DOWN, 5)         # ...and one a few minutes ago
        self.feed(UP, 120)
        self.store.commit()
        live = self.mon.live(window=900)
        w = live["window"]
        self.assertEqual(w["counts"]["outage"], 1)
        self.assertEqual(w["counts"]["areas"]["provider"], 1)
        self.assertLess(w["uptime_pct"], 100)
        self.assertIn("1 outage", w["summary"])
        whole = self.mon.live(window=0)["window"]
        self.assertEqual(whole["counts"]["outage"], 2)
        self.assertEqual(whole["counts"]["areas"]["device"], 1)   # router lost over Wi-Fi
        self.assertGreater(len(whole["series"]), 10)

    def test_parse_window(self):
        self.assertEqual(windows.parse_window("900"), 900)
        self.assertEqual(windows.parse_window("session"), 0)
        self.assertEqual(windows.parse_window(None), 3600)
        self.assertEqual(windows.parse_window("junk"), 3600)

    def test_chart_step_grows_with_window(self):
        self.assertEqual(windows.chart_step(300), 1)
        self.assertEqual(windows.chart_step(3600), 10)
        self.assertEqual(windows.chart_step(86400), 300)


class Hotspot(Base):
    def test_kind(self):
        self.assertEqual(networks.kind("172.20.10.1", "Alex", "wifi"), "hotspot")
        self.assertEqual(networks.kind("192.168.0.1", "Aleksandar’s iPhone", "wifi"), "hotspot")
        self.assertEqual(networks.kind("192.168.0.1", "A1_A5B6_5G", "wifi"), "wifi")
        self.assertEqual(networks.kind("192.168.0.1", None, "ethernet"), "ethernet")

    def test_switch_to_hotspot_and_back(self):
        self.feed(UP, 200)
        self.mon.net["gateway"] = "172.20.10.1"
        self.mon.wifi_now = dict(self.mon.wifi_now, ssid="Aleksandar’s iPhone", bssid="bb")
        with mock.patch("threading.Thread"):        # no background route discovery in the test
            self.mon._on_network_switch(self.t)
        self.assertNotIn("isp", self.mon.targets)  # A1's router hop is not on the phone's path
        self.assertEqual(self.mon.baseline, {})
        self.feed(UP, 30)
        self.feed(ISP_DOWN, 6)                      # mobile data drops
        self.feed(UP, 10)
        out = [e for e in self.mon.events if e["kind"] == "outage"][-1]
        self.assertEqual(out["net_kind"], "hotspot")
        self.assertEqual(explain.title(out), "Your phone's mobile data connection dropped")
        self.assertEqual(explain.area(out), "hotspot")
        sw = [e for e in self.mon.events if e["kind"] == "network_change"]
        self.assertEqual(explain.title(sw[0]), "Switched to your phone's hotspot (Aleksandar’s iPhone)")
        self.assertEqual([s["kind"] for s in self.mon.segments], ["wifi", "hotspot"])
        self.assertEqual(self.mon.net["connection"], "Phone hotspot (Aleksandar’s iPhone)")

    def test_report_splits_networks_for_old_sessions(self):
        """Sessions saved before segments existed are split using their router changes and Wi-Fi names."""
        self.mon.segments = []
        self.feed(UP, 2000)
        self.store.add_wifi(self.mon.sid, self.t - 2000, {"connected": True, "ssid": "A1_A5B6_5G", "bssid": "aa"})
        self.mon._point_event("network_change", "warning", "local",
                              {"what": "gateway", "from": "192.168.0.1", "to": "172.20.10.1"}, self.t)
        self.store.add_wifi(self.mon.sid, self.t, {"connected": True, "ssid": "Aleksandar’s iPhone", "bssid": "bb"})
        self.mon._point_event("ip_change", "warning", "isp", {"from": "1.1.1.1", "to": "2.2.2.2"}, self.t + 60)
        self.feed(UP, 600)
        self.feed(ISP_DOWN, 8)
        self.feed(UP, 1200)
        self.store.update_session_meta(self.mon.sid, {"net": self.mon.net, "targets": self.mon.targets})
        self.store.end_session(self.mon.sid, self.t)
        rep = report.build(self.store, self.mon.sid)
        labels = [n["label"] for n in rep["networks"]]
        self.assertEqual(labels, ["Wi-Fi A1_A5B6_5G", "Phone hotspot (Aleksandar’s iPhone)"])
        self.assertEqual(rep["networks"][1]["outages"], 1)
        self.assertEqual(rep["totals"]["hotspot_outages"], 1)
        titles = [f["title"] for f in rep["findings"]]
        self.assertIn("This device used 2 networks", titles)
        self.assertFalse(any(t.startswith("Public IP address changed") for t in titles))  # caused by the switch


class Fixes(unittest.TestCase):
    def test_windows_real_rssi_preferred(self):
        out = ("    Name : Wi-Fi\n    State : connected\n    SSID : HomeNet\n    AP BSSID : 11:22:33:44:55:66\n"
               "    Signal : 100%\n    Rssi : -41\n")
        with mock.patch.object(netinfo, "run", return_value=out):
            w = netinfo._wifi_win()
        self.assertEqual(w["rssi"], -41)
        self.assertNotIn("rssi_estimated", w)

    def test_windows_percentage_is_marked_estimated(self):
        out = "    Name : Wi-Fi\n    State : connected\n    AP BSSID : 11:22:33:44:55:66\n    Signal : 100%\n"
        with mock.patch.object(netinfo, "run", return_value=out):
            w = netinfo._wifi_win()
        self.assertEqual(w["rssi"], -50)
        self.assertTrue(w["rssi_estimated"])

    def test_lost_pings_under_load_count_against_bufferbloat(self):
        class P:
            def __init__(self):
                self.i = 0

            def ping(self, host, timeout):
                self.i += 1
                return None if self.i % 2 else 40.0   # half the pings time out while the line is full
        st = probes.SpeedTest(P(), seconds=1.6, streams=1)
        r = st._phase("download", lambda stop, add: stop.wait(5))
        self.assertGreater(r["loaded_ms"], 40.0)

    def test_provider_private_hop_is_not_double_nat(self):
        class P:
            def ping(self, host, timeout):
                return {"192.168.0.1": 1.0, "10.20.0.1": 9.0, "85.1.1.1": 10.0}.get(host)
        r = probes.pick_path_targets("192.168.0.1", [(1, "192.168.0.1"), (2, "10.20.0.1"), (3, "85.1.1.1")], P())
        self.assertFalse(r["double_nat"])
        self.assertEqual(r["isp"], "85.1.1.1")

        class Home(P):
            def ping(self, host, timeout):
                return {"192.168.0.1": 1.0, "192.168.1.1": 1.6, "85.1.1.1": 10.0}.get(host)
        r = probes.pick_path_targets("192.168.0.1", [(1, "192.168.0.1"), (2, "192.168.1.1"), (3, "85.1.1.1")], Home())
        self.assertTrue(r["double_nat"])

    def test_speed_errors_in_plain_words(self):
        self.assertIn("did not answer in time", explain.speed_error("<urlopen error timed out>"))
        self.assertIn("look up", explain.speed_error("[Errno 11001] getaddrinfo failed"))

    def test_interval_test(self):
        inside = report._interval_test([(10, 20), (15, 30), (50, 60)])
        self.assertTrue(inside(25))
        self.assertFalse(inside(40))
        self.assertTrue(inside(50))
        self.assertFalse(inside(5))


if __name__ == "__main__":
    unittest.main()


class Uses(unittest.TestCase):
    def test_reason_names_what_decided_the_rating(self):
        from netmon import uses
        st = {"med": 4, "jitter": 6, "loss": 0.3}
        cards = {c["use"]: c for c in uses.rate(st, outages=1, blips=10, hours=1.0, call_mos=4.38)}
        game = cards["Online gaming"]
        self.assertEqual(game["rating"], "poor")
        self.assertIn("hiccups", game["why"])          # the real reason, not just the good ping figures
        browse = cards["Browsing and apps"]
        self.assertEqual(browse["rating"], "fair")      # one outage doesn't make browsing poor
        self.assertIn("1 outage", browse["why"])

    def test_clean_hour_is_good(self):
        from netmon import uses
        cards = uses.rate({"med": 15, "jitter": 2, "loss": 0}, 0, 0, 2.0, {"down_mbps": 300}, 4.4)
        self.assertEqual({c["rating"] for c in cards}, {"good"})
