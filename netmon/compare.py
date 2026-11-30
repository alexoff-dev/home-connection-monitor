"""Compare two sessions recorded at the same time on different devices / connections.

The idea: a Raspberry Pi on a cable and a PC on Wi-Fi watch the same internet line. Every second we know
whether each one could reach the internet. A drop seen only on the Wi-Fi device is a Wi-Fi problem; a drop
seen on both at once is the router or the provider; the wired device's diagnosis tells which.
"""
import time

from . import explain, report
from .explain import fmt_dur, fmt_time

DOWN = lambda status: status not in ("up", "waking")  # noqa: E731
PROVIDER = ("modem", "isp_edge", "isp_core", "isp", "internet")


def _label(rep):
    n = rep["network"] or {}
    conn = n.get("connection") or explain.connection_label(n)
    return f"{rep['session']['device']} ({conn})"


def _kind(rep):
    return (rep["network"] or {}).get("iface_type") or "unknown"


def _by_second(ticks):
    return {int(t[0]): t for t in ticks}


def build(store, sid_a, sid_b):
    ra, rb = report.build(store, sid_a), report.build(store, sid_b)
    if not ra or not rb:
        return None
    da, db = report._load(store, sid_a), report._load(store, sid_b)
    # Put the wired device second so "A" is the one we judge (usually Wi-Fi).
    if _kind(ra) == "ethernet" and _kind(rb) != "ethernet":
        ra, rb, da, db = rb, ra, db, da
    A, B = _label(ra), _label(rb)
    wifi_a, eth_b = _kind(ra) == "wifi", _kind(rb) == "ethernet"

    ta, tb = da["ticks"], db["ticks"]
    out = {"a": _side(ra, A), "b": _side(rb, B), "generated": time.time(),
           "generated_text": fmt_time(time.time(), True), "warnings": []}
    if not ta or not tb:
        out["warnings"].append("One of the sessions has no measurements.")
        return _finish(out, [], {}, A, B, wifi_a, eth_b, ra, rb)
    o0, o1 = max(ta[0][0], tb[0][0]), min(ta[-1][0], tb[-1][0])
    if o1 - o0 < 60:
        out["warnings"].append(
            "These two sessions did not run at the same time, so drops cannot be matched second by second. "
            "Start both sessions together for a real comparison. Only the overall numbers are compared below.")
        out["overlap"] = None
        return _finish(out, [], {}, A, B, wifi_a, eth_b, ra, rb)
    out["overlap"] = {"start": o0, "end": o1, "duration": o1 - o0}

    na, nb = ra["network"] or {}, rb["network"] or {}
    if na.get("public_ip") and nb.get("public_ip") and na["public_ip"] != nb["public_ip"]:
        out["warnings"].append(f"The two devices used different internet connections (public IP {na['public_ip']} "
                               f"vs {nb['public_ip']}). The comparison assumes they share one line.")
    elif na.get("gateway") and nb.get("gateway") and na["gateway"] != nb["gateway"]:
        out["warnings"].append(f"The two devices used different routers ({na['gateway']} vs {nb['gateway']}).")

    # ---------------- second by second
    sa, sb = _by_second(ta), _by_second(tb)
    counts = {"both_up": 0, "a_only": 0, "b_only": 0, "both_down": 0, "seconds": 0}
    for sec in range(int(o0), int(o1) + 1):
        x, y = sa.get(sec) or sa.get(sec - 1), sb.get(sec) or sb.get(sec - 1)
        if not x or not y or x[1] == "waking" or y[1] == "waking":
            continue
        counts["seconds"] += 1
        dx, dy = DOWN(x[1]), DOWN(y[1])
        counts["both_down" if dx and dy else "a_only" if dx else "b_only" if dy else "both_up"] += 1

    # ---------------- match incidents
    def other_down(sec_map, start, end):
        """Share of this incident's length during which the other device was also down.

        The two devices tick at different fractions of a second, so we allow 2 s of slack either side.
        """
        rows = [sec_map.get(s) for s in range(int(start) - 2, int(end) + 3)]
        rows = [r for r in rows if r]
        if not rows:
            return None
        length = max(1, int(round(end - start)))
        return min(1.0, sum(1 for r in rows if DOWN(r[1])) / length)

    incidents = []
    for side, d, other_map, other_events, me, other in (("a", da, sb, db["events"], A, B),
                                                        ("b", db, sa, da["events"], B, A)):
        for e in d["events"]:
            if e["kind"] not in ("outage", "blip") or not (o0 - 2 <= e["start"] <= o1 + 2):
                continue
            frac = other_down(other_map, e["start"], e["end"] or e["start"])
            shared = frac is not None and frac >= 0.3
            if shared and side == "b":
                continue  # already listed from A's side
            twin = None
            if shared:
                twin = next((x for x in other_events if x["kind"] in ("outage", "blip")
                             and x["start"] <= (e["end"] or e["start"]) + 2 and (x["end"] or x["start"]) >= e["start"] - 2),
                            None)
            incidents.append(_incident(e, side, shared, twin, me, other, wifi_a, eth_b, frac))
    incidents.sort(key=lambda x: x["start"])
    return _finish(out, incidents, counts, A, B, wifi_a, eth_b, ra, rb, da, db, o0, o1)


