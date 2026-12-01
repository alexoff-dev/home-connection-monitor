"""Turns measurements into plain-language explanations a non-specialist can act on."""
import time

from .util import jitter, median

INTERNET_KEYS = ("i1", "i2", "i3")
LOCALITY = ["local", "router", "modem", "isp_edge", "isp_core", "isp", "internet"]


# --------------------------------------------------------------------------- small helpers

def best_internet(v):
    vals = [v.get(k) for k in INTERNET_KEYS if v.get(k) is not None]
    return min(vals) if vals else None


def internet_loss_frac(v):
    present = [k for k in INTERNET_KEYS if k in v]
    if not present:
        return None
    return round(sum(1 for k in present if v.get(k) is None) / len(present), 2)


def connection_label(net):
    """'Wi-Fi HomeNet', 'Ethernet' or 'Wi-Fi': used in session names, file names and comparisons."""
    kind = (net or {}).get("iface_type")
    if kind == "wifi":
        return f"Wi-Fi {net['ssid']}" if net.get("ssid") else "Wi-Fi"
    if kind == "ethernet":
        return "Ethernet"
    return "Network"


def fmt_dur(sec):
    sec = int(round(sec or 0))
    if sec < 60:
        return f"{sec} second{'s' if sec != 1 else ''}"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} min {s} s" if s and m < 10 else f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h"


def fmt_time(ts, with_date=False):
    if ts is None:
        return "now"
    return time.strftime("%a %d %b %H:%M:%S" if with_date else "%H:%M:%S", time.localtime(ts))


def signal_words(rssi):
    if rssi is None:
        return None
    if rssi >= -55:
        return "excellent"
    if rssi >= -65:
        return "good"
    if rssi >= -70:
        return "fair"
    if rssi >= -78:
        return "weak"
    return "very weak"


