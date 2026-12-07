/* Shared rendering: a tiny canvas chart and the session report. Used by the dashboard and the exported report. */
(function () {
  'use strict';
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#888'; }
  function pad(n) { return n < 10 ? '0' + n : '' + n; }
  function hhmm(ts, sec) { const d = new Date(ts * 1000); return pad(d.getHours()) + ':' + pad(d.getMinutes()) + (sec ? ':' + pad(d.getSeconds()) : ''); }
  function dt(ts) { const d = new Date(ts * 1000); return d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' }) + ' ' + hhmm(ts, true); }
  function dur(s) {
    s = Math.round(s || 0);
    if (s < 60) return s + ' s';
    const m = Math.floor(s / 60), r = s % 60;
    if (m < 60) return m + ' min' + (r && m < 10 ? ' ' + r + ' s' : '');
    const h = Math.floor(m / 60), mm = m % 60;
    if (h < 24) return h + ' h' + (mm ? ' ' + mm + ' min' : '');
    return Math.floor(h / 24) + ' d ' + (h % 24) + ' h';
  }
  function niceMax(v) {
    if (!(v > 0)) return 10;
    const p = Math.pow(10, Math.floor(Math.log10(v))), n = v / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p;
  }


  /* ------------------------------------------------------------------ explanations and benchmarks */
  // zones: [goodLimit, okLimit, scaleMin, scaleMax]; dir 'low' = lower is better.
  const G = {
    status: { t: 'Connection status', what: 'One overall verdict for the last 5 minutes, combining whether the internet was reachable, how fast it responded and how stable it was.', read: 'Healthy = everything fine. Degraded = it works but is slow, unstable or losing data. Down = no internet right now. The score (0–100) drops with outages, packet loss, high ping and jitter.', dir: 'high', zones: [90, 70, 0, 100], unit: '/100', bench: [['Healthy', '90–100'], ['Degraded', '70–89'], ['Poor', 'below 70']] },
    ping: { t: 'Ping (latency)', what: 'The time a tiny message takes to travel to a big internet server and back, in milliseconds (ms). It is how "snappy" the connection feels, separate from its speed.', read: 'Lower is better. Under 40 ms feels instant. Above 100 ms, websites feel sluggish and games lag.', dir: 'low', zones: [40, 100, 0, 200], unit: 'ms', bench: [['Excellent', 'under 20 ms'], ['Good', '20–40 ms'], ['OK', '40–100 ms'], ['Poor', 'over 100 ms']], typical: 'Fibre 3–15 ms · Cable 10–25 ms · DSL 15–40 ms · 4G/5G 25–60 ms · Satellite (Starlink) 25–60 ms · Old satellite 600 ms+' },
    p95: { t: 'Ping spikes (95th percentile)', what: 'Ping in the slowest 5% of moments. While the median shows a typical moment, this shows how bad the worst moments get.', read: 'Lower is better. If this is much higher than the normal ping, the connection has lag spikes (often from busy Wi-Fi or bufferbloat).', dir: 'low', zones: [80, 200, 0, 400], unit: 'ms', bench: [['Good', 'under 80 ms'], ['OK', '80–200 ms'], ['Poor', 'over 200 ms']] },
    jitter: { t: 'Jitter', what: 'How much the ping jumps around from one second to the next. If ping goes 15, 16, 15 ms, jitter is low. If it goes 15, 80, 20, 120 ms, jitter is high.', read: 'Lower is better. Video calls and games need a steady rhythm: under 10 ms is great, over 30 ms makes voices robotic and video freeze.', dir: 'low', zones: [10, 30, 0, 60], unit: 'ms', bench: [['Excellent', 'under 5 ms'], ['Good', '5–10 ms'], ['OK', '10–30 ms'], ['Poor', 'over 30 ms']], typical: 'Wired 0–3 ms · Good Wi-Fi 1–5 ms · Busy Wi-Fi 10–40 ms · Mobile 5–20 ms' },
    loss: { t: 'Packet loss', what: 'The share of test messages that never came back. Data travels in small packets; lost ones must be re-sent, which causes stutters.', read: 'Lower is better. 0% is normal. Even 1–2% hurts calls and games. Loss during full outages is not counted here; outages are listed separately.', dir: 'low', zones: [0.5, 2, 0, 5], unit: '%', bench: [['Good', 'under 0.5%'], ['OK', '0.5–2%'], ['Poor', 'over 2%']] },
    router_ping: { t: 'Router ping', what: 'Ping from this device to your own router only. It measures your home network (the Wi-Fi or cable), not the internet.', read: 'Lower is better. On a cable it should be about 1 ms, on good Wi-Fi under 5–10 ms. If it is high, the slowness is inside your home.', dir: 'low', zones: [10, 25, 0, 50], unit: 'ms', bench: [['Cable', 'under 2 ms'], ['Good Wi-Fi', '2–10 ms'], ['Struggling Wi-Fi', '10–25 ms'], ['Poor', 'over 25 ms']] },
    router_loss: { t: 'Router packet loss', what: 'Messages lost between this device and your router.', read: 'Should be 0%. Loss here means the Wi-Fi link (or cable) is dropping data, so the problem is in your home, not at the provider.', dir: 'low', zones: [0.5, 2, 0, 5], unit: '%', bench: [['Good', 'under 0.5%'], ['OK', '0.5–2%'], ['Poor', 'over 2%']] },
    dns: { t: 'DNS lookup time', what: 'Before opening a website, your device asks a DNS server to turn its name (google.com) into an address. This is how long that takes.', read: 'Lower is better. Under 50 ms is good. Slow or failing DNS makes every new website slow to start, even if the connection is fast.', dir: 'low', zones: [50, 150, 0, 300], unit: 'ms', bench: [['Good', 'under 50 ms'], ['OK', '50–150 ms'], ['Poor', 'over 150 ms']], typical: 'Cloudflare 1.1.1.1 and Google 8.8.8.8: 5–30 ms in most of Europe' },
    wifi_signal: { t: 'Wi-Fi signal (RSSI)', what: 'Strength of the router’s radio signal at this device, in dBm. The numbers are negative: -50 is stronger than -70.', read: 'Closer to 0 is better. Above -60 is great, -60 to -70 is fine, below -70 causes slow speeds and drops, below -80 is barely usable.', dir: 'high', zones: [-60, -70, -95, -30], unit: 'dBm', bench: [['Excellent', '-30 to -55'], ['Good', '-55 to -65'], ['OK', '-65 to -70'], ['Weak', '-70 to -80'], ['Unusable', 'below -80']] },
    uptime: { t: 'Uptime', what: 'The share of monitored time when the internet worked. Time while this device was asleep is not counted.', read: 'Higher is better. 99.9% still means 1.4 minutes offline per day. A healthy home line is 99.95–100%.', dir: 'high', zones: [99.9, 99, 95, 100], unit: '%', bench: [['Excellent', '99.95–100%'], ['Good', '99.9%'], ['OK', '99–99.9%'], ['Poor', 'below 99% (15+ min/day)']] },
    mos: { t: 'Call quality (MOS)', what: 'An estimate of voice and video call quality on the standard 1-to-5 scale used by phone companies, calculated from ping, jitter and packet loss.', read: '4.0 or more is good (like a normal phone call). 3.6–4.0 is acceptable. Below 3.6 people will notice robotic sound or freezes.', dir: 'high', zones: [4.0, 3.6, 1, 4.5], unit: '/5', bench: [['Excellent', '4.3–4.5'], ['Good', '4.0–4.3'], ['OK', '3.6–4.0'], ['Poor', 'below 3.6']] },
    download: { t: 'Download speed', what: 'How much data per second you can receive, in megabits per second (Mbps). It decides how fast big files download and how many streams can play at once.', read: 'Higher is better. One 4K stream needs about 25 Mbps; a household with several people streaming and gaming is comfortable with 100+ Mbps. Compare it with the speed in your contract.', dir: 'high', zones: [100, 25, 0, 1000], unit: 'Mbps', bench: [['Very fast', '300+ Mbps'], ['Fast', '100–300 Mbps'], ['OK', '25–100 Mbps'], ['Slow', 'under 25 Mbps']], typical: 'Fibre 100–1000 Mbps · Cable 50–500 · DSL 10–100 · 4G 20–100 · Wi-Fi 5 near the router 300–600' },
    upload: { t: 'Upload speed', what: 'How much data per second you can send. It matters for video calls, sending files, cloud backup and streaming yourself.', read: 'Higher is better. 10 Mbps is enough for HD video calls; 50+ Mbps makes backups and big uploads quick.', dir: 'high', zones: [20, 5, 0, 500], unit: 'Mbps', bench: [['Fast', '50+ Mbps'], ['Good', '20–50 Mbps'], ['OK', '5–20 Mbps'], ['Slow', 'under 5 Mbps']] },
    bufferbloat: { t: 'Bufferbloat', what: 'How much the ping rises while the line is fully used (during the speed test). Many routers queue up too much data when busy, so everything else waits in line.', read: 'Lower is better. Grade A means calls and games stay smooth even when someone downloads. Grade C or worse: turn on SQM / Smart Queue / QoS in your router.', dir: 'low', zones: [30, 60, 0, 300], unit: 'ms', bench: [['A+', 'under 5 ms extra'], ['A', '5–30 ms'], ['B', '30–60 ms'], ['C', '60–200 ms'], ['D', '200–400 ms'], ['F', 'over 400 ms']] },
    outage: { t: 'Outage', what: 'A period of 3 seconds or more when none of the three internet servers answered.', read: 'The tool also checks which link failed first: this device, the Wi-Fi, the router, or the provider. That is the cause shown.' },
    blip: { t: 'Brief hiccup', what: 'A 1–2 second moment with no internet. Too short to call an outage, but you may notice it as a freeze in a call or game.', read: 'A few per day is normal. Many per hour usually means Wi-Fi interference or a weak signal.' },
    chain: { t: 'The connection chain', what: 'Your internet travels through a chain: this device, the Wi-Fi or cable, your router, your provider (A1), the internet, and DNS which finds websites. The tool tests every link every second.', read: 'Green = working, orange = struggling, red = failing. When something breaks, the first red link from the left is where the problem is.' },
    link_speed: { t: 'Wi-Fi link speed', what: 'The speed the Wi-Fi radio negotiated with the router. It depends on signal strength, band and Wi-Fi standard.', read: 'Higher is better. Your real internet speed is usually 50–70% of this at most. If it is far below your internet plan, the Wi-Fi is the bottleneck.', dir: 'high', zones: [300, 100, 0, 1200], unit: 'Mbps', bench: [['Great', '500+ Mbps'], ['Good', '300–500'], ['OK', '100–300'], ['Slow', 'under 100']] },
    band: { t: 'Wi-Fi band', what: 'The radio frequency used. 2.4 GHz reaches further through walls but is slower and crowded. 5 GHz and 6 GHz are much faster at shorter range.', read: 'Use 5 or 6 GHz when you are within a room or two of the router.' },
    snr: { t: 'Noise and SNR', what: 'Noise is background radio interference. SNR (signal-to-noise ratio) is the gap between the signal and that noise.', read: 'Higher SNR is better: over 25 dB is good, under 15 dB is poor.', dir: 'high', zones: [25, 15, 0, 50], unit: 'dB' },
    access_point: { t: 'Access point (BSSID)', what: 'The unique ID of the router or mesh unit your device is connected to.', read: 'If it keeps changing, your device is switching between access points (roaming), which can cause short drops.' },
    web: { t: 'Web page load test', what: 'Every 30 seconds the tool opens a small test page and times each step: connect, secure handshake and server response.', read: 'Under 200 ms in total is good. Failures while ping works point to DNS, a firewall or provider problems.' },
    grade: { t: 'Session grade', what: 'An overall school-style grade for the session (A best, F worst), based on outages, packet loss, ping, jitter, DNS and Wi-Fi signal.', read: 'A or B: a good connection. C: noticeable problems. D or F: serious problems; read the findings for the cause.' },
    window: { t: 'Time window', what: 'Choose how far back the Live tab looks: the last 5, 15 or 30 minutes, the last 1, 3, 6 or 24 hours, or the whole session.', read: 'The connection status, incidents, ping, jitter, packet loss, router ping, uptime, the ping chart and the incidents list all follow the window you pick. The big banner at the top always shows what is happening right now. An incident that started before the window but was still going on inside it is included.' },
    compare: { t: 'Second-by-second comparison', what: 'Both devices recorded every second. Each second is put in one bucket: both online, only one down, or both down.', read: '"Only Wi-Fi down" means the line and router were fine, so it is a Wi-Fi problem. "Both down" means the shared router or the provider.' },
  };
  const KEY_BY_NAME = { 'Uptime': 'uptime', 'Internet ping (median)': 'ping', 'Internet ping': 'ping', 'Ping spikes (95th percentile)': 'p95', 'Jitter': 'jitter', 'Packet loss': 'loss', 'Router ping': 'router_ping', 'Router packet loss': 'router_loss', 'DNS lookup time': 'dns', 'DNS lookup': 'dns', 'Wi-Fi signal (median)': 'wifi_signal', 'Wi-Fi signal': 'wifi_signal', 'Call quality (MOS)': 'mos', 'Download speed': 'download', 'Upload speed': 'upload', 'Bufferbloat': 'bufferbloat', 'Connection status': 'status' };

  function ib(key) { return G[key] ? `<button type="button" class="ib" data-g="${key}" aria-label="What is ${esc(G[key].t)}?">i</button>` : ''; }

  function verdictOf(key, v) {
    const g = G[key];
    if (!g || !g.zones || v == null || isNaN(v)) return '';
    const [a, b] = g.zones;
    return g.dir === 'low' ? (v <= a ? 'good' : v <= b ? 'fair' : 'poor') : (v >= a ? 'good' : v >= b ? 'fair' : 'poor');
  }

  /* A small benchmark scale: green / amber / red zones with a marker at the value. */
  function benchBar(key, v) {
    const g = G[key];
    if (!g || !g.zones || v == null || isNaN(v)) return '';
    const [a, b, lo, hi] = g.zones;
    const pos = x => Math.max(0, Math.min(100, (x - lo) / (hi - lo) * 100));
    let zones;
    if (g.dir === 'low') zones = [[0, pos(a), 'var(--ok)'], [pos(a), pos(b), 'var(--warn)'], [pos(b), 100, 'var(--bad)']];
    else zones = [[0, pos(b), 'var(--bad)'], [pos(b), pos(a), 'var(--warn)'], [pos(a), 100, 'var(--ok)']];
    return `<div class="bench" title="Benchmark: green = good, amber = OK, red = poor">${zones.map(z => `<span style="left:${z[0]}%;width:${z[1] - z[0]}%;background:${z[2]}"></span>`).join('')}<i style="left:${pos(v)}%"></i></div>`;
  }

  function openInfo(key, value) {
    const g = G[key];
    if (!g) return;
    let dlg = document.getElementById('nm-info');
    if (!dlg) {
      dlg = document.createElement('div'); dlg.id = 'nm-info'; dlg.className = 'nm-modal';
      dlg.addEventListener('click', e => { if (e.target === dlg || e.target.closest('.nm-close')) dlg.classList.remove('open'); });
      document.addEventListener('keydown', e => { if (e.key === 'Escape') dlg.classList.remove('open'); });
      document.body.appendChild(dlg);
    }
    const vtxt = value != null && value !== '' ? `<p class="yours">Your value: <b>${esc(value)}${g.unit && !String(value).includes(g.unit) ? ' ' + esc(g.unit) : ''}</b> ${verdictOf(key, +value) ? '<span class="pill ' + verdictOf(key, +value) + '">' + ({ good: 'good', fair: 'OK', poor: 'poor' }[verdictOf(key, +value)]) + '</span>' : ''}</p>${benchBar(key, +value)}` : '';
    dlg.innerHTML = `<div class="nm-box" role="dialog" aria-modal="true"><button class="nm-close" aria-label="Close">×</button>
      <h2>${esc(g.t)}</h2><p><b>What it is.</b> ${esc(g.what)}</p><p><b>How to read it.</b> ${esc(g.read)}</p>${vtxt}
      ${g.bench ? `<h3>Benchmarks</h3><table class="list">${g.bench.map(r => `<tr><td>${esc(r[0])}</td><td class="num">${esc(r[1])}</td></tr>`).join('')}</table>` : ''}
      ${g.typical ? `<p class="muted small" style="margin-top:10px"><b>Typical values:</b> ${esc(g.typical)}</p>` : ''}</div>`;
    dlg.classList.add('open');
  }
  document.addEventListener('click', e => { const b = e.target.closest('.ib'); if (b) { e.preventDefault(); e.stopPropagation(); openInfo(b.dataset.g, b.dataset.v); } });

  /* chart(canvas, {series:[{data:[[t,y]], color, label, width}], bands:[[t0,t1,color]], unit, min, max, yInvert}) */
  function chart(canvas, o) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 600, h = canvas.clientHeight || 190;
    canvas.width = w * dpr; canvas.height = h * dpr;
    const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
    const R = 10, T = 8, B = 22, ph = h - T - B;
    let L = 44, pw = w - L - R;
    let xs = [], ys = [];
    o.series.forEach(s => s.data.forEach(p => { xs.push(p[0]); if (p[1] != null) ys.push(p[1]); }));
    (o.bands || []).forEach(b => { xs.push(b[0]); xs.push(b[1]); });
    g.font = '11px -apple-system, Segoe UI, Roboto, sans-serif';
    g.fillStyle = css('--muted');
    if (!xs.length) { g.fillText('Waiting for data…', L + 8, T + ph / 2); return; }
    const x0 = o.x0 != null ? o.x0 : Math.min.apply(null, xs), x1 = o.x1 != null ? o.x1 : Math.max.apply(null, xs);
    let ymin = o.min != null ? o.min : 0, ymax = o.max != null ? o.max : niceMax(Math.max.apply(null, ys.concat([1])) * 1.1);
    if (o.max == null && ys.length) { const sorted = ys.slice().sort((a, b) => a - b); const p98 = sorted[Math.floor(sorted.length * 0.98)]; ymax = niceMax(Math.max(p98 * 1.25, 5)); }
    // tick labels; widen the left margin when they need it (e.g. "-30 dBm") so nothing is clipped
    const ticks = [];
    for (let i = 0; i <= 4; i++) { const v = ymin + (ymax - ymin) * i / 4; ticks.push([v, (Math.abs(v) >= 100 ? Math.round(v) : +v.toFixed(1)) + (i === 4 && o.unit ? ' ' + o.unit : '')]); }
    L = Math.max(44, Math.ceil(Math.max.apply(null, ticks.map(t => g.measureText(t[1]).width))) + 10); pw = w - L - R;
    const X = t => L + (x1 > x0 ? (t - x0) / (x1 - x0) * pw : pw);
    const Y = v => T + ph - (Math.min(Math.max(v, ymin), ymax) - ymin) / (ymax - ymin) * ph;
    (o.bands || []).forEach(b => { g.fillStyle = b[2]; g.fillRect(X(b[0]), T, Math.max(2, X(b[1]) - X(b[0])), ph); });
    g.strokeStyle = css('--grid'); g.lineWidth = 1; g.fillStyle = css('--muted'); g.textAlign = 'right'; g.textBaseline = 'middle';
    ticks.forEach(([v, label]) => {
      const y = Math.round(Y(v)) + 0.5;
      g.beginPath(); g.moveTo(L, y); g.lineTo(w - R, y); g.stroke();
      g.fillText(label, L - 6, y);
    });
    g.textAlign = 'center'; g.textBaseline = 'top';
    // time labels: seconds on short windows and always on the last label (the exact end); first and last
    // labels are aligned to the plot edges so they are never cut off
    const span = x1 - x0, secs = span <= 3600, n = Math.max(2, Math.floor(pw / (secs ? 100 : 80)));
    for (let i = 0; i <= n; i++) {
      const t = x0 + span * i / n;
      const label = span > 86400 * 2 ? new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) : hhmm(t, secs || i === n);
      g.textAlign = i === 0 ? 'left' : i === n ? 'right' : 'center';
      g.fillText(label, i === 0 ? L : i === n ? w - R : X(t), T + ph + 6);
    }
    o.series.forEach(s => {
      g.strokeStyle = s.color; g.lineWidth = s.width || 1.6; g.lineJoin = 'round'; g.beginPath();
      let pen = false, prevT = null;
      // break the line only on real holes: never closer than 3x the typical spacing of the (possibly thinned) data
      const pts = s.data.filter(p => p[1] != null), step = pts.length > 1 ? (pts[pts.length - 1][0] - pts[0][0]) / (pts.length - 1) : 0;
      const gap = Math.max(s.gap || (span / 120), step * 3);
      s.data.forEach(p => {
        if (p[1] == null || (prevT != null && p[0] - prevT > gap)) { pen = false; }
        if (p[1] != null) { const x = X(p[0]), y = Y(p[1]); if (pen) g.lineTo(x, y); else g.moveTo(x, y); pen = true; }
        prevT = p[0];
      });
      g.stroke();
    });
  }

  function legend(items) { return '<div class="legend">' + items.map(i => `<span><i style="background:${i[1]}"></i>${esc(i[0])}</span>`).join('') + '</div>'; }

  function eventItem(e) {
    const when = e.kind === 'roam' || e.kind === 'channel_change' || e.kind === 'ip_change' || e.kind === 'network_change' || e.kind === 'speedtest'
      ? dt(e.start) : dt(e.start) + ' · ' + (e.ongoing ? '<span class="pill live">ongoing ' + dur(e.duration) + '</span>' : dur(e.duration));
    const tag = e.net_kind === 'hotspot' && e.area !== 'other' ? ' <span class="pill net">phone hotspot</span>' : '';
    return `<li class="${esc(e.severity)}"><span class="sev"></span><div><div class="t">${esc(e.title)}${tag}</div>
      <div class="meta">${when}</div>${e.what ? `<div class="what">${esc(e.what)}</div>` : ''}
      ${e.todo ? `<div class="todo"><b>What to do:</b> ${esc(e.todo)}</div>` : ''}</div></li>`;
  }

  const AREA = {
    device: ['Wi-Fi / this device', 'Between this device and your router: the Wi-Fi link, its signal, or this computer\'s network adapter.'],
    home: ['Router / home network', 'Your router, modem or home network itself.'],
    provider: ['Provider', 'Your router was fine; the problem was at your internet provider or beyond.'],
    hotspot: ['Phone hotspot', 'While this device used your phone\'s mobile data. Not your home internet.'],
    other: ['Notes', 'Harmless events: brief changes, sleep, speed tests, network switches.'],
  };
  const AREA_ORDER = ['device', 'home', 'provider', 'hotspot', 'other'];

  /* Incidents grouped by where the problem was, with repeats of the same problem folded into one entry.
     `open` is a Set of group keys the reader expanded, so a refresh doesn't fold them back. */
  function groupedEvents(evs, open) {
    open = open || new Set();
    const byArea = {};
    evs.forEach(e => { (byArea[e.area || 'other'] = byArea[e.area || 'other'] || []).push(e); });
    return AREA_ORDER.filter(a => byArea[a]).map(a => {
      const list = byArea[a], groups = new Map();
      list.forEach(e => { const k = a + '|' + e.title; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(e); });
      const offline = list.filter(e => e.kind === 'outage').reduce((s, e) => s + (e.duration || 0), 0);
      const items = Array.from(groups.entries()).map(([k, g]) => {
        if (g.length === 1) return eventItem(g[0]);
        const e = g[0], total = g.reduce((s, x) => s + (x.duration || 0), 0), live = g.some(x => x.ongoing);
        const timed = !['roam', 'channel_change', 'ip_change', 'network_change', 'speedtest'].includes(e.kind);
        return `<li class="${esc(e.severity)} grp"><span class="sev"></span><div><div class="t">${esc(e.title)} <span class="pill">×${g.length}</span>${live ? ' <span class="pill live">ongoing</span>' : ''}</div>
          <div class="meta">latest ${dt(e.start)}${timed ? ' · ' + dur(total) + ' in total' : ''} · first ${dt(g[g.length - 1].start)}</div>
          ${e.what ? `<div class="what">${esc(e.what)}</div>` : ''}${e.todo ? `<div class="todo"><b>What to do:</b> ${esc(e.todo)}</div>` : ''}
          <details data-k="${esc(k)}"${open.has(k) ? ' open' : ''}><summary class="muted small">Show all ${g.length} times</summary>
          <ul class="times">${g.map(x => `<li>${dt(x.start)}${timed ? ' · ' + (x.ongoing ? 'ongoing ' : '') + dur(x.duration) : ''}</li>`).join('')}</ul></details></div></li>`;
      }).join('');
      return `<li class="area-head" title="${esc(AREA[a][1])}"><b>${esc(AREA[a][0])}</b> <span class="muted small">${list.length} item(s)${offline ? ' · ' + dur(offline) + ' offline' : ''} · ${esc(AREA[a][1])}</span></li>` + items;
    }).join('');
  }

  function kpiTile(k) {
    const v = k.value == null ? '–' : k.value;
    const key = k.key || KEY_BY_NAME[k.name];
    const btn = key && G[key] ? `<button type="button" class="ib" data-g="${key}" data-v="${k.value == null ? '' : esc(k.value)}" aria-label="Explain">i</button>` : '';
    return `<div class="kpi ${esc(k.verdict || '')}"><div class="name">${esc(k.name)}${btn}</div><div class="value">${esc(v)}<small>${k.value == null ? '' : esc(k.unit)}</small></div>${key ? benchBar(key, k.value) : ''}<div class="help">${esc(k.help)}</div></div>`;
  }

  function usesHtml(list) {
    const word = { good: 'Good', fair: 'Fair', poor: 'Poor' };
    return `<div class="uses">${(list || []).map(u => `<div class="use ${esc(u.rating || '')}"><div>${esc(u.use)}</div><div class="r">${esc(word[u.rating] || 'no data')}</div><div class="muted small">${esc(u.why)}</div></div>`).join('')}</div>`;
  }

  function networksCard(r) {
    const nets = (r.networks || []).filter(x => x.seconds >= 60), aps = r.access_points || [];
    if (nets.length < 2 && aps.length < 2) return '';
    const pctc = (v, g, f) => v == null ? '' : v >= g ? 'good' : v >= f ? 'fair' : 'poor';
    const low = (v, g, f) => v == null ? '' : v <= g ? 'good' : v <= f ? 'fair' : 'poor';
    let h = '<div class="card"><h2>Networks used</h2>';
    if (nets.length > 1) {
      h += `<p class="muted small" style="margin-top:-4px">Each network on its own, so drops on the phone's mobile data are not mixed with your home internet. "Wi-Fi drops" is how many seconds per hour this device could not even reach its router (or phone).</p>
      <div class="tablewrap"><table class="list"><tr><th>Network</th><th>Time</th><th>Uptime</th><th>Outages</th><th>Brief hiccups</th><th>Wi-Fi drops</th><th>Ping</th><th>Loss</th></tr>
      ${nets.map(x => `<tr><td><b>${esc(x.label)}</b>${x.times > 1 ? `<div class="muted small">${x.times} separate times</div>` : ''}</td><td class="num">${dur(x.seconds)}</td>
        <td class="num ${pctc(x.uptime, 99.9, 99)}">${x.uptime}%</td><td class="num">${x.outages} (${dur(x.downtime)})</td><td class="num">${x.blips}</td>
        <td class="num ${low(x.link_drop_s_per_h, 5, 20)}">${x.link_drop_s_per_h ?? '–'} s/h</td><td class="num">${x.med ?? '–'} ms</td><td class="num ${low(x.loss, 0.5, 2)}">${x.loss ?? '–'}%</td></tr>`).join('')}</table></div>`;
    }
    if (aps.length > 1) {
      h += `<h3 style="margin-top:14px">Wi-Fi access points ${ib('access_point')}</h3><p class="muted small" style="margin-top:-2px">Your router and any mesh unit or extender each have their own address. One with many more drops is placed too far away or has a weak signal.</p>
      <div class="tablewrap"><table class="list"><tr><th>Access point</th><th>Time connected</th><th>Signal</th><th>Wi-Fi drops</th></tr>
      ${aps.map(x => `<tr><td><b>${esc(x.bssid)}</b><div class="muted small">${esc(x.ssid || '')} · ${esc(x.band || '')}</div></td><td class="num">${dur(x.seconds)}</td>
        <td class="num ${x.rssi_med == null ? '' : x.rssi_med >= -65 ? 'good' : x.rssi_med >= -70 ? 'fair' : 'poor'}">${x.rssi_med ?? '–'} dBm</td><td class="num ${low(x.link_drop_s_per_h, 5, 20)}">${x.link_drop_s_per_h} s/h</td></tr>`).join('')}</table></div>`;
    }
    return h + '</div>';
  }

  function renderReport(el, r, opts) {
    opts = opts || {};
    const s = r.session, n = r.network || {};
    const crit = r.incidents.filter(e => e.severity === 'critical' || e.severity === 'warning');
    const other = r.incidents.filter(e => !(e.severity === 'critical' || e.severity === 'warning'));
    const wifi = r.wifi;
    let html = `
    <div class="card"><div class="head"><div class="grade ${esc(r.grade)}" title="Session grade">${esc(r.grade)}</div>
      <div><div class="headline">${esc(r.headline)}</div>
      <div class="muted small">${esc(s.name)} · ${esc(s.device)} · ${esc(n.connection || '')}${r.imported ? ' (imported)' : ''} · ${dt(s.started)} → ${s.ended ? dt(s.ended) : 'still running'} · ${dur(s.monitored)} monitored${s.asleep > 60 ? ' (+' + dur(s.asleep) + ' asleep)' : ''}</div></div></div>
      ${opts.standalone ? '' : `<div class="controls noprint" style="margin-top:12px">
        <a class="btn small" href="/api/sessions/${s.id}/export.html">Download report (HTML)</a>
        <a class="btn small" href="/api/sessions/${s.id}/export.json" title="Upload this file on another device to compare">Download for comparison</a>
        <a class="btn small" href="/api/sessions/${s.id}/events.csv">Incidents (CSV)</a>
        <a class="btn small" href="/api/sessions/${s.id}/export.csv">All measurements (CSV)</a>
        <button class="btn small" onclick="window.print()">Print / PDF</button></div>`}
    </div>
    <div class="card"><h2>What's going on</h2><ul class="findings">${r.findings.map(f => `<li class="${f.level}"><b>${esc(f.title)}</b><div>${esc(f.text)}</div>${f.todo ? `<div class="todo">→ ${esc(f.todo)}</div>` : ''}</li>`).join('')}</ul></div>
    ${networksCard(r)}
    <div class="card"><h2>Is it good enough for…</h2>${usesHtml(r.uses)}</div>
    <div class="card"><h2>Key numbers ${ib('grade')}</h2><p class="muted small" style="margin-top:-4px">Tap <span class="ib static">i</span> on any number for what it means. The coloured bar is the benchmark: green good, amber OK, red poor; the marker is your result.</p><div class="grid k">${r.kpis.map(kpiTile).join('')}</div></div>
    <div class="card"><h2>Ping and outages over time ${ib('ping')}</h2><canvas class="chart" id="rc-lat"></canvas>
      ${legend([['Internet ping (median)', css('--s1')], ['Router ping', css('--s2')], ['Outage', css('--bad')]])}
      <h3 style="margin-top:14px">Packet loss ${ib('loss')}</h3><canvas class="chart" id="rc-loss" style="height:120px"></canvas></div>
    <div class="card"><h2>Incidents (${crit.length})</h2>${crit.length ? `<p class="muted small" style="margin-top:-4px">Grouped by where the problem was. Repeats of the same problem are folded into one line; open it to see every time.</p><ul class="events">${groupedEvents(crit)}</ul>` : '<p class="muted">No problems recorded. 🎉</p>'}
      ${other.length ? `<details style="margin-top:8px"><summary class="muted">Other events (${other.length}): brief hiccups, access point switches, sleep…</summary><ul class="events">${other.map(eventItem).join('')}</ul></details>` : ''}</div>`;
    if (wifi) {
      html += `<div class="card"><h2>Wi-Fi</h2><div class="grid two"><dl class="kv">
        <dt>Network</dt><dd>${esc(wifi.ssid || '–')}</dd>
        <dt>Signal ${ib('wifi_signal')}</dt><dd>${wifi.rssi_med != null ? esc(wifi.rssi_med) + ' dBm (' + esc(wifi.signal_words) + '), range ' + esc(wifi.rssi_min) + ' to ' + esc(wifi.rssi_max) : '–'}</dd>
        <dt>Weak signal time</dt><dd>${wifi.weak_pct != null ? esc(wifi.weak_pct) + '%' : '–'}</dd>
        <dt>Link speed ${ib('link_speed')}</dt><dd>${wifi.rate_med ? esc(wifi.rate_med) + ' Mbps (lowest ' + esc(wifi.rate_min) + ')' : '–'}</dd>
        <dt>Band / channel ${ib('band')}</dt><dd>${esc((wifi.bands || []).join(', ') || '–')} / ${esc((wifi.channels || []).join(', ') || '–')}</dd>
        <dt>Standard</dt><dd>${esc(wifi.phy || '–')}</dd>
        <dt>Access points used</dt><dd>${esc(wifi.access_points)} (switched ${esc(wifi.roams)} times)</dd>
        <dt>Disconnects</dt><dd>${esc(wifi.disconnects)}</dd></dl>
        <div><canvas class="chart" id="rc-wifi" style="height:160px"></canvas>${legend([['Signal (dBm)', css('--s1')]])}</div></div></div>`;
    }
    const sp = r.speedtests || [];
    html += `<div class="card"><h2>Speed tests</h2>${sp.length ? `<table class="list"><tr><th>Time</th><th>Download</th><th>Upload</th><th>Ping idle → busy</th><th>Bufferbloat ${ib('bufferbloat')}</th></tr>
      ${sp.map(x => `<tr><td>${dt(x.ts)}</td><td class="num">${x.down_mbps ?? '–'} Mbps</td><td class="num">${x.up_mbps ?? '–'} Mbps</td><td class="num">${x.idle_ms ?? '–'} → ${x.down_loaded_ms ?? '–'} / ${x.up_loaded_ms ?? '–'} ms</td><td><b>${esc(x.grade || '–')}</b></td></tr>`).join('')}</table>`
      : '<p class="muted">No speed test in this session. Run one from the Tools tab, or schedule them in Settings.</p>'}</div>`;
    const d = r.dns || {}, h = r.http || {}, st = r.stats || {};
    html += `<div class="card"><h2>Details</h2><div class="grid two"><dl class="kv">
      <dt>Connection</dt><dd>${esc(n.iface_type === 'wifi' ? 'Wi-Fi' : n.iface_type === 'ethernet' ? 'Ethernet cable' : 'unknown')} ${n.iface_desc ? '(' + esc(n.iface_desc) + ')' : ''}</dd>
      <dt>Provider</dt><dd>${esc(n.isp || '–')} ${n.city ? '· ' + esc(n.city) : ''}</dd>
      <dt>Public IP</dt><dd>${esc(n.public_ip || '–')}</dd>
      <dt>Router</dt><dd>${esc(n.gateway || '–')}${n.gateway_silent ? ' (does not answer ping)' : ''}</dd>
      <dt>This device</dt><dd>${esc(n.local_ip || '–')}</dd>
      <dt>Tested</dt><dd>${Object.values(r.targets || {}).map(t => esc(t.label + ' ' + t.host)).join(', ')}</dd>
      </dl><dl class="kv">
      <dt>Internet ping</dt><dd>min ${st.min ?? '–'} · median ${st.med ?? '–'} · 95% ${st.p95 ?? '–'} ms</dd>
      <dt>Router ping</dt><dd>${st.gw_med ?? '–'} ms, jitter ${st.gw_jitter ?? '–'} ms, loss ${st.gw_loss ?? '–'}%</dd>
      ${st.isp_med !== undefined ? `<dt>Provider router</dt><dd>${st.isp_med ?? '–'} ms, loss ${st.isp_loss ?? '–'}%</dd>` : ''}
      <dt>DNS (${esc((d.servers || []).join(', ') || 'system')})</dt><dd>${d.system_med ?? '–'} ms median, ${d.system_fail_pct ?? '–'}% failed</dd>
      <dt>DNS (Cloudflare 1.1.1.1)</dt><dd>${d.public_med ?? '–'} ms median, ${d.public_fail_pct ?? '–'}% failed</dd>
      <dt>Web page test</dt><dd>${h.total_med ?? '–'} ms median, ${h.failed ?? 0} of ${h.tests ?? 0} failed</dd>
      <dt>Measurement</dt><dd>${esc(r.ping_method || '')}, every second</dd></dl></div>
      <p class="muted small">Report generated ${esc(r.generated_text)} by Home Connection Monitor.</p></div>`;
    el.innerHTML = html;
    const draw = () => {
      const ser = r.series || [];
      const bands = ser.filter(p => p[5] > 0.3).map(p => [p[0], p[0] + Math.max(1, (ser.length > 1 ? ser[1][0] - ser[0][0] : 1)), css('--bad-bg')]);
      const c1 = el.querySelector('#rc-lat');
      if (c1) chart(c1, { unit: 'ms', bands, series: [{ data: ser.map(p => [p[0], p[3]]), color: css('--s2'), width: 1.2 }, { data: ser.map(p => [p[0], p[1]]), color: css('--s1') }] });
      const c2 = el.querySelector('#rc-loss');
      if (c2) chart(c2, { unit: '%', bands, series: [{ data: ser.map(p => [p[0], p[4]]), color: css('--warn') }] });
      const c3 = el.querySelector('#rc-wifi');
      if (c3 && wifi) chart(c3, { unit: 'dBm', min: -90, max: -30, series: [{ data: wifi.series.map(p => [p[0], p[1]]), color: css('--s1'), gap: 60 }] });
    };
    draw();
    if (!el._resizeBound) { el._resizeBound = true; window.addEventListener('resize', () => { if (el.isConnected && el.offsetParent && el._draw) el._draw(); }); }
    el._draw = draw;
  }

  function renderCompare(el, c, opts) {
    opts = opts || {};
    const A = c.a, B = c.b, ma = A.metrics, mb = B.metrics;
    const cnt = c.counts || {};
    const pct = v => cnt.seconds ? (100 * v / cnt.seconds).toFixed(cnt.seconds > 10000 ? 2 : 1) + '%' : '–';
    const kindWord = k => k === 'wifi' ? 'Wi-Fi' : k === 'ethernet' ? 'Ethernet' : 'Network';
    const row = (name, a, b, unit, better, key) => {
      let ca = '', cb = '';
      if (a != null && b != null && typeof a === 'number' && better && Math.abs(a - b) > Math.max(Math.abs(a), Math.abs(b)) * 0.1) {
        const aWins = better === 'low' ? a < b : a > b;
        ca = aWins ? 'good' : 'poor'; cb = aWins ? 'poor' : 'good';
      }
      const f = v => v == null ? '–' : esc(v) + (unit ? ' ' + unit : '');
      return `<tr><td>${esc(name)}${key ? ib(key) : ''}</td><td class="num ${ca}">${f(a)}</td><td class="num ${cb}">${f(b)}</td></tr>`;
    };
    const ov = c.overlap;
    let html = `<div class="card"><div class="head"><div class="grade ${c.main_cause === 'none' ? 'A' : c.main_cause === 'unknown' ? '' : 'D'}" style="font-size:30px">${c.main_cause === 'none' ? '✓' : c.main_cause === 'unknown' ? '?' : '!'}</div>
      <div><div class="headline">${esc(c.headline)}</div>
      <div class="muted small">${esc(A.label)} vs ${esc(B.label)}${ov ? ' · ' + dur(ov.duration) + ' recorded side by side (' + dt(ov.start) + ' → ' + dt(ov.end) + ')' : ''}</div></div></div>
      ${(c.warnings || []).map(w => `<p class="banner warn" style="margin:12px 0 0;padding:10px 12px">${esc(w)}</p>`).join('')}
      ${opts.standalone ? '' : `<div class="controls noprint" style="margin-top:12px"><a class="btn small" href="/api/compare/export.html?a=${A.session_id}&b=${B.session_id}">Download comparison (HTML)</a><button class="btn small" onclick="window.print()">Print / PDF</button></div>`}</div>
    <div class="card"><h2>What the comparison shows</h2><ul class="findings">${c.findings.map(f => `<li class="${f.level}"><b>${esc(f.title)}</b><div>${esc(f.text)}</div>${f.todo ? `<div class="todo">→ ${esc(f.todo)}</div>` : ''}</li>`).join('')}</ul></div>`;
    if (ov && cnt.seconds) {
      html += `<div class="card"><h2>Second by second ${ib('compare')}</h2><div class="grid k">
        <div class="kpi good"><div class="name">Both online</div><div class="value">${pct(cnt.both_up)}</div><div class="help">${dur(cnt.both_up)}</div></div>
        <div class="kpi ${cnt.a_only ? 'poor' : ''}"><div class="name">Only ${esc(kindWord(A.kind))} down</div><div class="value">${dur(cnt.a_only)}</div><div class="help">${esc(A.label)} offline, ${esc(B.label)} fine</div></div>
        <div class="kpi ${cnt.b_only ? 'poor' : ''}"><div class="name">Only ${esc(kindWord(B.kind))} down</div><div class="value">${dur(cnt.b_only)}</div><div class="help">${esc(B.label)} offline, ${esc(A.label)} fine</div></div>
        <div class="kpi ${cnt.both_down ? 'poor' : ''}"><div class="name">Both down</div><div class="value">${dur(cnt.both_down)}</div><div class="help">router or provider</div></div></div></div>`;
    }
    html += `<div class="card"><h2>Ping on both connections</h2><canvas class="chart" id="cc-lat"></canvas>
      ${legend([[A.label, css('--s1')], [B.label, css('--s2')], ['Only ' + kindWord(A.kind) + ' down', css('--warn')], ['Both down', css('--bad')]])}</div>
    <div class="card"><h2>Side by side</h2><table class="list cmp"><tr><th></th><th>${esc(A.label)}</th><th>${esc(B.label)}</th></tr>
      ${row('Grade', A.grade, B.grade, '', '', 'grade')}
      ${row('Uptime', ma.uptime, mb.uptime, '%', 'high', 'uptime')}
      ${row('Outages', ma.outages, mb.outages, '', 'low', 'outage')}
      ${row('Brief hiccups', ma.blips, mb.blips, '', 'low', 'blip')}
      ${row('Internet ping (median)', ma.ping, mb.ping, 'ms', 'low', 'ping')}
      ${row('Ping spikes (95%)', ma.p95, mb.p95, 'ms', 'low', 'p95')}
      ${row('Jitter', ma.jitter, mb.jitter, 'ms', 'low', 'jitter')}
      ${row('Packet loss', ma.loss, mb.loss, '%', 'low', 'loss')}
      ${row('Router ping', ma.gw_ping, mb.gw_ping, 'ms', 'low', 'router_ping')}
      ${row('Router packet loss', ma.gw_loss, mb.gw_loss, '%', 'low', 'router_loss')}
      ${row('DNS lookup', ma.dns, mb.dns, 'ms', 'low', 'dns')}
      ${row('Download', ma.down, mb.down, 'Mbps', 'high', 'download')}
      ${row('Upload', ma.up, mb.up, 'Mbps', 'high', 'upload')}
      ${row('Bufferbloat grade', ma.bloat, mb.bloat, '', '', 'bufferbloat')}
      ${ma.rssi != null || mb.rssi != null ? row('Wi-Fi signal', ma.rssi, mb.rssi, 'dBm', 'high', 'wifi_signal') + row('Wi-Fi band', ma.band, mb.band, '', '', 'band') : ''}
      </table></div>`;
    const inc = c.incidents || [];
    html += `<div class="card"><h2>Every drop, and who saw it (${inc.length})</h2>${inc.length ? `<ul class="events">${inc.map(i => `<li class="${i.shared ? 'critical' : 'warning'}"><span class="sev"></span><div>
        <div class="t">${esc(i.verdict)}: ${esc(i.title)}</div><div class="meta">${dt(i.start)} · ${dur(i.duration)} · <b>${esc(i.seen)}</b></div>
        <div class="what">${esc(i.why)}</div>${i.todo && !i.shared ? '' : ''}</div></li>`).join('')}</ul>` : '<p class="muted">No drops on either device while both were recording.</p>'}</div>
    <p class="muted small">Comparison generated ${esc(c.generated_text)} by Home Connection Monitor.</p>`;
    el.innerHTML = html;
    const draw = () => {
      const sa = c.series_a || [], sb = c.series_b || [];
      const step = sa.length > 1 ? sa[1][0] - sa[0][0] : 1;
      const bands = [];
      const downB = new Map(sb.map(p => [Math.round(p[0] / step), p[5]]));
      sa.forEach(p => { const other = downB.get(Math.round(p[0] / step)) || 0; if (p[5] > 0.3) bands.push([p[0], p[0] + step, other > 0.3 ? css('--bad-bg') : css('--warn-bg')]); });
      const cv = el.querySelector('#cc-lat');
      if (cv) chart(cv, { unit: 'ms', bands, series: [{ data: sb.map(p => [p[0], p[1]]), color: css('--s2'), width: 1.3 }, { data: sa.map(p => [p[0], p[1]]), color: css('--s1') }] });
    };
    draw();
    el._draw = draw;
    if (!el._resizeBound) { el._resizeBound = true; window.addEventListener('resize', () => { if (el.isConnected && el.offsetParent && el._draw) el._draw(); }); }
  }

  window.NM = { esc, css, chart, legend, eventItem, groupedEvents, usesHtml, AREA, kpiTile, dur, dt, hhmm, ib, benchBar, verdictOf, G };
  window.renderReport = renderReport;
  window.renderCompare = renderCompare;
})();