def _side(rep, label):
    st = rep["stats"] or {}
    sp = next((x for x in reversed(rep["speedtests"] or []) if x.get("down_mbps")), {})
    w = rep["wifi"] or {}
    return {"label": label, "session_id": rep["session"]["id"], "name": rep["session"]["name"],
            "device": rep["session"]["device"], "kind": _kind(rep), "grade": rep["grade"],
            "headline": rep["headline"], "started": rep["session"]["started"], "ended": rep["session"]["ended"],
            "metrics": {
                "uptime": rep["totals"]["uptime"], "outages": rep["totals"]["outages"],
                "blips": rep["totals"]["blips"], "downtime": rep["totals"]["downtime"],
                "ping": st.get("med"), "p95": st.get("p95"), "jitter": st.get("jitter"), "loss": st.get("loss"),
                "gw_ping": st.get("gw_med"), "gw_loss": st.get("gw_loss"), "gw_jitter": st.get("gw_jitter"),
                "dns": (rep["dns"] or {}).get("system_med"), "down": sp.get("down_mbps"), "up": sp.get("up_mbps"),
                "bloat": sp.get("grade"), "rssi": w.get("rssi_med"), "wifi_rate": w.get("rate_med"),
                "band": ", ".join(w.get("bands") or []) or None,
            }}


def _incident(e, side, shared, twin, me, other, wifi_a, eth_b, frac):
    ev = dict(e)
    what, todo = explain.explanation(ev)
    dur = (e["end"] or e["start"]) - e["start"]
    if shared:
        # The wired device's view of a shared drop is the most reliable diagnosis.
        judge = twin if (twin and eth_b) else e
        cause = judge["cause"]
        if cause in PROVIDER:
            verdict = "Provider"
            why = (f"Both devices lost the internet at the same time, and the router kept answering. "
                   f"The problem was at your internet provider, not in your home.")
        elif cause in ("router", "local") and twin and twin.get("cause") in ("router", "local"):
            verdict = "Router"
            why = ("Both devices lost contact with the router at the same moment, even the one on "
                   + ("a cable" if eth_b else "the other connection") + ". The router itself froze or rebooted.")
        else:
            verdict = "Router or provider"
            why = "Both devices dropped together, so it was not this device's own connection."
        seen = "Both devices"
    else:
        on_wifi = wifi_a and side == "a"
        verdict = "Wi-Fi" if on_wifi else "This device"
        why = (f"Only {me} dropped. {other} stayed online the whole time, so the internet line and the router "
               "were fine. " + ("The problem was the Wi-Fi link." if on_wifi else
                                "The problem was this device or its own connection."))
        seen = f"Only {me}"
    return {"start": e["start"], "end": e["end"], "duration": round(dur, 1), "kind": e["kind"], "seen": seen,
            "shared": shared, "side": side, "verdict": verdict, "why": why, "title": explain.title(ev),
            "what": what, "todo": todo}


