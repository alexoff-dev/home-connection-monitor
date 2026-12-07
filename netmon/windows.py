"""Summaries for a chosen time window on the Live tab ("last 5 min", "last 1 h", "whole session"...).

Short windows (up to an hour) are computed from the ticks kept in memory. Longer ones are computed with SQL
aggregates straight from the database, so even a week-long Raspberry Pi session stays fast: no Python loop over
hundreds of thousands of rows on every refresh."""
import time

from . import explain, uses
from .util import median

# The buttons on the Live tab, in seconds. 0 = the whole session.
WINDOWS = (300, 900, 1800, 3600, 3 * 3600, 6 * 3600, 24 * 3600, 0)
MEMORY_LIMIT = 3600          # the monitor keeps the last hour of ticks in memory
CACHE_SECONDS = 15           # long windows are recomputed at most this often
CHART_POINTS = 360           # roughly how many points a long-window chart gets

INTERNET_KEYS = explain.INTERNET_KEYS
_BEST = "MIN(COALESCE(i1, 1e9), COALESCE(i2, 1e9), COALESCE(i3, 1e9))"
_DOWN = "(status NOT IN ('up', 'waking'))"


def parse_window(raw):
    """'900' -> 900, 'session' / '0' -> 0. Anything unknown falls back to one hour."""
    if raw in (None, ""):
        return 3600
    if str(raw).lower() in ("0", "session", "all"):
        return 0
    try:
        v = int(float(raw))
    except (TypeError, ValueError):
        return 3600
    return v if v in WINDOWS else max(60, min(v, 7 * 86400))


def label(seconds):
    if not seconds:
        return "whole session"
    if seconds < 3600:
        return f"last {seconds // 60} min"
    h = seconds // 3600
    return f"last {h} hour" + ("s" if h > 1 else "")


def chart_step(span):
    """Seconds per chart point: every second up to 15 min, then coarser so the line stays readable."""
    if span <= 900:
        return 1
    if span <= 1800:
        return 5
    if span <= 3600:
        return 10
    raw = span / CHART_POINTS
    for s in (30, 60, 120, 300, 600, 900, 1800, 3600):
        if raw <= s:
            return s
    return 3600


# --------------------------------------------------------------------------- from memory (<= 1 hour)

