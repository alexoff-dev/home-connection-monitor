"""Builds the per-session report: grade, plain-language findings, KPIs, incidents and chart data."""
import bisect
import json
import time
from collections import Counter, defaultdict

from . import explain, networks
from .explain import fmt_dur, fmt_time, signal_words
from .util import median, percentile

HOME_CAUSES = ("local", "router")
PROVIDER_CAUSES = ("modem", "isp_edge", "isp_core", "isp")


def rate(value, good, fair, higher_is_better=False):
    if value is None:
        return None
    if higher_is_better:
        return "good" if value >= good else "fair" if value >= fair else "poor"
    return "good" if value <= good else "fair" if value <= fair else "poor"


def mos(latency, jit, loss):
    """Estimated call quality (1-5) from the simplified ITU-T E-model."""
    if latency is None:
        return None
    eff = latency + 2 * (jit or 0) + 10
    r = 93.2 - (eff / 40 if eff < 160 else (eff - 120) / 10) - 2.5 * (loss or 0)
    r = max(0, min(100, r))
    return round(1 + 0.035 * r + 0.000007 * r * (r - 60) * (100 - r), 2)


def _load(store, sid):
    s = store.session(sid)
    if not s:
        return None
    raw = store.query("SELECT ts, status, has_ip, gw, modem, isp, i1, i2, i3 FROM ticks WHERE session_id=? "
                      "ORDER BY ts", (sid,))
    ticks = []
    for r in raw:
        vals = {k: r[k] for k in ("gw", "modem", "isp", "i1", "i2", "i3")}
        ticks.append((r["ts"], r["status"], r["has_ip"], vals))
    events = store.query("SELECT * FROM events WHERE session_id=? ORDER BY start", (sid,))
    for e in events:
        d = json.loads(e.pop("detail") or "{}")
        e.update({k: v for k, v in d.items() if k not in e or e[k] is None})
        e.setdefault("iface_type", (s["meta"].get("net") or {}).get("iface_type"))
    return {
        "session": s, "ticks": ticks, "events": events,
        "dns": store.query("SELECT * FROM dns WHERE session_id=? ORDER BY ts", (sid,)),
        "http": store.query("SELECT * FROM http WHERE session_id=? ORDER BY ts", (sid,)),
        "wifi": store.query("SELECT * FROM wifi WHERE session_id=? ORDER BY ts", (sid,)),
        "speed": store.query("SELECT * FROM speedtests WHERE session_id=? ORDER BY ts", (sid,)),
    }