def _finish(out, incidents, counts, A, B, wifi_a, eth_b, ra, rb, da=None, db=None, o0=None, o1=None):
    out["counts"] = counts
    out["incidents"] = incidents
    ma, mb = out["a"]["metrics"], out["b"]["metrics"]
    only_a = [i for i in incidents if not i["shared"] and i["side"] == "a"]
    only_b = [i for i in incidents if not i["shared"] and i["side"] == "b"]
    shared = [i for i in incidents if i["shared"]]
    prov = [i for i in shared if i["verdict"] == "Provider"]
    router = [i for i in shared if i["verdict"] == "Router"]
    f = []

    def add(level, title, text, todo=""):
        f.append({"level": level, "title": title, "text": text, "todo": todo})

    a_word = "Wi-Fi" if wifi_a else A
    total = len(incidents)
    if out.get("overlap"):
        if only_a:
            secs = sum(i["duration"] for i in only_a)
            add("bad", f"{len(only_a)} drop{'s' if len(only_a) > 1 else ''} happened only on {A}",
                f"{fmt_dur(secs)} offline in total while {B} stayed connected. "
                + ("This points clearly at your Wi-Fi: the line and router were working." if wifi_a else
                   "The shared line was fine; the problem is on this device's side."),
                "Improve the Wi-Fi where this device is: move closer to the router, switch to 5 GHz, change the "
                "channel, update the Wi-Fi driver, or add a mesh point." if wifi_a else
                "Check this device's cable, adapter and drivers.")
        if prov:
            secs = sum(i["duration"] for i in prov)
            add("bad", f"{len(prov)} drop{'s' if len(prov) > 1 else ''} hit both devices: provider problem",
                f"Both connections lost the internet together ({fmt_dur(secs)} in total) while the router answered. "
                "Nothing in your home caused these.",
                "Send this comparison to your provider: it proves the outages happened on a wired connection too.")
        if router:
            add("bad", f"{len(router)} drop{'s' if len(router) > 1 else ''} hit both devices at the router",
                "Both devices lost the router at the same moment, including over the cable. The router froze or "
                "restarted.", "Restart the router, update its firmware, check its power supply; replace it if it continues.")
        other_shared = len(shared) - len(prov) - len(router)
        if other_shared:
            add("warn", f"{other_shared} drop(s) hit both devices", "The common router or the provider caused these.")
        if only_b:
            add("warn", f"{len(only_b)} drop{'s' if len(only_b) > 1 else ''} happened only on {B}",
                f"{A} stayed online during these.", "Check that device's cable and network adapter.")
        if not total:
            add("good", "Neither device dropped", f"{fmt_dur(out['overlap']['duration'])} watched side by side "
                "without a single drop on either connection.")
    # Quality differences (even without drops)
    if ma.get("gw_ping") is not None and mb.get("gw_ping") is not None:
        extra = ma["gw_ping"] - mb["gw_ping"]
        if extra > 8:
            add("warn", f"{a_word} adds {extra:.0f} ms of delay before the router",
                f"Reaching the router takes {ma['gw_ping']:.0f} ms on {A} and {mb['gw_ping']:.0f} ms on {B}.",
                "Healthy Wi-Fi adds only 1–5 ms. A crowded channel or weak signal is slowing it down.")
    if ma.get("loss") is not None and mb.get("loss") is not None:
        if ma["loss"] - mb["loss"] >= 1:
            add("warn", f"More packet loss on {A}: {ma['loss']:.1f}% vs {mb['loss']:.1f}%",
                "The extra loss comes from this device's connection, not from the internet line.",
                "Usually weak Wi-Fi signal or interference." if wifi_a else "")
        elif ma["loss"] >= 1 and mb["loss"] >= 1:
            add("warn", f"Both devices lose packets ({ma['loss']:.1f}% / {mb['loss']:.1f}%)",
                "Loss on both connections means the line or the provider is losing data.",
                "Report it to your provider with this comparison.")
    if ma.get("jitter") is not None and mb.get("jitter") is not None and ma["jitter"] - mb["jitter"] > 10:
        add("warn", f"Ping is less stable on {A}",
            f"Jitter {ma['jitter']:.0f} ms vs {mb['jitter']:.0f} ms. Video calls on {A} will be choppier.")
    if ma.get("down") and mb.get("down") and mb["down"] > ma["down"] * 1.6:
        add("info", f"{B} is {mb['down'] / ma['down']:.1f}× faster",
            f"Speed test: {ma['down']:.0f} Mbps on {A} vs {mb['down']:.0f} Mbps on {B}. "
            + ("Your line delivers the speed; Wi-Fi is the bottleneck." if wifi_a and eth_b else ""),
            "For full speed on this device use 5/6 GHz Wi-Fi near the router or a cable." if wifi_a else "")
    if not f:
        add("good", "Both connections behaved the same", "No meaningful difference between the two devices.")

    # Headline
    if not out.get("overlap"):
        head = "These sessions were not recorded at the same time."
        main = "unknown"
    elif not total:
        head = "No drops on either connection during the comparison."
        main = "none"
    elif len(only_a) >= max(len(shared), 1) and len(only_a) >= len(only_b):
        head = (f"Your Wi-Fi is the main problem: {len(only_a)} of {total} drops happened only on Wi-Fi while the "
                f"cable stayed online." if wifi_a and eth_b else
                f"Most drops ({len(only_a)} of {total}) happened only on {A}.")
        main = "wifi" if wifi_a else "device_a"
    elif len(prov) >= max(len(router), 1):
        head = (f"Your internet provider is the main problem: {len(prov)} of {total} drops hit both devices at once "
                "while the router kept answering.")
        main = "provider"
    elif router:
        head = f"Your router is the main problem: {len(router)} of {total} drops hit both devices at the router."
        main = "router"
    else:
        head = f"{len(shared)} of {total} drops hit both devices: the shared router or provider is at fault."
        main = "shared"
    out["headline"], out["main_cause"], out["findings"] = head, main, f
    order = {"bad": 0, "warn": 1, "info": 2, "good": 3}
    f.sort(key=lambda x: order[x["level"]])

    # Chart data over the overlap (or each full session if they don't overlap)
    if da is not None and o0 is not None:
        def clip(t):
            return [x for x in t if o0 <= x[0] <= o1]
        out["series_a"] = report._series(clip(da["ticks"]), [], 500)
        out["series_b"] = report._series(clip(db["ticks"]), [], 500)
    else:
        out["series_a"] = ra["series"]
        out["series_b"] = rb["series"]
    return out
