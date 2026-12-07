"""'Is it good enough for...' video calls, gaming, streaming and browsing, with the reason for each rating.

Used by the session report and by the Live tab (for the chosen time window). Each card names what actually
decided its rating, so a "Poor" never sits next to only good-looking numbers."""

ORDER = ["good", "fair", "poor"]


def _rate(value, good, fair, higher_is_better=False):
    if value is None:
        return None
    if higher_is_better:
        return "good" if value >= good else "fair" if value >= fair else "poor"
    return "good" if value <= good else "fair" if value <= fair else "poor"


def _per_hour(count, hours):
    # Never extrapolate from a few minutes: one drop in a 10-minute window is "1 per hour", not "6 per hour".
    return count / max(hours, 1.0)


def _join(parts):
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _card(use, factors, fine_text, extra=""):
    """factors: [(rating or None, text)]. The worst rating wins; its texts become the reason."""
    rated = [(r, t) for r, t in factors if r]
    if not rated:
        return {"use": use, "rating": None, "why": "Not enough data yet."}
    worst = max((r for r, _ in rated), key=ORDER.index)
    if worst == "good":
        why = fine_text
    else:
        bad = [t for r, t in rated if r == worst]
        why = ("Poor" if worst == "poor" else "Only fair") + " because of " + _join(bad) + "."
        ok = [t for r, t in rated if r == "good"]
        if ok:
            why += " Otherwise fine (" + _join(ok) + ")."
    return {"use": use, "rating": worst, "why": why + extra}


def rate(stats, outages, blips, hours, speed=None, call_mos=None):
    """outages / blips are counts in the period, hours its measured length."""
    st = stats or {}
    med, jit, loss = st.get("med"), st.get("jitter"), st.get("loss")
    o_h, b_h = _per_hour(outages, hours), _per_hour(blips, hours)
    down = (speed or {}).get("down_mbps")

    out_t = f"{outages} outage{'s' if outages != 1 else ''}" + (f" ({o_h:.1f} per hour)" if hours > 1.5 and outages else "")
    blip_t = f"{b_h:.0f} brief 1-2 s hiccups per hour"
    ping_t = f"ping {med:.0f} ms" if med is not None else ""
    jit_t = f"jitter {jit:.0f} ms" if jit is not None else ""
    loss_t = f"{loss:.1f}% packet loss" if loss is not None else ""

    outage_strict = "good" if o_h < 0.1 else "fair" if o_h < 0.5 else "poor"     # calls and games
    outage_relaxed = "good" if o_h < 0.5 else "fair" if o_h < 2 else "poor"      # streaming buffers, pages retry
    blip_strict = "good" if b_h < 2 else "fair" if b_h < 10 else "poor"          # each one freezes a call/game

    return [
        _card("Video calls (Zoom, Teams, FaceTime)", [
            (_rate(call_mos, 4.0, 3.6, True), f"call quality score {call_mos}/5" if call_mos is not None else ""),
            (outage_strict, out_t if outages else "no outages"),
            (blip_strict, blip_t if blips else "no hiccups"),
        ], f"Call quality score {call_mos}/5 with no disruptive drops." if call_mos is not None else "Stable."),
        _card("Online gaming", [
            (_rate(med, 40, 80), ping_t),
            (_rate(jit, 10, 25), jit_t),
            (_rate(loss, 0.5, 2), loss_t),
            (outage_strict, out_t if outages else "no outages"),
            (blip_strict, blip_t if blips else "no hiccups"),
        ], f"{ping_t.capitalize()}, {jit_t}, {loss_t}, no disruptive drops." if med is not None else "Stable."),
        _card("Streaming video (Netflix, YouTube 4K)", [
            (_rate(down, 25, 10, True), f"{down} Mbps download" if down else ""),
            (outage_relaxed, out_t if outages else "no outages"),
        ], (f"{down} Mbps download is enough for 4K, and short drops are hidden by buffering." if down else
            "Stable enough; short drops are hidden by buffering."),
            "" if down else " Speed isn't rated until you run a speed test."),
        _card("Browsing and apps", [
            (_rate(med, 60, 150), ping_t),
            (outage_relaxed, out_t if outages else "no outages"),
        ], "Responsive and stable." + (" Brief hiccups are too short to notice when browsing." if blips else "")),
    ]