def _series(ticks, events, points=600):
    if not ticks:
        return []
    t0, t1 = ticks[0][0], ticks[-1][0]
    step = max(1.0, (t1 - t0) / points)
    buckets = defaultdict(list)
    for t in ticks:
        buckets[int((t[0] - t0) // step)].append(t)
    out = []
    for b in sorted(buckets):
        rows = buckets[b]
        inet = [explain.best_internet(t[3]) for t in rows]
        ok = [x for x in inet if x is not None]
        gw = [t[3].get("gw") for t in rows if t[3].get("gw") is not None]
        loss, _ = explain.robust_loss(rows)
        out.append([
            round(t0 + b * step, 1),
            round(median(ok), 1) if ok else None,
            round(percentile(ok, 95), 1) if ok else None,
            round(median(gw), 1) if gw else None,
            round(loss, 1) if loss is not None else None,
            round(sum(1 for t in rows if t[1] not in ("up", "waking")) / len(rows), 2),
        ])
    return out


def build(store, sid):
    d = _load(store, sid)
    if d is None:
        return None
    s, ticks, events = d["session"], d["ticks"], d["events"]
    meta = s["meta"] or {}
    net = meta.get("net") or {}
    targets = meta.get("targets") or {}
    iface = net.get("iface_type")
    wifi = iface == "wifi"
    start = s["started"]
    end = s["ended"] or (ticks[-1][0] if ticks else time.time())
    span = max(0.0, end - start)

    # Which network each moment was on (home Wi-Fi, phone hotspot...). Sessions recorded before this existed
    # are rebuilt from their saved router changes and Wi-Fi names.
    segs = [dict(x) for x in (meta.get("segments") or [])]
    if segs:
        for x in segs:
            x["end"] = x.get("end") or end
    else:
        segs = networks.reconstruct(start, end, events, d["wifi"], net)
    networks.tag_events(events, segs)
    hotspot_used = any(x["kind"] == "hotspot" for x in segs)

    sleeps = [e for e in events if e["kind"] == "sleep"]
    asleep = sum((e["end"] or end) - e["start"] for e in sleeps)
    monitored = max(1.0, span - asleep)
    outages = [e for e in events if e["kind"] == "outage"]
    blips = [e for e in events if e["kind"] == "blip"]
    downtime = sum((e["end"] or end) - e["start"] for e in outages)
    uptime = max(0.0, 100 * (1 - downtime / monitored)) if ticks else None

    # While a speed test fills the line, ping rises and some pings are lost on purpose. Those seconds say
    # nothing about the connection's normal quality, so they are left out of ping, jitter and loss figures.
    busy = []
    for r in d["speed"]:
        extra = json.loads(r.get("detail") or "{}")
        busy.append((extra.get("started") or r["ts"] - 30, r["ts"] + 2))
    in_busy = _interval_test(busy)
    up_ticks = [t for t in ticks if t[1] == "up" and not in_busy(t[0])]
    st = explain.window_stats(up_ticks, targets) if up_ticks else {}
    best = [explain.best_internet(t[3]) for t in up_ticks]
    best = [b for b in best if b is not None]
    st["p95"] = round(percentile(best, 95), 1) if best else None
    st["min"] = round(min(best), 1) if best else None

    # ---------------- DNS / HTTP
    # DNS failures while the whole internet was down belong to the outage, not to DNS.
    down_iv = [(e["start"] - 6, (e["end"] or end) + 6) for e in outages + blips + sleeps]
    inside_down = _interval_test(down_iv)
    dns_rows = [r for r in d["dns"] if not inside_down(r["ts"])]
    dsys = [r for r in dns_rows if r["role"] == "system"]
    dpub = [r for r in dns_rows if r["role"] == "public"]
    dsys_ok = [r["ms"] for r in dsys if r["ms"] is not None]
    dpub_ok = [r["ms"] for r in dpub if r["ms"] is not None]
    dns = {
        "servers": net.get("dns_servers") or [],
        "system_med": round(median(dsys_ok), 1) if dsys_ok else None,
        "system_p95": round(percentile(dsys_ok, 95), 1) if dsys_ok else None,
        "system_fail_pct": round(100 * (len(dsys) - len(dsys_ok)) / len(dsys), 2) if dsys else None,
        "public_med": round(median(dpub_ok), 1) if dpub_ok else None,
        "public_fail_pct": round(100 * (len(dpub) - len(dpub_ok)) / len(dpub), 2) if dpub else None,
    }
    hok = [r for r in d["http"] if r["ok"]]
    http = {
        "tests": len(d["http"]), "failed": len(d["http"]) - len(hok),
        "total_med": round(median([r["total_ms"] for r in hok]), 0) if hok else None,
        "ttfb_med": round(median([r["ttfb_ms"] for r in hok]), 0) if hok else None,
        "connect_med": round(median([r["connect_ms"] for r in hok]), 0) if hok else None,
    }

    # ---------------- Wi-Fi
    wrows = [w for w in d["wifi"] if w["connected"]]
    rssi = [w["rssi"] for w in wrows if w["rssi"] is not None]
    rates = [w["tx_rate"] for w in wrows if w["tx_rate"]]
    wifi_sum = None
    if wifi or wrows:
        wifi_sum = {
            # The network used most, not the last one seen (a session can end on the phone's hotspot).
            "ssid": (Counter(w["ssid"] for w in wrows if w["ssid"]).most_common(1) or [[None]])[0][0],
            "rssi_med": round(median(rssi), 0) if rssi else None,
            "rssi_min": round(min(rssi), 0) if rssi else None,
            "rssi_max": round(max(rssi), 0) if rssi else None,
            "weak_pct": round(100 * sum(1 for x in rssi if x < -70) / len(rssi), 1) if rssi else None,
            "rate_med": round(median(rates), 0) if rates else None,
            "rate_min": round(min(rates), 0) if rates else None,
            "bands": sorted({w["band"] for w in wrows if w["band"]}),
            "channels": sorted({w["channel"] for w in wrows if w["channel"]}),
            "access_points": len({w["bssid"] for w in wrows if w["bssid"]}),
            "phy": next((w["phy"] for w in reversed(wrows) if w["phy"]), None),
            "roams": sum(1 for e in events if e["kind"] == "roam"),
            "channel_changes": sum(1 for e in events if e["kind"] == "channel_change"),
            "disconnects": sum(1 for e in outages + blips if e["cause"] == "local"),
            "series": [[round(w["ts"], 1), w["rssi"], w["tx_rate"]] for w in wrows[:: max(1, len(wrows) // 400)]],
        }
        wifi_sum["signal_words"] = signal_words(wifi_sum["rssi_med"])

    speed = [dict(r, **{k: v for k, v in json.loads(r.get("detail") or "{}").items() if k not in r})
             for r in d["speed"]]
    for sp in speed:
        sp.pop("detail", None)

    # ---------------- hour-of-day profile (long sessions)
    hourly = []
    if span > 3 * 3600:
        by_h = defaultdict(list)
        for t in ticks:
            by_h[time.localtime(t[0]).tm_hour].append(t)
        for h in sorted(by_h):
            rows = by_h[h]
            ws = explain.window_stats([t for t in rows if t[1] == "up"], targets)
            hourly.append({"hour": h, "med": ws.get("med"), "loss": ws.get("loss"),
                           "down_s": sum(1 for t in rows if t[1] not in ("up", "waking"))})

    call_mos = mos(st.get("med"), st.get("jitter"), st.get("loss"))
    last_speed = next((x for x in reversed(speed) if x.get("down_mbps")), None)

    kpis = [
        _kpi("Uptime", uptime, "%", rate(uptime, 99.9, 99, True),
             "Share of monitored time the internet worked.", 2),
        _kpi("Internet ping (median)", st.get("med"), "ms", rate(st.get("med"), 40, 100),
             "Round trip to big internet servers. Lower is snappier."),
        _kpi("Ping spikes (95th percentile)", st.get("p95"), "ms", rate(st.get("p95"), 80, 200),
             "How slow the slowest 5% of moments were."),
        _kpi("Jitter", st.get("jitter"), "ms", rate(st.get("jitter"), 10, 30),
             "How much the ping jumps around. High jitter = choppy calls."),
        _kpi("Packet loss", st.get("loss"), "%", rate(st.get("loss"), 0.5, 2),
             "Messages that never arrived (outside of outages)."),
    ]
    if "gw" in targets:
        kpis.append(_kpi("Router ping", st.get("gw_med"), "ms", rate(st.get("gw_med"), 5 if not wifi else 10, 25),
                         "Delay inside your home only (device → router)."))
        kpis.append(_kpi("Router packet loss", st.get("gw_loss"), "%", rate(st.get("gw_loss"), 0.5, 2),
                         "Loss between this device and your router."))
    kpis.append(_kpi("DNS lookup time", dns["system_med"], "ms", rate(dns["system_med"], 50, 150),
                     "Time to turn a website name into an address."))
    if wifi_sum:
        kpis.append(_kpi("Wi-Fi signal (median)", wifi_sum["rssi_med"], "dBm",
                         rate(wifi_sum["rssi_med"], -60, -70, True), "Closer to 0 is stronger. Below -70 is weak.", 0))
    kpis.append(_kpi("Call quality (MOS)", call_mos, "/ 5", rate(call_mos, 4.0, 3.6, True),
                     "Estimated voice/video call quality. 4+ is good.", 1))
    if last_speed:
        kpis.append(_kpi("Download speed", last_speed["down_mbps"], "Mbps",
                         rate(last_speed["down_mbps"], 50, 15, True), "From the latest speed test.", 1))
        kpis.append(_kpi("Upload speed", last_speed.get("up_mbps"), "Mbps",
                         rate(last_speed.get("up_mbps"), 20, 5, True), "From the latest speed test.", 1))
        kpis.append(_kpi("Bufferbloat", last_speed.get("bloat_ms"), "ms",
                         {"A+": "good", "A": "good", "B": "fair"}.get(last_speed.get("grade"), "poor"),
                         f"Extra ping when the line is busy. Grade {last_speed.get('grade')}.", 0))

    net_rows = _per_network(segs, ticks, events, targets, busy)
    ap_rows = _per_access_point(d["wifi"], ticks, events, segs)
    uses = _uses(st, outages, blips, monitored, last_speed, call_mos)
    plan = store.get_setting("settings", {}) or {}
    findings = _findings(st, outages, blips, events, dns, wifi_sum, speed, hourly, net, targets, monitored,
                         asleep, span, wifi, http, plan, net_rows, ap_rows)
    score = _score(uptime, outages, blips, st, dns, wifi_sum, monitored)
    grade = "A" if score >= 90 else "B" if score >= 80 else "C" if score >= 65 else "D" if score >= 50 else "F"
    headline, summary = _headline(grade, outages, blips, st, findings, monitored, downtime, hotspot_used)

    incidents = [explain.event_view(e) for e in events if e["kind"] not in ("speedtest",)]
    return {
        "session": {"id": s["id"], "name": s["name"], "device": s["device"], "started": start, "ended": s["ended"],
                    "duration": span, "monitored": monitored, "asleep": asleep,
                    "started_text": fmt_time(start, True), "ended_text": fmt_time(s["ended"], True) if s["ended"] else "running"},
        "network": dict({k: net.get(k) for k in ("gateway", "iface_type", "iface_desc", "local_ip", "public_ip",
                                                 "isp", "city", "country", "dns_servers", "double_nat",
                                                 "gateway_silent")},
                        ssid=net.get("ssid") or (wifi_sum or {}).get("ssid"),
                        connection=net.get("connection") or explain.connection_label(
                            dict(net, ssid=net.get("ssid") or (wifi_sum or {}).get("ssid")))),
        "imported": bool(meta.get("imported")),
        "targets": targets, "ping_method": meta.get("ping_method"),
        "grade": grade, "score": score, "headline": headline, "summary": summary,
        "uses": uses, "findings": findings, "kpis": kpis,
        "totals": {"uptime": round(uptime, 3) if uptime is not None else None, "downtime": round(downtime, 1),
                   "outages": len(outages), "blips": len(blips),
                   "home_outages": sum(1 for e in outages if e["cause"] in HOME_CAUSES
                                       and e.get("net_kind") != "hotspot"),
                   "provider_outages": sum(1 for e in outages if e["cause"] in PROVIDER_CAUSES
                                           and e.get("net_kind") != "hotspot"),
                   "hotspot_outages": sum(1 for e in outages if e.get("net_kind") == "hotspot"),
                   "dns_failures": sum(1 for e in events if e["kind"] == "dns")},
        "stats": st, "dns": dns, "http": http, "wifi": wifi_sum, "speedtests": speed, "hourly": hourly,
        "networks": net_rows, "access_points": ap_rows,
        "segments": [{k: x.get(k) for k in ("start", "end", "kind", "label")} for x in segs],
        "incidents": incidents, "series": _series(ticks, events),
        "generated": time.time(), "generated_text": fmt_time(time.time(), True),
    }


def _interval_test(intervals):
    """A fast "is this moment inside any of these intervals?" test (merged, sorted, binary search).
    Checking every DNS row against every outage made long reports take half a minute to open."""
    merged = []
    for a, b in sorted(intervals):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    starts = [m[0] for m in merged]

    def inside(ts):
        i = bisect.bisect_right(starts, ts) - 1
        return i >= 0 and ts <= merged[i][1]
    return inside


LINK_DOWN = ("local", "router")   # seconds when this device couldn't even reach its router (or phone)


def _ranges(intervals, ts_list):
    """Index ranges of a sorted timestamp list that fall inside each (start, end) interval."""
    return [(bisect.bisect_left(ts_list, a), bisect.bisect_right(ts_list, b)) for a, b in intervals]


def _per_network(segs, ticks, events, targets, busy):
    """The key figures separately for each network used (home Wi-Fi, phone hotspot, cable...)."""
    if not segs:
        return []
    ts_list = [t[0] for t in ticks]
    groups = {}
    for x in segs:
        g = groups.setdefault(x["key"], {"label": x["label"], "kind": x["kind"], "intervals": []})
        g["intervals"].append((x["start"], x["end"]))
    out = []
    for g in groups.values():
        iv = g["intervals"]
        rows = [t for a, b in _ranges(iv, ts_list) for t in ticks[a:b]]
        if not rows:
            continue
        inside = lambda ts: any(a <= ts < b for a, b in iv)  # noqa: E731
        outs = [e for e in events if e["kind"] == "outage" and inside(e["start"])]
        down = sum((e["end"] or e["start"]) - e["start"] for e in outs)
        hours = len(rows) / 3600.0
        in_busy = _interval_test(busy)
        up = [t for t in rows if t[1] == "up" and not in_busy(t[0])]
        ws = explain.window_stats(up, targets) if up else {}
        out.append({
            "label": g["label"], "kind": g["kind"], "seconds": len(rows), "times": len(iv),
            "uptime": round(max(0.0, 100 * (1 - down / len(rows))), 2),
            "outages": len(outs), "downtime": round(down, 1),
            "blips": sum(1 for e in events if e["kind"] == "blip" and inside(e["start"])),
            "slowdowns": sum(1 for e in events if e["kind"] in ("packet_loss", "high_latency", "jitter")
                             and inside(e["start"])),
            "link_drop_s_per_h": round(sum(1 for t in rows if t[1] in LINK_DOWN) / hours, 1) if hours else None,
            "med": ws.get("med"), "jitter": ws.get("jitter"), "loss": ws.get("loss"), "gw_loss": ws.get("gw_loss"),
        })
    out.sort(key=lambda r: -r["seconds"])
    return out


def _per_access_point(wifi_rows, ticks, events, segs, min_seconds=1800):
    """On your own Wi-Fi (not a phone hotspot, whose address changes each time), how each access point did.
    A mesh unit or extender that is placed too far away shows up here as many more drops per hour."""
    rows = [w for w in wifi_rows if w["connected"] and w["bssid"]]
    if len(rows) < 2 or not ticks:
        return []
    wts = [w["ts"] for w in rows]
    per = defaultdict(lambda: {"n": 0, "down": 0, "rssi": [], "band": None, "ssid": None})
    for t in ticks:
        i = bisect.bisect_right(wts, t[0]) - 1
        if i < 0 or t[0] - wts[i] > 60:
            continue
        w = rows[i]
        seg = networks.at(segs, t[0])
        if seg and seg["kind"] == "hotspot":
            continue
        p = per[w["bssid"]]
        p["n"] += 1
        p["down"] += t[1] in LINK_DOWN
    for w in rows:
        if w["bssid"] in per and w["rssi"] is not None:
            per[w["bssid"]]["rssi"].append(w["rssi"])
            per[w["bssid"]]["band"] = w["band"]
            per[w["bssid"]]["ssid"] = w["ssid"]
    out = [{"bssid": b, "ssid": p["ssid"], "band": p["band"], "seconds": p["n"],
            "rssi_med": round(median(p["rssi"]), 0) if p["rssi"] else None,
            "link_drop_s_per_h": round(p["down"] / (p["n"] / 3600.0), 1)}
           for b, p in per.items() if p["n"] >= min_seconds]
    out.sort(key=lambda r: -r["seconds"])
    return out if len(out) > 1 else []


def _kpi(name, value, unit, verdict, help_text, digits=1):
    if value is not None:
        value = round(value, digits) if digits else int(round(value))
    return {"name": name, "value": value, "unit": unit, "verdict": verdict, "help": help_text}


def _uses(st, outages, blips, monitored, speed, call_mos):
    med, jit, loss = st.get("med"), st.get("jitter") or 0, st.get("loss") or 0
    drops_per_h = (len(outages) + len(blips)) / max(monitored / 3600, 0.25)
    down = speed.get("down_mbps") if speed else None

    def worst(*vals):
        order = ["good", "fair", "poor"]
        vals = [v for v in vals if v]
        return max(vals, key=order.index) if vals else None

    drop_r = "good" if drops_per_h < 0.2 else "fair" if drops_per_h < 1.5 else "poor"
    out = [
        {"use": "Video calls (Zoom, Teams, FaceTime)",
         "rating": worst(rate(call_mos, 4.0, 3.6, True), drop_r),
         "why": f"Call quality score {call_mos}/5" + (f", {drops_per_h:.1f} drops per hour" if drops_per_h >= 0.2 else "")},
        {"use": "Online gaming",
         "rating": worst(rate(med, 40, 80), rate(jit, 8, 20), rate(loss, 0.3, 1.5), drop_r),
         "why": f"Ping {med:.0f} ms, jitter {jit:.0f} ms, loss {loss:.1f}%" if med is not None else "No data"},
        {"use": "Streaming video (Netflix, YouTube 4K)",
         "rating": worst(rate(down, 25, 10, True) if down else None, "good" if drops_per_h < 1.5 else "fair"),
         "why": (f"{down} Mbps download" if down else "Run a speed test to rate this") +
                ("; short drops are hidden by buffering" if blips else "")},
        {"use": "Browsing and apps",
         "rating": worst(rate(med, 60, 150), drop_r if outages else "good"),
         "why": f"{len(outages)} outage(s) during the session" if outages else "Responsive and stable"},
    ]
    return out


def _findings(st, outages, blips, events, dns, wifi_sum, speed, hourly, net, targets, monitored, asleep, span,
              wifi, http, plan, net_rows=(), ap_rows=()):
    f = []

    def add(level, title, text, todo=""):
        f.append({"level": level, "title": title, "text": text, "todo": todo})

    _network_findings(add, net_rows, ap_rows)
    hot = [e for e in outages if e.get("net_kind") == "hotspot"]
    outages = [e for e in outages if e.get("net_kind") != "hotspot"]

    # Outages by cause
    if outages:
        groups = Counter(e["cause"] for e in outages)
        home = sum(groups[c] for c in HOME_CAUSES)
        prov = sum(groups[c] for c in PROVIDER_CAUSES)
        unknown = len(outages) - home - prov
        total_down = sum((e["end"] or time.time()) - e["start"] for e in outages)
        longest = max(outages, key=lambda e: (e["end"] or time.time()) - e["start"])
        parts = []
        if home:
            parts.append(f"{home} {'were' if home > 1 else 'was'} inside your home "
                         f"({'Wi-Fi or router' if wifi else 'router or cable'})")
        if prov:
            parts.append(f"{prov} {'were' if prov > 1 else 'was'} at your internet provider")
        if unknown:
            parts.append(f"{unknown} could not be pinned down")
        if hot:
            parts.append(f"plus {len(hot)} while on the phone hotspot (counted separately)")
        text = (f"The internet was unreachable {len(outages)} time{'s' if len(outages) > 1 else ''}, "
                f"{fmt_dur(total_down)} in total. " + ("Of these, " + ", ".join(parts) + ". " if parts else "")
                + f"The longest lasted {fmt_dur((longest['end'] or time.time()) - longest['start'])} "
                  f"({fmt_time(longest['start'], True)}).")
        if home >= max(prov, 1):
            todo = explain.explanation(dict(longest if longest["cause"] in HOME_CAUSES else
                                            next(e for e in outages if e["cause"] in HOME_CAUSES)))[1]
            add("bad", "Most outages started inside your home", text, todo)
        elif prov:
            add("bad", "Your internet provider caused the outages", text,
                "Nothing at home caused these. Send this report to your provider: it shows the exact times and "
                "that your router stayed reachable.")
        else:
            add("bad", "Internet outages", text, explain.explanation(dict(longest))[1])
    elif hot:
        add("good", "No outages on your home connection",
            f"All {len(hot)} drop(s) happened while this device was on the phone hotspot.")
    else:
        add("good", "No outages", f"The connection did not drop once in {fmt_dur(monitored)} of monitoring.")

    if len(blips) >= 3:
        causes = Counter(e["cause"] for e in blips)
        main = causes.most_common(1)[0][0]
        where = {"local": "this device's network link", "router": "the link to your router",
                 "modem": "the modem"}.get(main, "the provider's side")
        add("warn" if len(blips) >= 10 else "info", f"{len(blips)} brief hiccups (1–2 seconds)",
            f"Most of them were on {where}. You may notice them as a short freeze in calls or games.",
            "Short hiccups on Wi-Fi usually mean interference or weak signal." if main in HOME_CAUSES else "")

    # Loss
    loss, gw_loss = st.get("loss"), st.get("gw_loss")
    if loss is not None and loss >= 1:
        if gw_loss is not None and gw_loss >= loss * 0.6:
            add("warn", f"{loss:.1f}% packet loss, starting in your home",
                f"Messages were already being lost between this device and your router ({gw_loss:.1f}%).",
                "Improve the Wi-Fi link (5 GHz, closer, less interference) or use a cable." if wifi
                else "Check the network cable and router port.")
        else:
            add("warn", f"{loss:.1f}% packet loss on the provider side",
                "Your router answered reliably, but messages to the internet got lost beyond it.",
                "If this persists, report it to your provider.")
    elif loss is not None:
        add("good", "Almost no packet loss", f"Only {loss:.2f}% of test messages were lost outside of outages.")
    for k in st.get("unreliable") or []:
        host = (targets.get(k) or {}).get("host", k)
        add("info", f"Test server {host} ignored {st['loss_by_target'][k]:.1f}% of pings (not counted)",
            "The other test servers answered normally at the same time, so this was that server limiting "
            "pings, not a problem with your connection. It is left out of the packet loss figure.")

    # Latency and jitter
    med, p95, jit = st.get("med"), st.get("p95"), st.get("jitter")
    if med is not None:
        if med > 100:
            add("warn", f"High ping ({med:.0f} ms)", "Websites will feel sluggish and games laggy.",
                "Check whether the router's delay is also high (see Router ping). If not, it is the provider.")
        elif p95 and p95 > max(150, med * 3):
            add("warn", "Frequent ping spikes",
                f"Typical ping is a good {med:.0f} ms, but 1 in 20 moments jumps to {p95:.0f} ms or more.",
                "Spikes usually come from busy Wi-Fi or someone uploading/downloading. SQM in the router helps.")
        else:
            add("good", f"Responsive connection ({med:.0f} ms ping)", "Delay to the internet is low and steady.")
    if jit is not None and jit > 20:
        add("warn", f"Unstable ping (jitter {jit:.0f} ms)", "Video and voice calls can sound choppy.",
            "A wired connection or SQM / Smart Queue in the router usually fixes jitter.")
    gw_med, gw_j = st.get("gw_med"), st.get("gw_jitter")
    if wifi and gw_med is not None and (gw_med > 15 or (gw_j or 0) > 15):
        add("warn", "Your Wi-Fi itself adds delay",
            f"Just reaching your router takes {gw_med:.0f} ms (jitter {gw_j or 0:.0f} ms). On a healthy Wi-Fi "
            "this is under 5–10 ms.",
            "The Wi-Fi channel is crowded or the signal is weak. Try 5 GHz, a different channel, or move closer.")

    # Periods where the connection worked but was degraded
    degr = [e for e in events if e["kind"] in ("packet_loss", "high_latency", "jitter")]
    if degr:
        home = sum(1 for e in degr if e["cause"] == "local")
        total = sum((e["end"] or time.time()) - e["start"] for e in degr)
        add("warn", f"{len(degr)} period{'s' if len(degr) > 1 else ''} of slow or unstable connection",
            f"For {fmt_dur(total)} in total the connection worked but was laggy or lost data. "
            + (f"{home} of them started inside your home ({'Wi-Fi' if wifi else 'home network'})."
               if home else "They started beyond your router, on the provider side."),
            explain.explanation(dict(degr[0]))[1])
    weak = [e for e in events if e["kind"] == "weak_signal"]
    if weak and not (wifi_sum and wifi_sum.get("rssi_med") is not None and wifi_sum["rssi_med"] < -70):
        total = sum((e["end"] or time.time()) - e["start"] for e in weak)
        add("warn", f"Wi-Fi signal became weak {len(weak)} time{'s' if len(weak) > 1 else ''}",
            f"For {fmt_dur(total)} in total the signal fell below -72 dBm "
            f"(weakest {min(e.get('values', {}).get('min_rssi', 0) for e in weak):.0f} dBm).",
            "If this device moves around, those were probably dead spots. Otherwise something blocks the "
            "signal at times (doors, people, a microwave). A mesh point or better router placement helps.")

    # Wi-Fi
    if wifi_sum and wifi_sum.get("rssi_med") is not None:
        r = wifi_sum["rssi_med"]
        if r < -70 or (wifi_sum.get("weak_pct") or 0) > 25:
            add("warn", f"Weak Wi-Fi signal ({r:.0f} dBm, {wifi_sum['signal_words']})",
                f"The signal was weak {wifi_sum.get('weak_pct', 0):.0f}% of the time (weakest {wifi_sum['rssi_min']:.0f} dBm). "
                "Weak signal means slower speed and more drops.",
                "Move this device or the router, avoid walls and metal, or add a mesh access point.")
        else:
            add("good", f"Wi-Fi signal is {wifi_sum['signal_words']} ({r:.0f} dBm)",
                f"Connected to {wifi_sum.get('ssid') or 'your network'}"
                + (f" on {', '.join(wifi_sum['bands'])}" if wifi_sum.get("bands") else "")
                + (f", link speed about {wifi_sum['rate_med']:.0f} Mbps." if wifi_sum.get("rate_med") else "."))
        if wifi_sum.get("bands") == ["2.4 GHz"]:
            add("info", "Using the slower 2.4 GHz Wi-Fi band",
                "2.4 GHz reaches further but is slower and crowded by neighbours, Bluetooth and microwaves.",
                "If your router has 5 GHz, connect this device to it (often a network name ending in -5G).")
        if wifi_sum.get("roams", 0) >= 3:
            add("info", f"Switched access points {wifi_sum['roams']} times",
                "This device kept hopping between Wi-Fi access points (mesh/extender).",
                "If drops line up with these switches, enable fast roaming (802.11r) or move the access points.")
        if wifi_sum.get("channel_changes", 0) >= 3:
            add("info", f"Wi-Fi channel changed {wifi_sum['channel_changes']} times",
                "The router kept moving channels, a sign of a crowded radio environment.",
                "Set a fixed channel in the router (1, 6 or 11 on 2.4 GHz; a non-DFS channel on 5 GHz).")

    # DNS
    dns_events = [e for e in events if e["kind"] == "dns"]
    if dns_events:
        add("bad", f"Name lookups (DNS) failed {len(dns_events)} time{'s' if len(dns_events) > 1 else ''}",
            "During these, the line worked but websites could not be found. "
            + explain.explanation(dict(dns_events[0]))[0], explain.explanation(dict(dns_events[0]))[1])
    elif dns["system_med"] and dns["public_med"] and dns["system_med"] > dns["public_med"] + 30:
        add("info", "Your DNS server is slower than a public one",
            f"Your DNS answers in about {dns['system_med']:.0f} ms, Cloudflare's 1.1.1.1 in {dns['public_med']:.0f} ms.",
            "Switching DNS to 1.1.1.1 or 8.8.8.8 makes every new website open a bit faster.")

    # Speed / bufferbloat
    for sp in speed[-1:]:
        if sp.get("grade") in ("C", "D", "F"):
            add("warn", f"Bufferbloat grade {sp['grade']}: lag when the line is busy",
                f"Ping rose by {sp.get('bloat_ms', 0):.0f} ms while downloading or uploading. Calls and games suffer "
                "whenever someone at home is streaming or uploading.",
                "Turn on SQM / Smart Queue / Adaptive QoS in your router, set to about 90% of your plan speed.")
        elif sp.get("grade"):
            add("good", f"Bufferbloat grade {sp['grade']}", "Ping stays low even when the line is fully used.")

    # Speed versus the plan the user pays for
    measured = [x for x in speed if x.get("down_mbps")]
    if measured and plan.get("plan_down_mbps"):
        best_down = max(x["down_mbps"] for x in measured)
        pct = 100 * best_down / plan["plan_down_mbps"]
        if pct < 50:
            add("warn", f"Download speed is only {pct:.0f}% of your plan",
                f"Best result {best_down:.0f} Mbps against {plan['plan_down_mbps']:.0f} Mbps paid for.",
                ("On Wi-Fi, first test next to the router or on a cable: if it is fast there, the Wi-Fi is the "
                 "limit. " if wifi else "") + "If a wired test is also slow, contact your provider.")
        elif pct >= 80:
            add("good", f"You get the speed you pay for ({pct:.0f}% of plan)",
                f"Best result {best_down:.0f} Mbps against {plan['plan_down_mbps']:.0f} Mbps.")
        else:
            add("info", f"Download speed is {pct:.0f}% of your plan",
                f"Best result {best_down:.0f} Mbps against {plan['plan_down_mbps']:.0f} Mbps. Some loss is normal, "
                "especially on Wi-Fi.")

    # Public IP changes
    # Switching to another network (e.g. the phone's hotspot) and back always changes the public address:
    # those changes are expected and are not reconnects of your line.
    switches = [e["start"] for e in events if e["kind"] == "network_change"]
    ipc = [e for e in events if e["kind"] == "ip_change" and not (e.get("values") or {}).get("after_switch")
           and not any(abs(e["start"] - t) <= 900 for t in switches)]
    if ipc:
        add("warn" if len(ipc) >= 2 else "info", f"Public IP address changed {len(ipc)} time(s)",
            "Your router reconnected to the provider and got a new address. Each reconnect interrupts the connection.",
            "Several reconnects a day point to an unstable line or modem; report it to your provider.")

    if net.get("double_nat"):
        add("info", "Two routers in a row (double NAT)",
            "Your traffic passes through two routers (for example the provider's box and your own router).",
            "Usually harmless, but it can break gaming and video calls. Put the provider's box in bridge mode.")
    if net.get("gateway_silent"):
        add("info", "Your router does not answer tests",
            "It blocks ping, so the tool cannot tell router problems from provider problems on this network.",
            "Run the monitor on a second device (e.g. the Raspberry Pi on a cable) to compare.")

    # Evening congestion
    meds = [h for h in hourly if h["med"] is not None]
    if len(meds) >= 6:
        lo = min(meds, key=lambda h: h["med"])
        hi = max(meds, key=lambda h: h["med"])
        if hi["med"] > lo["med"] * 2 and hi["med"] - lo["med"] > 25:
            add("warn", f"Slowest around {hi['hour']:02d}:00",
                f"Ping averages {hi['med']:.0f} ms around {hi['hour']:02d}:00 versus {lo['med']:.0f} ms around "
                f"{lo['hour']:02d}:00. A daily pattern like this usually means provider congestion at busy hours.",
                "If it is the evening, it is typical provider congestion. Report it if it disrupts you.")

    if asleep > 60 and asleep > 0.05 * span:
        add("info", f"This device was asleep for {fmt_dur(asleep)}",
            "Those periods were not measured and are not counted as outages.",
            "Use the Raspberry Pi for 24/7 monitoring.")
    if http["tests"] and http["failed"] and http["failed"] / http["tests"] > 0.1 and not outages:
        add("warn", "Some web page tests failed",
            f"{http['failed']} of {http['tests']} test page loads failed although ping worked.",
            "This can be DNS, a firewall or the provider's network. Check the incidents list for details.")
    order = {"bad": 0, "warn": 1, "info": 2, "good": 3}
    f.sort(key=lambda x: order[x["level"]])
    return f


def _network_findings(add, net_rows, ap_rows):
    net_rows = [r for r in net_rows if r["seconds"] >= 300]   # ignore a few minutes on a neighbour network
    if len(net_rows) > 1:
        parts = [f"{r['label']} for {fmt_dur(r['seconds'])}" for r in net_rows]
        add("info", f"This device used {len(net_rows)} networks",
            "It was on " + networks.fmt_list(parts) + ". The \"Networks used\" table shows each one "
            "separately, so the phone hotspot's mobile-data drops are not blamed on your home internet.")
    # The same short drops on every network point at this computer's own Wi-Fi, not at any one router.
    wl = [r for r in net_rows if r["kind"] in ("wifi", "hotspot") and r["seconds"] >= 1800
          and r.get("link_drop_s_per_h") is not None]
    if len(wl) >= 2 and all(r["link_drop_s_per_h"] >= 10 for r in wl):
        add("warn", "This computer's Wi-Fi drops out on every network",
            "It lost contact with the router for " + networks.fmt_list(
                [f"{r['link_drop_s_per_h']:.0f} s per hour on {r['label']}" for r in wl])
            + ". Because it happens on different networks, this computer's Wi-Fi adapter (or its power saving) "
              "is a likely cause, not only the router.",
            "Update the Wi-Fi driver from the laptop or chip maker's website. In Device Manager, open the Wi-Fi "
            "adapter, and on Power Management untick \"Allow the computer to turn off this device to save power\". "
            "In Power Options set Wireless Adapter Settings to Maximum Performance.")
    if len(ap_rows) >= 2:
        worst = max(ap_rows, key=lambda r: r["link_drop_s_per_h"])
        best = min(ap_rows, key=lambda r: r["link_drop_s_per_h"])
        if worst["link_drop_s_per_h"] >= max(2 * best["link_drop_s_per_h"], best["link_drop_s_per_h"] + 10):
            sig = lambda r: f", signal {r['rssi_med']:.0f} dBm" if r.get("rssi_med") is not None else ""  # noqa
            add("warn", "One Wi-Fi access point drops much more often",
                f"Connected to access point {worst['bssid']} ({fmt_dur(worst['seconds'])}{sig(worst)}) this device "
                f"lost the router for {worst['link_drop_s_per_h']:.0f} s per hour, against "
                f"{best['link_drop_s_per_h']:.0f} s per hour on {best['bssid']} ({fmt_dur(best['seconds'])}{sig(best)}).",
                "That is probably a mesh unit or extender that is too far away. Move it closer to the main router, "
                "or connect this computer to the main router directly when you are near it.")


def _score(uptime, outages, blips, st, dns, wifi_sum, monitored):
    score = 100.0
    if uptime is not None:
        score -= min(40, (100 - uptime) * 15)
    hours = max(monitored / 3600, 0.5)
    score -= min(20, 4 * len(outages) / hours)
    score -= min(8, 0.5 * len(blips) / hours)
    score -= min(20, (st.get("loss") or 0) * 5)
    med = st.get("med") or 0
    score -= 10 if med > 100 else 5 if med > 60 else 0
    j = st.get("jitter") or 0
    score -= 10 if j > 30 else 5 if j > 15 else 0
    if dns.get("system_fail_pct") and dns["system_fail_pct"] > 2:
        score -= 5
    if wifi_sum and wifi_sum.get("rssi_med") is not None and wifi_sum["rssi_med"] < -70:
        score -= 5
    return max(0, round(score))


def _headline(grade, outages, blips, st, findings, monitored, downtime, hotspot_used=False):
    word = {"A": "Excellent", "B": "Good", "C": "Fair", "D": "Poor", "F": "Bad"}[grade]
    problems = [x for x in findings if x["level"] in ("bad", "warn")]
    if not outages and not problems:
        head = f"{word}: your connection was solid for the whole {fmt_dur(monitored)}."
    elif outages:
        home = sum(1 for e in outages if e["cause"] in HOME_CAUSES and e.get("net_kind") != "hotspot")
        prov = sum(1 for e in outages if e["cause"] in PROVIDER_CAUSES and e.get("net_kind") != "hotspot")
        hot = sum(1 for e in outages if e.get("net_kind") == "hotspot")
        where = ("mostly inside your home" if home > max(prov, hot) else "mostly at your provider"
                 if prov > max(home, hot) else "mostly on the phone hotspot" if hot > max(home, prov)
                 else "both at home and at your provider" if home else "")
        if hotspot_used and hot and where != "mostly on the phone hotspot":
            where += f" ({hot} on the phone hotspot)"
        head = (f"{word}: {len(outages)} outage{'s' if len(outages) > 1 else ''} ({fmt_dur(downtime)} offline)"
                + (f", {where}." if where else "."))
    else:
        head = f"{word}: no outages, but {problems[0]['title'][0].lower() + problems[0]['title'][1:]}."
    summary = [p["title"] + ". " + (p["todo"] or "") for p in problems[:3]]
    if not summary:
        summary = ["Nothing to fix. Keep this report as a baseline to compare with later."]
    return head, summary
