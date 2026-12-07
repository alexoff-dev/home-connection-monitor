# Home Connection Monitor

Find out **why** your internet drops, explained in plain language.

Most connection monitors tell you *that* the internet went down. This one tests every link of the chain (your device's Wi-Fi or cable, your router, your provider's network, the wider internet and DNS) once per second. When something breaks, the first link that failed is the cause, and the report says it in words anyone can follow:

> **Lost contact with the router over Wi-Fi** · 7 seconds
> This device was still connected to Wi-Fi but could not reach your router. If a wired device (like the Raspberry Pi) stayed online at the same time, it was definitely the Wi-Fi.
> **What to do:** restart the router and change the Wi-Fi channel if it happens often.

> **Your internet provider was down** · 2 min
> Your home network was fine (your router answered the whole time), but nothing on the internet could be reached. Nothing in your home caused this. Send this report to your provider.

It runs on **Raspberry Pi, Linux, macOS and Windows**, needs only Python 3.8 or newer (no extra packages), and serves a dashboard you can open from **any phone or computer on your home network**, including an iPhone.

## What it measures

| Measurement | Why it matters |
| --- | --- |
| Ping to your router, your provider's first router and 3 internet servers (Cloudflare, Google, Quad9), every second | Pinpoints *where* a drop starts: Wi-Fi, router, modem, provider or beyond |
| Packet loss and jitter | Choppy video calls and laggy games |
| DNS lookup time and failures (your DNS vs Cloudflare 1.1.1.1) | "Connected but websites won't load" |
| Web page load timing (connect, secure handshake, server response) | What browsing actually feels like |
| Wi-Fi signal (RSSI), noise, band, channel, link speed, access point | Weak signal, crowded channels, mesh roaming drops |
| Download / upload speed test + bufferbloat grade (A+ to F) | Whether you get what you pay for, and lag when the line is busy |
| Public IP changes | Router reconnects to the provider |
| Device sleep | Gaps while your laptop sleeps are labelled, not counted as outages |

Each session's report gives a grade, a plain summary, ratings for **video calls, gaming, streaming and browsing**, every incident with its cause and what to do, Wi-Fi findings and all the key numbers. You can download it as a single HTML file (easy to email to your provider), print it to PDF, or export the raw data as CSV.

## Quick start

1. Install Python 3 if you don't have it ([python.org](https://www.python.org/downloads/); it's already on Raspberry Pi OS, most Linux and recent macOS).
2. Download this repository: green **Code** button → **Download ZIP**, then unzip. Or `git clone https://github.com/alexoff-dev/home-connection-monitor`.
3. Start it:
   - **Windows:** double-click `start-windows.bat`
   - **macOS:** double-click `start-mac.command` (first time: right-click → Open). It keeps your Mac awake while running.
   - **Linux:** `./start-linux.sh`
4. Your browser opens <http://localhost:8765>. Type a session name and press **Start monitoring**. Press **Stop and see report** when you're done.

Want to see it in action first? Run `python3 -m netmon --demo` for a simulated network that plays every kind of problem in a 6-minute loop.

## Raspberry Pi: 24/7 monitoring

A Pi on an **Ethernet cable** next to the router is the best reference point: it never sleeps, and because it isn't on Wi-Fi, comparing it with a laptop on Wi-Fi tells you instantly whether a problem is the Wi-Fi or the line.

```bash
git clone https://github.com/alexoff-dev/home-connection-monitor
cd home-connection-monitor
bash deploy/install-pi.sh
```

This installs it as a service that starts at boot and runs a session continuously. Then open `http://raspberrypi.local:8765` (or the address the installer prints) from your phone or PC.

## Using it from your iPhone

The iPhone controls the monitor; the monitor itself runs on the Pi (or a PC). With your phone on the same Wi-Fi:

1. Open Safari and go to `http://raspberrypi.local:8765` (or `http://<pi-ip-address>:8765`).
2. Tap **Share → Add to Home Screen** for an app icon.
3. Start/stop sessions, run speed tests, check Wi-Fi diagnostics and read reports from there.

## Compare Wi-Fi and Ethernet (find the real cause)

The most reliable way to tell a Wi-Fi problem from a provider problem is to watch both at the same time:

1. Start a session on the **Raspberry Pi on a cable** and on your **PC on Wi-Fi** at about the same time. Sessions are named automatically after the device and the connection, e.g. `raspberrypi · Ethernet · 30 Nov 18:50` or `DESKTOP · Wi-Fi HomeNet · 30 Nov 18:50`.
2. Stop both. On the Pi, open the report and tap **Download for comparison**. The file is named after the device and connection, e.g. `raspberrypi_Ethernet_2026-11-30_1850.netmon.json`.
3. On the PC, open the **Compare** tab, upload that file, pick the two sessions and press **Compare**. (It works the other way round too.)