def memory_series(ticks, t0, step):
    """[ts, 'up'|'down', router ms, internet ms] per step (median per step; down if any second was down)."""
    if step == 1:
        return [[round(t[0], 1), "up" if t[1] in ("up", "waking") else "down", t[3].get("gw"),
                 explain.best_internet(t[3])] for t in ticks if t[0] >= t0]
    groups = {}
    for t in ticks:
        if t[0] >= t0:
            groups.setdefault(int(t[0] // step) * step, []).append(t)
    out = []
    for ts in sorted(groups):
        rows = groups[ts]
        gw = [t[3].get("gw") for t in rows if t[3].get("gw") is not None]
        inet = [x for x in (explain.best_internet(t[3]) for t in rows) if x is not None]
        down = any(t[1] not in ("up", "waking") for t in rows)
        out.append([ts, "down" if down else "up", round(median(gw), 1) if gw else None,
                    round(median(inet), 1) if inet else None])
    return out


# --------------------------------------------------------------------------- from the database (any length)

def _hist_median(store, expr, where, args, bucket=0.5):
    """Median of an SQL expression using a histogram (SQLite has no MEDIAN). Exact to `bucket` ms."""
    rows = store.query(f"SELECT ROUND(({expr}) / {bucket}) * {bucket} AS v, COUNT(*) AS n FROM ticks "
                       f"WHERE {where} AND ({expr}) IS NOT NULL AND ({expr}) < 1e8 GROUP BY v ORDER BY v", args)
    total = sum(r["n"] for r in rows)
    if not total:
        return None
    half, run = total / 2.0, 0
    for r in rows:
        run += r["n"]
        if run >= half:
            return round(r["v"], 1)
    return round(rows[-1]["v"], 1)


def _sql_jitter(store, col, where, args):
    """Mean difference between consecutive answered pings, like util.jitter, done with a window function."""
    rows = store.query(f"SELECT AVG(ABS(x - px)) AS j FROM (SELECT {col} AS x, LAG({col}) OVER (ORDER BY ts) AS px "
                       f"FROM ticks WHERE {where} AND {col} IS NOT NULL) WHERE px IS NOT NULL", args)
    j = rows[0]["j"] if rows else None
    return round(j, 1) if j is not None else None


def sql_stats(store, sid, t0, t1, targets):
    """The same figures as explain.window_stats, computed in the database for any window length."""
    where, args = "session_id=? AND ts>=? AND ts<=?", (sid, t0, t1)
    inet = [k for k in INTERNET_KEYS if k in targets] or list(INTERNET_KEYS)
    lost_cols = ", ".join(f"SUM(status='up' AND {k} IS NULL) AS lost_{k}" for k in inet)
    extra = ", ".join(f"SUM({k} IS NULL) AS miss_{k}" for k in ("gw", "modem", "isp") if k in targets)
    row = store.query(f"SELECT COUNT(*) AS n, SUM({_DOWN}) AS down_s, SUM(status='up') AS up_n, {lost_cols}"
                      + (f", {extra}" if extra else "") + f" FROM ticks WHERE {where}", args)[0]
    n = row["n"] or 0
    if not n:
        return {}
    up_n = row["up_n"] or 0
    per = {k: 100.0 * (row[f"lost_{k}"] or 0) / up_n for k in inet} if up_n else {}
    loss = sorted(per.values())[(len(per) - 1) // 2] if per else None
    jit = [j for j in (_sql_jitter(store, k, where, args) for k in inet) if j is not None]
    out = {
        "samples": n,
        "med": _hist_median(store, _BEST, where, args),
        "loss": round(loss, 2) if loss is not None else None,
        "loss_by_target": {k: round(v, 2) for k, v in per.items()},
        "unreliable": explain.unreliable_targets(per, loss),
        "jitter": min(jit) if jit else None,
        "down_s": row["down_s"] or 0,
    }
    if "gw" in targets:
        out["gw_med"] = _hist_median(store, "gw", where, args, 0.1)
        out["gw_loss"] = round(100.0 * (row["miss_gw"] or 0) / n, 2)
        out["gw_jitter"] = _sql_jitter(store, "gw", where, args)
    for key in ("modem", "isp"):
        if key in targets:
            out[f"{key}_med"] = _hist_median(store, key, where, args)
            out[f"{key}_loss"] = round(100.0 * (row[f"miss_{key}"] or 0) / n, 2)
    return out


def sql_series(store, sid, t0, t1, step):
    rows = store.query(
        f"SELECT CAST(ts / {step} AS INTEGER) * {step} AS b, AVG(gw) AS gw, "
        f"AVG(NULLIF({_BEST}, 1e9)) AS inet, MAX({_DOWN}) AS down "
        "FROM ticks WHERE session_id=? AND ts>=? AND ts<=? GROUP BY b ORDER BY b", (sid, t0, t1))
    return [[r["b"], "down" if r["down"] else "up", round(r["gw"], 1) if r["gw"] is not None else None,
             round(r["inet"], 1) if r["inet"] is not None else None] for r in rows]


# --------------------------------------------------------------------------- events in the window

def overlaps(ev, t0, now):
    end = ev.get("end")
    return (ev.get("start") or 0) <= now and (end if end is not None else now) >= t0


def event_counts(events, t0, now):
    evs = [e for e in events if overlaps(e, t0, now)]
    areas = {a: 0 for a in explain.AREAS}
    for e in evs:
        if e["severity"] in ("critical", "warning"):
            areas[explain.area(e)] += 1
    return {
        "areas": areas,
        "problems": sum(1 for e in evs if e["severity"] in ("critical", "warning")),
        "outage": sum(1 for e in evs if e["kind"] == "outage"),
        "hotspot_outages": sum(1 for e in evs if e["kind"] == "outage" and e.get("net_kind") == "hotspot"),
        "all": len(evs),
        "slowdowns": sum(1 for e in evs if e["kind"] in ("packet_loss", "high_latency", "jitter")),
        "dns": sum(1 for e in evs if e["kind"] == "dns"),
        "blips": sum(1 for e in evs if e["kind"] == "blip"),
        "other_warnings": sum(1 for e in evs if e["severity"] == "warning"
                              and e["kind"] not in ("packet_loss", "high_latency", "jitter")),
    }


def outage_seconds(events, t0, now):
    """Offline time inside the window: outages clipped to it (brief 1-2 s hiccups are not outages)."""
    total = 0.0
    for e in events:
        if e["kind"] == "outage" and overlaps(e, t0, now):
            end = e.get("end") if e.get("end") is not None else now
            total += max(0.0, min(end, now) - max(e["start"], t0))
    return total


# --------------------------------------------------------------------------- the whole summary

def summary(mon, ticks, now, seconds):
    """Everything the Live tab shows for one time window."""
    started = mon.first_tick_ts or mon.started or now
    t0_req = now - seconds if seconds else started
    t0 = max(t0_req, started)
    span = max(1.0, now - t0)
    step = chart_step(seconds or span)
    if seconds and seconds <= MEMORY_LIMIT:
        rows = [t for t in ticks if t[0] >= t0]
        stats = explain.window_stats(rows, mon.targets)
        series = memory_series(ticks, t0, step)
        measured = len(rows)
    else:
        key = (mon.sid, seconds)
        cache = mon._win_cache.get(key)
        if cache and now - cache[0] < CACHE_SECONDS:
            stats, series, measured = cache[1]
        else:
            stats = sql_stats(mon.store, mon.sid, t0, now, mon.targets) if mon.sid else {}
            series = sql_series(mon.store, mon.sid, t0, now, step) if mon.sid else []
            measured = stats.get("samples", 0)
            mon._win_cache[key] = (now, (stats, series, measured))
    down = outage_seconds(mon.events, t0, now)
    counts = event_counts(mon.events, t0, now)
    measured = max(measured, 1)
    out = {
        "seconds": seconds, "label": label(seconds), "start": t0, "end": now, "step": step,
        "partial": bool(seconds) and t0_req < started,   # the session is shorter than the window
        "stats": stats,
        "health": explain.health(stats, "ok"),
        "uptime_pct": round(max(0.0, 100.0 * (1 - down / measured)), 2) if stats else None,
        "downtime": round(down, 1),
        "measured": measured,
        "counts": counts,
        "series": series,
    }
    out["summary"] = explain.window_sentence(out)
    from .report import mos   # here, not at the top: report is the heavier module
    last_speed = (mon.speed or {}).get("last") or None
    if last_speed and (last_speed.get("error") or not last_speed.get("down_mbps")):
        last_speed = None
    out["uses"] = uses.rate(stats, counts["outage"], counts["blips"], measured / 3600.0, last_speed,
                            mos(stats.get("med"), stats.get("jitter"), stats.get("loss")) if stats else None)
    return out
