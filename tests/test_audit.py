"""Regression tests for the measurement audit (Dec 2026)."""
import os
import random
import tempfile
import unittest
from unittest import mock

from netmon import explain, probes, report
from netmon.monitor import Monitor
from netmon.simulate import SimBackend
from netmon.store import Store

UP = {"gw": 0.5, "i1": 2.0, "i2": 2.5, "i3": 3.0}


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
        m = self.mon = Monitor(self.store, SimBackend())
        m._reset_live()
        m.running = True
        m.sid = self.store.new_session("test", "dev", {})
        m.started = 1000.0
        m.targets = {"gw": {"host": "192.168.1.1", "method": "ping"},
                     "i1": {"host": "1.1.1.1"}, "i2": {"host": "8.8.8.8"}, "i3": {"host": "9.9.9.9"}}
        m.net = {"iface_type": "ethernet", "gateway": "192.168.1.1"}
        self.t = 1000.0

    def tearDown(self):
        self.mon.pool.shutdown(wait=False)
        self.store.db.close()

    def feed(self, n, loss=0.0, rng=None):
        rng = rng or random.Random(1)
        for _ in range(n):
            v = dict(UP)
            for k in ("i1", "i2", "i3"):
                if rng.random() < loss:
                    v[k] = None
            self.mon._on_tick(self.t, True, v)
            self.t += 1


class SlowdownFlapping(Base):
    def test_steady_loss_is_one_incident_not_hundreds(self):
        # Real loss of ~4% on every server hovers around the 5% alarm level. This used to open a new
        # "slowdown" every minute or two (about 400 in 12 hours).
        self.feed(2 * 3600, loss=0.042)
        slow = [e for e in self.mon.events if e["kind"] == "packet_loss"]
        self.assertLessEqual(len(slow), 3)
        self.assertGreaterEqual(len(slow), 1)

    def test_separate_problems_stay_separate(self):
        rng = random.Random(2)
        self.feed(300, rng=rng)
        self.feed(120, loss=0.3, rng=rng)
        self.feed(900, rng=rng)          # 15 quiet minutes
        self.feed(120, loss=0.3, rng=rng)
        self.feed(120, rng=rng)
        slow = [e for e in self.mon.events if e["kind"] == "packet_loss"]
        self.assertEqual(len(slow), 2)
        self.assertIsNotNone(slow[0]["end"])


class BannerMatchesStatusTile(Base):
    def test_lossy_connection_is_not_called_everything_working(self):
        self.feed(400, loss=0.042)
        self.mon.degr.clear()   # even in the moments between incidents
        cur = explain.current_state(self.mon, list(self.mon.ticks))
        h = explain.health(self.mon.window_stats(10 ** 9), cur["level"])
        self.assertEqual(cur["level"], "warn")
        self.assertNotIn("Everything is working", cur["detail"])
        self.assertNotEqual(h["label"], "Healthy")

    def test_clean_connection_says_connected(self):
        self.feed(400)
        cur = explain.current_state(self.mon, list(self.mon.ticks))
        self.assertEqual((cur["level"], cur["headline"]), ("ok", "Connected"))


class RootCause(unittest.TestCase):
    def test_one_stray_router_second_does_not_blame_home(self):
        self.assertEqual(explain.root_cause(["router", "isp_edge", "isp_edge", "isp_edge"]), "isp_edge")

    def test_router_down_still_found(self):
        self.assertEqual(explain.root_cause(["router"] * 4), "router")
        self.assertEqual(explain.root_cause(["router", "isp_edge"]), "router")   # 2-second blip


class SpeedTestExcluded(Base):
    def test_speed_test_seconds_not_counted_as_loss(self):
        self.feed(300)
        start = self.t
        for _ in range(20):   # line saturated by the speed test: pings slow and half of them lost
            self.mon._on_tick(self.t, True, {"gw": 0.5, "i1": 300.0, "i2": None, "i3": None})
            self.t += 1
        self.store.add_speedtest(self.mon.sid, self.t, {"down_mbps": 500, "up_mbps": 50, "started": start})
        self.feed(300)
        self.store.end_session(self.mon.sid, self.t)
        r = report.build(self.store, self.mon.sid)
        self.assertEqual(r["stats"]["loss"], 0)
        self.assertLess(r["stats"]["p95"], 10)


class LocalizedWindowsPing(unittest.TestCase):
    def _ping(self, out):
        p = probes.Pinger.__new__(probes.Pinger)
        with mock.patch.object(probes, "run_rc", return_value=(0, out)), \
                mock.patch.object(probes, "IS_WIN", True), mock.patch.object(probes, "IS_MAC", False):
            return p._ping_cmd("1.1.1.1", 1.0)

    def test_russian(self):
        self.assertEqual(self._ping("Ответ от 1.1.1.1: число байт=32 время=12мс TTL=57"), 12)
        self.assertEqual(self._ping("Ответ от 192.168.1.1: число байт=32 время<1мс TTL=64"), 0.5)

    def test_english_unchanged(self):
        self.assertEqual(self._ping("Reply from 1.1.1.1: bytes=32 time=15ms TTL=57"), 15)


if __name__ == "__main__":
    unittest.main()


class SlowdownFiguresMatchTiles(Base):
    def test_event_reports_average_loss_not_worst_half_minute(self):
        # A steady ~3% loss on every server: the incident text once said "about 10%" (its worst 30 s)
        # while the packet loss tile said 3%.
        self.feed(300)
        self.feed(900, loss=0.03, rng=random.Random(5))
        ev = next(e for e in self.mon.events if e["kind"] == "packet_loss")
        avg5 = explain.window_stats(list(self.mon.ticks)[-300:], self.mon.targets)["loss"]
        self.assertLess(abs(ev["values"]["loss"] - 3), 1.5)
        self.assertGreater(ev["values"]["peak"]["loss"], ev["values"]["loss"])
        what = explain.explanation(ev)[0]
        self.assertIn("worst half-minute", what)
        self.assertNotIn("perfectly", what)
        self.assertLess(abs(ev["values"]["loss"] - avg5), 2)

    def test_two_slowdowns_do_not_share_figures(self):
        self.feed(300)
        rng = random.Random(3)
        for _ in range(120):   # loss and jitter at the same time
            v = dict(UP)
            for k in ("i1", "i2", "i3"):
                v[k] = None if rng.random() < 0.2 else rng.choice([2.0, 90.0])
            v["i1"] = v["i1"] or 2.0   # one server always answers, so the second counts as "up"
            self.mon._on_tick(self.t, True, v)
            self.t += 1
        evs = {e["kind"]: e for e in self.mon.events if e["kind"] in ("packet_loss", "jitter")}
        self.assertEqual(set(evs), {"packet_loss", "jitter"})
        self.assertIsNot(evs["packet_loss"]["values"], evs["jitter"]["values"])