The comparison lines up both sessions second by second:

| What happened | Verdict |
| --- | --- |
| Only the Wi-Fi device dropped, the cable stayed online | **Wi-Fi problem** (the line and router were fine) |
| Both dropped together and the router kept answering | **Provider problem** (nothing in your home) |
| Both lost the router at the same moment | **Router problem** (froze or rebooted) |
| Neither dropped, but Wi-Fi had more delay or loss | Wi-Fi quality issue (channel, signal, interference) |

You get a headline ("Your Wi-Fi is the main problem: 5 of 6 drops happened only on Wi-Fi"), side-by-side numbers, a combined chart, and every drop listed with who saw it. Download it as a single HTML file to keep or send to your provider.

## Live tab: time windows and grouped incidents

Pick how far back the Live tab looks: **5, 15 or 30 minutes, 1, 3, 6 or 24 hours, or the whole session**. The status, incident counts, ping, jitter, packet loss, uptime, the ping chart and the incidents list all follow the window, with a one-line summary such as "Last 1 hour: 2 outages (11 seconds offline). Online 99.69% of the time". The banner at the top always shows the situation right now.

Incidents are **grouped by where the problem was** (Wi-Fi / this device, router / home network, provider, phone hotspot), and repeats of the same problem are folded into one line ("Lost contact with the router over Wi-Fi ×9, 36 s in total") that opens to show every time. Buttons filter by place as well as by kind.

## Phone hotspot

If you sometimes move a laptop to your phone's hotspot, the monitor notices (iPhone hotspots always use the 172.20.10.x address range, and phone names are recognised too), starts testing the new route, and labels everything that happens there as **phone hotspot**: a drop becomes "Your phone's mobile data connection dropped", not "Your internet provider was down". Reports show a **Networks used** table with each network's uptime, outages, Wi-Fi drops, ping and loss side by side, and a per-access-point table that exposes a badly placed mesh unit or extender. Older sessions are split the same way from what they saved.

## Help on every number

Every number in the dashboard and reports has an **ⓘ** button: what it is, how to read it, benchmark ranges (good / OK / poor) and typical values for fibre, cable, DSL, 4G and Wi-Fi. The coloured bar under each number shows where your result falls.

## Options

```
python3 -m netmon [options]
  --port 8765            dashboard port
  --host 127.0.0.1       only allow this computer (default: whole home network)
  --token SECRET         require ?token=SECRET in the dashboard link
  --start "Name"         start a session immediately
  --duration 2h          with --start: stop automatically (90s, 30m, 2h, 1d)
  --list                 list sessions
  --report ID            print a session's report in the terminal
  --no-isp-lookup        don't look up your provider's name (ipinfo.io)
  --demo                 simulated network for trying it out
```

Data is stored in `~/.netmon/netmon.db` (Windows: `%APPDATA%\netmon`). Settings in the dashboard let you schedule automatic speed tests and enter your plan's speed so the report can compare.

## How the diagnosis works

Every second, all targets are tested in parallel. An outage starts after 3 seconds with no internet server answering and ends after 2 good seconds; 1–2 second drops are recorded as "hiccups". The cause is the failing link closest to you:

| What the tool sees | Verdict |
| --- | --- |
| Wi-Fi disconnected, cable unplugged or no IP address | This device lost its network connection |
| Connected, but the router doesn't answer | Router (or the Wi-Fi link to it) stopped responding |
| Router answers, modem doesn't | Modem / provider box problem |
| Router answers, provider's first router doesn't | Your internet provider was down |
| Provider's router answers, internet doesn't | Problem inside the provider's network |
| Everything answers but name lookups fail | DNS problem |
| Ping to router rises with internet ping | Congestion or interference inside your home |
| Access point changed around a drop | Mesh/extender roaming caused it |

If your router blocks ping, the tool falls back to a TCP test on its web/DNS port. If nothing works for the router, the report says so and suggests running a second device for comparison.

## Privacy

Everything stays on your device. The only outside services contacted are the test targets (Cloudflare, Google, Quad9 DNS/ping), Cloudflare's speed test (only when you run one) and a one-time lookup of your provider's name at ipinfo.io (turn off with `--no-isp-lookup`). The dashboard has no login by default, so anyone on your home network can open it; use `--token` if that matters to you, and don't expose port 8765 to the internet.

## Development

```bash
python3 -m unittest discover tests    # parser and diagnosis tests
python3 -m netmon --demo              # simulated network
```

License: MIT.