def root_cause(statuses):
    """The failing link closest to you that was seen for a meaningful part of the failure."""
    bad = [s for s in statuses if s in LOCALITY]
    if not bad:
        return "internet"
    # In a failure of 3+ seconds, one stray second (a router briefly too busy to answer a ping, which
    # routers do under load) must not be enough to blame your home: require at least 2 such seconds.
    need = max(1 if len(bad) <= 2 else 2, -(-len(bad) // 5))
    for s in LOCALITY:
        if bad.count(s) >= need:
            return s
    return bad[0]


def robust_loss(rows, keys=INTERNET_KEYS):
    """Internet packet loss that one misbehaving test server can't inflate.

    Loss on your own line hits every server about equally, while a server that rate-limits or ignores
    some pings loses only its own replies. So we take the per-server loss and use the middle value
    (with three servers the median; with two the lower one). Only 'up' seconds count: loss during an
    outage is reported as the outage itself. Returns (loss %, {key: loss %}) or (None, {})."""
    sent = {k: 0 for k in keys}
    lost = {k: 0 for k in keys}
    for t in rows:
        if t[1] != "up":
            continue
        for k in keys:
            if k in t[3]:
                sent[k] += 1
                lost[k] += t[3][k] is None
    per = {k: 100.0 * lost[k] / sent[k] for k in keys if sent[k]}
    if not per:
        return None, {}
    vals = sorted(per.values())
    return vals[(len(vals) - 1) // 2], per


def unreliable_targets(per, loss):
    """Servers that lost far more than the connection as a whole: their own problem, not yours."""
    if len(per) < 3 or loss is None:
        return []
    return [k for k, v in per.items() if v >= 2 and v >= 3 * loss + 1]


def window_stats(rows, targets):
    """Latency / loss / jitter over a list of ticks (ts, status, has_ip, values)."""
    if not rows:
        return {}
    inet_keys = [k for k in INTERNET_KEYS if k in targets] or list(INTERNET_KEYS)
    per_target = {k: [t[3].get(k) for t in rows] for k in inet_keys}
    loss, loss_by = robust_loss(rows, inet_keys)
    best = [best_internet(t[3]) for t in rows]
    best_ok = [b for b in best if b is not None]
    jit = [j for j in (jitter(per_target[k]) for k in inet_keys) if j is not None]
    out = {
        "samples": len(rows),
        "med": round(median(best_ok), 1) if best_ok else None,
        "loss": round(loss, 2) if loss is not None else None,
        "loss_by_target": {k: round(v, 2) for k, v in loss_by.items()},
        "unreliable": unreliable_targets(loss_by, loss),
        "jitter": round(min(jit), 1) if jit else None,
        "down_s": sum(1 for t in rows if t[1] not in ("up", "waking")),
    }
    if "gw" in targets:
        g = [t[3].get("gw") for t in rows]
        gok = [x for x in g if x is not None]
        out["gw_med"] = round(median(gok), 1) if gok else None
        out["gw_loss"] = round(100 * (len(g) - len(gok)) / len(g), 2) if g else None
        out["gw_jitter"] = round(jitter(g), 1) if jitter(g) is not None else None
    for key in ("modem", "isp"):
        if key in targets:
            vals = [t[3].get(key) for t in rows]
            ok = [x for x in vals if x is not None]
            out[f"{key}_med"] = round(median(ok), 1) if ok else None
            out[f"{key}_loss"] = round(100 * (len(vals) - len(ok)) / len(vals), 2) if vals else None
    return out


# --------------------------------------------------------------------------- outage context

def outage_context(ev):
    """Extra clues collected around an outage (Wi-Fi roaming, weak signal...)."""
    ctx = list(ev.get("context") or [])
    wb, wa = ev.get("wifi_before") or {}, ev.get("wifi_after") or {}
    if wb.get("bssid") and wa.get("bssid") and wb["bssid"] != wa["bssid"]:
        ctx.append("roamed")
    if wb.get("band") and wa.get("band") and wb["band"] != wa["band"]:
        ctx.append("band_changed")
    if wb.get("rssi") is not None and wb["rssi"] < -72:
        ctx.append("weak_before")
    return sorted(set(ctx))


# --------------------------------------------------------------------------- titles and explanations

def _pct(x):
    """12 -> '12%', 3.4 -> '3.4%', 0.6 -> '0.6%' (whole numbers hide small but real loss)."""
    return f"{x:.0f}%" if x >= 10 else f"{x:.1f}%".replace(".0%", "%")


def _link_word(ev):
    return "Wi-Fi" if ev.get("iface_type") == "wifi" else "network cable" if ev.get("iface_type") == "ethernet" \
        else "network connection"


def title(ev):
    k, c = ev.get("kind"), ev.get("cause")
    wifi = ev.get("iface_type") == "wifi"
    v = ev.get("values") or {}
    if k in ("outage", "blip"):
        prefix = "Brief drop: " if k == "blip" else ""
        t = {
            "local": "This device lost its Wi-Fi connection" if wifi else "This device lost its network connection",
            "router": "Lost contact with the router over Wi-Fi" if wifi else "Your router stopped responding",
            "modem": "Your modem / provider box stopped responding",
            "isp_edge": "Your internet provider was down",
            "isp_core": "Problem inside your provider's network",
            "isp": "Your internet provider was down",
            "internet": "No internet connection",
        }.get(c, "No internet connection")
        return prefix + (t[0].lower() + t[1:] if prefix else t)
    if k == "dns":
        return "Websites couldn't load: name lookups (DNS) failed"
    if k == "packet_loss":
        return "Packet loss on your Wi-Fi / home network" if c == "local" else "Packet loss on the provider's side"
    if k == "high_latency":
        return "Slow responses caused inside your home network" if c == "local" else \
            "Slow responses (high ping) from the internet"
    if k == "jitter":
        return "Unstable ping (jitter)"
    if k == "weak_signal":
        return "Weak Wi-Fi signal"
    if k == "roam":
        return "Switched to a different Wi-Fi access point"
    if k == "channel_change":
        return "Wi-Fi channel changed"
    if k == "ip_change":
        return "Your public IP address changed"
    if k == "network_change":
        return "Your network setup changed"
    if k == "sleep":
        return "This device was asleep (not monitoring)"
    if k == "speedtest":
        if v.get("down_mbps") is None:
            return "Speed test failed"
        return f"Speed test: {v.get('down_mbps')} Mbps down / {v.get('up_mbps')} Mbps up"
    return k.replace("_", " ").capitalize()


def explanation(ev):
    """(what happened, what to do) in plain language."""
    k, c = ev.get("kind"), ev.get("cause")
    wifi = ev.get("iface_type") == "wifi"
    v = ev.get("values") or {}
    ctx = set(ev.get("context") or [])
    dur = (ev.get("end") or time.time()) - (ev.get("start") or time.time())
    wb = ev.get("wifi_before") or {}
    what, todo = "", ""
    if k in ("outage", "blip"):
        d = fmt_dur(max(dur, 1))
        if c == "local":
            what = (f"For {d} this device had no connection to your home network at all"
                    + (" (the Wi-Fi link dropped)." if wifi else " (cable or network adapter lost the link)."))
            if wifi:
                todo = ("If this repeats, the Wi-Fi signal where this device sits is the likely cause. "
                        "Move it closer to the router, or add a mesh point / extender. Updating the Wi-Fi "
                        "driver and turning off Wi-Fi power saving also helps.")
            else:
                todo = "Check that the network cable is firmly plugged in at both ends, or try another cable/port."
        elif c == "router":
            if wifi:
                what = (f"For {d} this device was still connected to Wi-Fi but could not reach your router. "
                        "Nothing beyond the router could be tested either.")
                todo = ("This is almost always a Wi-Fi radio problem (interference, weak signal or the router's "
                        "Wi-Fi freezing). If a wired device (such as the Raspberry Pi) stayed online at the same "
                        "time, it was definitely the Wi-Fi. If it happens often, restart the router and change "
                        "the Wi-Fi channel.")
            else:
                what = f"For {d} your router did not answer at all, even over the cable."
                todo = "Your router froze or rebooted. If this repeats, restart it, update its firmware, or replace it."
        elif c == "modem":
            what = (f"For {d} your own router was fine, but the box behind it (the provider's modem/ONT, or a "
                    "second router) stopped answering.")
            todo = "Check the modem's lights. If it rebooted, contact your provider with the times from this report."
        elif c in ("isp_edge", "isp"):
            what = (f"For {d} your home network was fine (your router answered the whole time), but nothing "
                    "on the internet could be reached. The problem was at your internet provider.")
            todo = ("Nothing in your home caused this. If it happens repeatedly, send this report to your "
                    "provider: it shows the exact times and that your router was working.")
        elif c == "isp_core":
            what = (f"For {d} your router and your provider's first router answered, but the wider internet "
                    "did not. The problem was deeper inside your provider's network.")
            todo = "Nothing in your home caused this. Report the times to your provider if it repeats."
        else:
            what = f"For {d} nothing on the internet could be reached."
            todo = ("The router could not be tested on this network, so the exact place is unknown. Running the "
                    "monitor on a wired device too will pinpoint it.")
        if k == "blip":
            what = f"A {d} hiccup. " + {
                "local": "This device's network link flickered.",
                "router": "The router briefly stopped answering" + (" over Wi-Fi." if wifi else "."),
                "modem": "The modem briefly stopped answering.",
            }.get(c, "The internet briefly stopped answering while your router was fine.")
            todo = "Short hiccups are usually unnoticeable, except as a freeze in a call or game."
        if "roamed" in ctx:
            what += " Right around it, this device switched to a different Wi-Fi access point."
            todo = ("Switching between access points (mesh or extender) caused the drop. Put the access points "
                    "closer together, or turn on fast roaming (802.11r) in the router settings.")
        if "weak_before" in ctx:
            what += f" Just before it, the Wi-Fi signal was {signal_words(wb.get('rssi'))} ({wb.get('rssi'):.0f} dBm)."
        if "band_changed" in ctx:
            what += " The device also switched Wi-Fi band (2.4 / 5 GHz)."
        if "ip_changed" in ctx:
            what += (" Afterwards your public IP address was different, which means your router had to "
                     "reconnect to the provider.")
    elif k == "dns":
        servers = ", ".join(v.get("servers") or []) or "your DNS server"
        what = (f"The connection itself worked, but {servers} stopped answering name lookups, so websites and "
                "apps could not find their servers.")
        if c == "dns_system" and v.get("public_ok"):
            what += " A public DNS server (Cloudflare 1.1.1.1) kept working at the same time."
            todo = ("Change the DNS server in your router (or on this device) to 1.1.1.1 and 8.8.8.8. "
                    "This avoids your provider's / router's unreliable DNS.")
        else:
            todo = "Restart your router. If it continues, contact your provider."
    elif k == "packet_loss":
        lo = v.get("loss") or 0
        pk = (v.get("peak") or {}).get("loss")
        amount = f"About {_pct(lo)} of test messages"
        peak = f" (up to {_pct(pk)} in the worst half-minute)" if pk is not None and pk >= lo + 2 else ""
        gl = v.get("gw_loss")
        if c == "local":
            what = (f"{amount} were lost{peak}, and the loss already started between this "
                    f"device and your router ({_link_word(ev)}).")
            todo = ("Interference or weak signal on Wi-Fi is the usual cause. Try the 5 GHz band, move closer, "
                    "or change the router's Wi-Fi channel." if wifi else "Check the cable and the router.")
        else:
            router = ("your router answered every time" if not gl else
                      f"your router answered almost every time ({gl:.1f}% lost)")
            what = (f"{amount} to the internet were lost{peak}, while {router}. The loss is beyond your router, "
                    "on the provider's side.")
            todo = "Calls and games will stutter. If it lasts or repeats, report it to your provider."
    elif k == "high_latency":
        med = v.get("med")
        if c == "local":
            what = (f"Responses slowed to about {med:.0f} ms, and the delay was already there between this device "
                    "and your router.")
            todo = ("Your Wi-Fi or home network is congested. Someone may be uploading/downloading heavily, or the "
                    "Wi-Fi channel is crowded. Turning on SQM / Smart Queue (QoS) in the router fixes congestion.")
        else:
            what = (f"Responses from the internet slowed to about {med:.0f} ms while your home network was fast. "
                    "This is congestion at your provider or further out.")
            todo = "If this happens every evening, it is provider congestion: tell them, or consider another plan."
    elif k == "jitter":
        what = (f"The response time was jumping around by about {v.get('jitter', 0):.0f} ms. Video calls and games "
                "feel choppy when this happens.")
        todo = ("Often caused by busy Wi-Fi or someone using the full bandwidth. A cable or SQM in the router helps."
                if c == "local" else "The variation came from outside your home: provider congestion.")
    elif k == "weak_signal":
        what = (f"The Wi-Fi signal dropped to {v.get('min_rssi', v.get('rssi', 0)):.0f} dBm "
                f"({signal_words(v.get('min_rssi', v.get('rssi')))}). Below about -70 dBm, speed falls and drops become "
                "likely.")
        todo = "Move closer to the router, remove obstacles, or add a mesh point near this device."
    elif k == "roam":
        what = (f"This device switched from one Wi-Fi access point to another (signal {v.get('rssi_before')} → "
                f"{v.get('rssi_after')} dBm). On mesh networks this is normal, but each switch can cause a short pause.")
        todo = "If drops line up with these switches, enable fast roaming (802.11r) or reposition the mesh points."
    elif k == "channel_change":
        what = (f"Your router moved Wi-Fi from channel {v.get('from')} to {v.get('to')}. Routers do this to avoid "
                "interference; connected devices may pause for a moment.")
        todo = "Frequent changes mean a crowded area: pick a fixed, less crowded channel in the router settings."
    elif k == "ip_change":
        what = (f"Your public internet address changed from {v.get('from')} to {v.get('to')}. "
                + ("This happened right after an outage, which means your router had to reconnect to the provider."
                   if v.get("after_outage") else "Providers do this from time to time; it can cause a short drop."))
        todo = "Occasional changes are normal. Several a day point to an unstable line: tell your provider."
    elif k == "network_change":
        what = f"The network {v.get('what')} changed from {v.get('from')} to {v.get('to')}."
        todo = "Expected if you switched networks or plugged in a cable."
    elif k == "sleep":
        what = (f"This device was asleep or paused for {fmt_dur(dur)}, so nothing was measured. This is not counted "
                "as an internet outage.")
        todo = ("For round-the-clock monitoring, run the tool on an always-on device such as the Raspberry Pi, or "
                "stop this computer from sleeping while a session runs.")
    elif k == "speedtest":
        if v.get("down_mbps") is None:
            what = "The speed test could not reach the test server."
        else:
            what = (f"Download {v.get('down_mbps')} Mbps, upload {v.get('up_mbps')} Mbps. Ping went from "
                    f"{v.get('idle_ms')} ms (idle) to {v.get('down_loaded_ms')} ms while downloading and "
                    f"{v.get('up_loaded_ms')} ms while uploading: bufferbloat grade {v.get('grade')}.")
            if v.get("grade") in ("C", "D", "F"):
                todo = ("Your connection gets laggy when it is busy (bufferbloat). Turn on SQM / Smart Queue / "
                        "Adaptive QoS in the router, set to about 90% of your plan speed.")
    return what, todo


def event_view(ev):
    what, todo = explanation(ev)
    end = ev.get("end")
    return {
        "id": ev.get("id"), "kind": ev.get("kind"), "severity": ev.get("severity"), "cause": ev.get("cause"),
        "start": ev.get("start"), "end": end, "ongoing": end is None,
        "duration": round(((end or time.time()) - ev["start"]), 1) if ev.get("start") else None,
        "title": title(ev), "what": what, "todo": todo, "values": ev.get("values"),
        "context": ev.get("context"),
    }


# --------------------------------------------------------------------------- live headline

def current_state(mon, ticks):
    """The big status banner and the state of each link of the chain."""
    tg = mon.targets
    if not mon.running:
        return {"status": "stopped", "headline": "Not monitoring", "detail": "Press Start to begin a session.",
                "level": "idle", "links": []}
    if mon.preparing or not ticks:
        return {"status": "starting", "headline": "Starting…",
                "detail": "Finding your router and the route to the internet.", "level": "idle", "links": []}
    recent = ticks[-5:]
    last = recent[-1]
    v = last[3]
    status = last[1]
    iface = mon.net.get("iface_type")
    w = mon.wifi_now or {}

    def link_state(key):
        if key not in tg:
            return "unknown"
        vals = [t[3].get(key) for t in recent]
        if vals[-1] is not None:
            return "ok" if sum(x is None for x in vals) <= 1 else "warn"
        return "bad" if sum(x is None for x in vals[-3:]) >= 2 else "warn"

    inet_vals = [best_internet(t[3]) for t in recent]
    inet_state = "ok" if inet_vals[-1] is not None and sum(x is None for x in inet_vals) <= 1 else \
        "warn" if inet_vals[-1] is not None else "bad"
    dns_state = "unknown"
    if mon.dns_hist:
        res = mon.dns_hist[-1][1]
        sysr = [r for r in res if r[1] == "system"]
        dns_state = "ok" if any(r[2] is not None for r in sysr) else "bad" if sysr else "unknown"
    local_state = "ok" if last[2] and not (iface == "wifi" and w.get("connected") is False) else "bad"
    if local_state == "ok" and iface == "wifi" and w.get("rssi") is not None and w["rssi"] < -72:
        local_state = "warn"
    links = [
        {"key": "device", "label": "This device", "state": "ok", "value": mon.device},
        {"key": "link", "label": "Wi-Fi" if iface == "wifi" else "Cable" if iface == "ethernet" else "Network",
         "state": local_state,
         "value": (f"{w.get('rssi'):.0f} dBm" if iface == "wifi" and w.get("rssi") is not None else
                   ("connected" if local_state != "bad" else "disconnected"))},
        {"key": "gw", "label": "Router", "state": link_state("gw"),
         "value": f"{v['gw']:.0f} ms" if v.get("gw") is not None else ("not testable" if "gw" not in tg else "no reply")},
    ]
    if "modem" in tg:
        links.append({"key": "modem", "label": "Modem", "state": link_state("modem"),
                      "value": f"{v['modem']:.0f} ms" if v.get("modem") is not None else "no reply"})
    links.append({"key": "isp", "label": "Provider", "state": link_state("isp") if "isp" in tg else
                  ("ok" if inet_state == "ok" else "unknown"),
                  "value": f"{v['isp']:.0f} ms" if v.get("isp") is not None else ("" if "isp" not in tg else "no reply")})
    links.append({"key": "internet", "label": "Internet", "state": inet_state,
                  "value": f"{inet_vals[-1]:.0f} ms" if inet_vals[-1] is not None else "no reply"})
    links.append({"key": "dns", "label": "DNS", "state": dns_state, "value": ""})

    if status == "waking":
        return {"status": status, "level": "warn", "headline": "Reconnecting after sleep…",
                "detail": "This device just woke up and is reconnecting. This is not counted as an outage.",
                "links": links}
    if status != "up":
        ev = {"kind": "outage", "cause": status, "iface_type": iface, "start": mon.down_start, "end": time.time()}
        what, todo = explanation(ev)
        return {"status": status, "level": "bad", "headline": title(ev), "detail": what, "todo": todo,
                "links": links}
    if mon.dns_event:
        return {"status": "dns", "level": "bad", "headline": title(mon.dns_event),
                "detail": explanation(mon.dns_event)[0], "links": links}
    if mon.degr:
        ev = list(mon.degr.values())[-1]
        what, todo = explanation(ev)
        return {"status": "degraded", "level": "warn", "headline": title(ev), "detail": what, "todo": todo,
                "links": links}
    # Use the same 5-minute window and score as the Connection status tile, so the banner never says
    # "everything is working" while the tile next to it says Degraded.
    st = window_stats([t for t in ticks if t[0] >= last[0] - 300], tg)
    h = health(st, "ok")
    if st.get("med") is not None and h.get("label") in ("Degraded", "Poor"):
        issues = []
        if (st.get("loss") or 0) >= 1:
            issues.append(f"{st['loss']:.1f}% of test messages were lost")
        if (st.get("jitter") or 0) > 10:
            issues.append(f"the ping is jumping around by {st['jitter']:.0f} ms")
        if st["med"] > 40:
            issues.append(f"the ping is high ({st['med']:.0f} ms)")
        if st.get("down_s"):
            issues.append(f"it dropped for {fmt_dur(st['down_s'])}")
        detail = ("The internet works, but in the last 5 minutes " + (" and ".join(issues) or "it was unstable")
                  + ". Calls and games may stutter.")
        return {"status": "up", "level": "warn", "headline": "Connected, but unstable", "detail": detail,
                "links": links}
    msg = "Everything is working normally."
    if st.get("med") is not None:
        msg = (f"Everything is working. Internet ping {st['med']:.0f} ms, "
               f"{st.get('loss') or 0:.1f}% loss in the last 5 minutes.")
    return {"status": "up", "level": "ok", "headline": "Connected", "detail": msg, "links": links}


def health(stats, level):
    """One 0-100 score and a word for the last few minutes (the Live tab's status tile)."""
    if not stats or not stats.get("samples"):
        return {"score": None, "label": "Waiting", "level": "idle"}
    up = 1 - stats.get("down_s", 0) / stats["samples"]
    score = 100.0
    score -= min(60, (1 - up) * 300)
    score -= min(20, (stats.get("loss") or 0) * 6)
    med = stats.get("med") or 0
    score -= 0 if med <= 40 else min(15, (med - 40) / 6)
    j = stats.get("jitter") or 0
    score -= 0 if j <= 10 else min(15, (j - 10) / 2)
    score = max(0, round(score))
    if level == "bad":
        return {"score": min(score, 40), "label": "Down", "level": "poor"}
    if score >= 90 and level != "warn":
        return {"score": score, "label": "Healthy", "level": "good"}
    if score >= 70:
        return {"score": score, "label": "Degraded", "level": "fair"}
    return {"score": score, "label": "Poor", "level": "poor"}
