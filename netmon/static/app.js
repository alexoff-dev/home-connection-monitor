/* Dashboard logic. Polls /api/live every second while visible. */
(function () {
  'use strict';
  const APP_VERSION = '1.1.0';   // keep in step with netmon/__init__.py VERSION
  const { esc, css, chart, legend, eventItem, dur, dt, kpiTile, verdictOf, hhmm } = window.NM;
  let incFilter = 'problems', incArea = 'all', incGroup = true, win = 3600;
  const openGroups = new Set();
  try { const w = localStorage.getItem('nm-window'); if (w != null && w !== '') win = +w; } catch (e) { /* private mode */ }
  const $ = id => document.getElementById(id);
  let live = null, tab = 'live', openSession = null, timer = null;

  async function api(path, body) {
    const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    const r = await fetch(path, opt);
    if (!r.ok && r.status !== 409) throw new Error(r.status);
    return r.json();
  }

  // ---------------------------------------------------------------- tabs
  function show(t) {
    tab = t;
    document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === t));
    ['live', 'sessions', 'compare', 'tools', 'settings'].forEach(x => $('tab-' + x).classList.toggle('hidden', x !== t));
    if (t === 'sessions') { if (openSession) loadReport(openSession); else loadSessions(); }
    if (t === 'settings') loadSettings();
    if (t === 'compare') loadCompareLists();
    try { localStorage.setItem('nm-tab', t); } catch (e) { /* private mode */ }
    if (live) render(live);
  }
  document.querySelectorAll('#tabs button').forEach(b => b.onclick = () => { if (b.dataset.tab === 'sessions') openSession = null; show(b.dataset.tab); });

  // ---------------------------------------------------------------- controls
  $('btn-start').onclick = async () => { $('btn-start').disabled = true; await api('/api/start', { name: $('sname').value }); $('sname').value = ''; $('btn-start').disabled = false; poll(); };
  $('btn-stop').onclick = async () => {
    $('btn-stop').disabled = true;
    const r = await api('/api/stop', {});
    $('btn-stop').disabled = false;
    if (r.session_id) { openSession = r.session_id; show('sessions'); }
  };
  const speed = async () => { await api('/api/speedtest', {}); poll(); };
  $('btn-speed').onclick = speed; $('btn-speed2').onclick = () => { show('tools'); speed(); };

  // ---------------------------------------------------------------- live
  async function poll() {
    clearTimeout(timer);
    try { live = await api('/api/live?window=' + win); render(live); }
    catch (e) { $('b-head').textContent = 'Cannot reach the monitor'; $('banner').className = 'banner bad'; $('b-detail').textContent = 'The program on the monitoring device is not running, or this device lost the connection to it.'; $('dot').className = 'dot bad'; }
    timer = setTimeout(poll, document.hidden ? 5000 : 1000);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

  const LINK_ICON = { device: '💻', link: '📶', gw: 'R', modem: 'M', isp: 'P', internet: '🌐', dns: 'D' };
  function render(d) {
    $('device').textContent = d.device ? '· ' + d.device : '';
    $('ctl-idle').classList.toggle('hidden', d.running);
    $('ctl-run').classList.toggle('hidden', !d.running);
    if (d.session) {
      $('run-name').textContent = d.session.name;
      $('run-time').textContent = 'Running for ' + dur(d.now - d.session.started) + ' · since ' + dt(d.session.started);
    }
    let c = d.current || {};
    if (d.version !== APP_VERSION) {
      // The page was updated but the program answering it is an older copy still running in the background.
      c = { level: 'warn', headline: 'Please restart the monitor to finish the update',
        detail: 'This page is the new version, but the monitor program answering it is an older copy (' + (d.version || 'before 1.1') + ') that is still running, so some figures stay empty.',
        todo: 'Close every Connection Monitor window (or end python.exe in Task Manager), then double-click start-windows.bat again.', links: c.links };
    }
    $('banner').className = 'banner ' + (c.level || 'idle');
    $('b-head').textContent = c.headline || '';
    $('b-detail').textContent = c.detail || '';
    $('b-todo').textContent = c.todo ? 'What to do: ' + c.todo : '';
    $('b-todo').classList.toggle('hidden', !c.todo);
    $('dot').className = 'dot ' + ({ ok: 'ok', warn: 'warn', bad: 'bad' }[c.level] || '');
    document.title = (c.level === 'bad' ? '🔴 ' : c.level === 'warn' ? '🟠 ' : '') + 'Connection Monitor';

    if (tab === 'live') renderLive(d);
    if (tab === 'tools') renderTools(d);
    if (tab === 'sessions' && openSession && d.session && d.session.id === openSession) $('btn-refresh').classList.remove('hidden');
  }

  function fmt(v, unit, digits) { return v == null ? '–' : (+v).toFixed(digits == null ? 0 : digits) + (unit ? '<small>' + unit + '</small>' : ''); }
  function verdict(v, good, fair, higher) { if (v == null) return ''; return higher ? (v >= good ? 'good' : v >= fair ? 'fair' : 'poor') : (v <= good ? 'good' : v <= fair ? 'fair' : 'poor'); }
  function tile(name, html, cls, help) { return `<div class="kpi ${cls}"><div class="name">${name}</div><div class="value">${html}</div><div class="help">${help}</div></div>`; }

  function renderLive(d) {
    const c = d.current || {};
    $('chain-card').classList.toggle('hidden', !(c.links && c.links.length));
    $('chain').innerHTML = (c.links || []).map(l => `<div class="node ${l.state}"><div class="circle">${LINK_ICON[l.key] || ''}</div><div class="label">${esc(l.label)}</div><div class="val">${esc(l.value || '')}</div></div>`).join('');
    const W = d.window || {}, ws = W.stats || {}, w = d.wifi || {};
    const t = d.totals || {}, hc = W.health || d.health || {}, ic = W.counts || {};
    const wl = W.label || 'last hour', span = W.end && W.start ? W.end - W.start : 0;
    const inWin = W.partial ? 'since the start (' + dur(span) + ')' : wl;
    const T = (key, name, value, unit, help, digits) => kpiTile({ key, name, unit, help,
      value: value == null ? null : +(+value).toFixed(digits == null ? 0 : digits), verdict: verdictOf(key, value) });
    const other = ic.other_warnings || 0;
    let tiles = [
      `<div class="kpi status ${hc.level || ''}"><div class="name">Connection status<button type="button" class="ib" data-g="status" data-v="${hc.score ?? ''}">i</button></div>
        <div class="value">${esc(hc.label || '–')}${hc.score != null ? `<small>${hc.score}/100</small>` : ''}</div>${NM.benchBar('status', hc.score)}<div class="help">${esc(inWin)}, all checks combined</div></div>`,
      `<div class="kpi ${ic.outage ? 'poor' : ic.problems ? 'fair' : 'good'}"><div class="name">Incidents<button type="button" class="ib" data-g="outage">i</button></div>
        <div class="value">${ic.problems ?? 0}</div><div class="sub">${ic.outage || 0} outage(s) · ${ic.slowdowns || 0} slowdown(s) · ${ic.dns || 0} DNS${other ? ' · ' + other + ' other warning(s)' : ''}</div><div class="help">${esc(inWin)} · ${ic.blips || 0} brief hiccup(s) not counted</div></div>`,
      T('ping', 'Internet ping', ws.med, 'ms', 'median, ' + inWin),
      T('jitter', 'Jitter', ws.jitter, 'ms', 'ping variation, ' + inWin, 1),
      T('loss', 'Packet loss', ws.loss, '%', inWin + (ws.unreliable && ws.unreliable.length ? ' · 1 unreliable test server ignored' : ''), 1),
      T('router_ping', 'Router ping', ws.gw_med, 'ms', 'inside your home, ' + inWin, 1),
      T('dns', 'DNS lookup', d.kpi && d.kpi.dns_ms, 'ms', 'name → address, last minute'),
    ];
    if (d.network && d.network.iface_type === 'wifi') tiles.push(T('wifi_signal', 'Wi-Fi signal', w.rssi, 'dBm', (w.rssi_estimated ? 'estimated from Windows % · ' : '') + (w.band ? w.band + ' · ch ' + (w.channel || '?') : 'signal strength, now')));
    tiles.push(T('uptime', 'Uptime', W.uptime_pct, '%', (ic.outage || 0) + ' outage(s), ' + dur(W.downtime) + ' offline · ' + inWin, 2));
    $('kpis').innerHTML = d.running ? tiles.join('') : '';
    $('win-card').classList.toggle('hidden', !d.running);
    $('win-sum').textContent = W.summary || '';
    $('uses-card').classList.toggle('hidden', !(d.running && W.uses));
    if (W.uses) { $('uses-live').innerHTML = NM.usesHtml(W.uses); $('uses-sub').textContent = '· ' + inWin; }
    document.querySelectorAll('#win button').forEach(b => b.classList.toggle('on', +b.dataset.w === win));

    // The chart follows the time window: every second up to 15 min, coarser steps beyond (server side).
    const ser = W.series || [], step = W.step || 1;
    const now = d.now, x0 = W.seconds ? now - W.seconds : (W.start || now - 900);
    const bands = ser.filter(p => p[1] === 'down').map(p => [p[0], p[0] + step, css('--bad-bg')]);
    chart($('c-live'), { unit: 'ms', x0, x1: now, bands, series: [
      { data: ser.map(p => [p[0], p[2]]), color: css('--s2'), width: 1.2, gap: step * 3 },
      { data: ser.map(p => [p[0], p[3]]), color: css('--s1'), gap: step * 3 }] });
    $('c-live-sub').textContent = W.label ? '· ' + wl + (step > 1 ? ' (' + (step >= 60 ? step / 60 + '-minute' : step + '-second') + ' ' + (step > 10 ? 'averages' : 'medians') + ')' : '') : '';
    $('c-live-legend').innerHTML = legend([['Internet', css('--s1')], ['Router', css('--s2')], ['No connection', css('--bad')]]);
    $('tl-card').classList.toggle('hidden', !d.running);
    if (d.running) drawTimeline(d);

    const FILT = { problems: e => e.severity === 'critical' || e.severity === 'warning', outage: e => e.kind === 'outage', all: () => true };
    const LBL = { problems: 'Problems', outage: 'Outages', all: 'Everything' };
    const cnt = W.counts || d.event_counts || {};
    const t0 = W.start || 0;
    const inWindow = e => e.start <= now && (e.end == null ? now : e.end) >= t0;
    const total = f => cnt[f] ?? (d.events || []).filter(inWindow).filter(FILT[f]).length;
    document.querySelectorAll('#inc-filter button').forEach(b => { b.textContent = `${LBL[b.dataset.f]} (${total(b.dataset.f)})`; });
    $('inc-sub').textContent = W.label ? '· ' + wl : '';
    const inArea = e => incArea === 'all' || e.area === incArea;
    const pool = (d.events || []).filter(inWindow).filter(FILT[incFilter]);
    const ev = pool.filter(inArea);
    // Area buttons: how many incidents of the chosen kind each place had in this window.
    const areaN = a => a === 'all' ? pool.length : pool.filter(e => e.area === a).length;
    const ALBL = { all: 'Anywhere', device: 'Wi-Fi / this device', home: 'Router / home', provider: 'Provider', hotspot: 'Phone hotspot' };
    document.querySelectorAll('#inc-area button').forEach(b => {
      b.textContent = `${ALBL[b.dataset.a]} (${areaN(b.dataset.a)})`;
      if (b.dataset.a === 'hotspot') b.classList.toggle('hidden', !areaN('hotspot') && incArea !== 'hotspot');
    });
    $('inc-count').textContent = incArea === 'all' ? total(incFilter) : ev.length;
    const more = incArea === 'all' ? total(incFilter) - ev.length : 0;
    const body = incGroup ? NM.groupedEvents(ev, openGroups) : ev.map(eventItem).join('');
    $('events').innerHTML = (ev.length ? body : `<li class="muted" style="display:block">${incArea !== 'all' ? 'Nothing of this kind here in the ' + esc(wl) + '.' : W.label ? 'Nothing in the ' + esc(wl) + '. Pick a longer time window above to see older incidents.' : 'Nothing here yet.'}</li>`)
      + (more > 0 ? `<li class="muted" style="display:block">${more} older item(s) not shown here. Stop the session to see every one in the report.</li>` : '');
    $('totals').innerHTML = d.running ? `<dt>Monitoring for</dt><dd>${dur(t.elapsed)}</dd><dt>Uptime</dt><dd>${t.uptime_pct ?? '–'}%</dd>
      <dt>Outages</dt><dd>${t.outages} (${dur(t.downtime)} offline)</dd><dt>Brief hiccups</dt><dd>${t.blips}</dd>
      ${t.asleep ? `<dt>Device asleep</dt><dd>${dur(t.asleep)} (not counted)</dd>` : ''}` : '<dt>Status</dt><dd>Not running</dd>';
    const n = d.network || {};
    $('netinfo').innerHTML = `<dt>Connection</dt><dd>${esc(n.connection || (n.iface_type === 'wifi' ? 'Wi-Fi' : n.iface_type === 'ethernet' ? 'Cable' : '–'))} ${n.iface_desc ? '(' + esc(n.iface_desc) + ')' : ''}</dd>
      <dt>Provider</dt><dd>${esc(n.isp || '–')}</dd><dt>Public IP</dt><dd>${esc(n.public_ip || '–')}</dd>
      <dt>Router</dt><dd>${esc(n.gateway || '–')}</dd><dt>This device</dt><dd>${esc(n.local_ip || '–')}</dd>
      <dt>DNS</dt><dd>${esc((n.dns_servers || []).join(', ') || '–')}</dd>`;
  }

  // ---------------------------------------------------------------- outage timeline
  const PX_PER_MIN = 4;
  let tlStick = true, tlData = null;
  function drawTimeline(d) {
    const tl = d.timeline; if (!tl) return;
    const box = $('tl-scroll'), cv = $('c-tl');
    const startMin = Math.floor(tl.start / 60) * 60, endMin = Math.floor(d.now / 60) * 60;
    const mins = Math.max(1, (endMin - startMin) / 60 + 1);
    const w = Math.max(box.clientWidth, mins * PX_PER_MIN + 60), h = 74, dpr = window.devicePixelRatio || 1;
    const atEnd = box.scrollLeft + box.clientWidth >= box.scrollWidth - 8;
    cv.style.width = w + 'px'; cv.width = w * dpr; cv.height = h * dpr;
    const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
    const X = ts => 10 + (ts - startMin) / 60 * PX_PER_MIN;
    const top = 8, bh = 34;
    g.fillStyle = css('--idle'); g.globalAlpha = .35; g.fillRect(X(startMin), top, mins * PX_PER_MIN, bh); g.globalAlpha = 1;
    const byMin = new Map(tl.minutes.map(m => [m[0], m]));
    const degr = (d.events || []).filter(e => ['packet_loss', 'high_latency', 'jitter', 'dns', 'weak_signal'].includes(e.kind));
    tl.minutes.forEach(([m, n, down]) => {
      const bad = down / Math.max(n, 1);
      const slow = degr.some(e => e.start < m + 60 && (e.end || d.now) > m);
      g.fillStyle = bad > 0 ? css('--bad') : slow ? css('--warn') : css('--ok');
      g.globalAlpha = bad > 0 ? Math.min(1, 0.45 + bad) : 0.85;
      g.fillRect(X(m), top, PX_PER_MIN - (PX_PER_MIN > 3 ? 0.6 : 0), bh);
    });
    g.globalAlpha = 1;
    g.fillStyle = css('--muted'); g.font = '11px -apple-system, Segoe UI, Roboto, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'top';
    const stepMin = mins * PX_PER_MIN > 2000 ? 60 : 15;
    for (let m = Math.ceil(startMin / (stepMin * 60)) * stepMin * 60; m <= endMin; m += stepMin * 60) {
      g.fillRect(X(m), top + bh, 1, 5); g.fillText(hhmm(m), Math.min(Math.max(X(m), 18), w - 18), top + bh + 8);
    }
    tlData = { startMin, byMin, degr, X, now: d.now, events: d.events || [] };
    if (tlStick || atEnd) box.scrollLeft = box.scrollWidth;
  }
  $('tl-scroll').addEventListener('scroll', () => { const b = $('tl-scroll'); tlStick = b.scrollLeft + b.clientWidth >= b.scrollWidth - 8; });
  $('c-tl').addEventListener('click', e => {
    if (!tlData) return;
    const r = e.target.getBoundingClientRect();
    const m = tlData.startMin + Math.floor((e.clientX - r.left - 10) / PX_PER_MIN) * 60;
    const row = tlData.byMin.get(m);
    const evs = tlData.events.filter(x => (x.severity === 'critical' || x.severity === 'warning' || x.kind === 'sleep') && x.start < m + 60 && (x.end || tlData.now) > m);
    $('tl-info').innerHTML = `<b>${hhmm(m)}–${hhmm(m + 60)}</b>: ` + (!row ? 'not measured (device asleep or not running).'
      : row[2] ? `${row[2]} s offline.` : 'online the whole minute.') + (evs.length ? ' ' + evs.map(x => esc(x.title)).join(' · ') : '');
  });

  document.querySelectorAll('#win button').forEach(b => b.onclick = () => {
    win = +b.dataset.w;
    try { localStorage.setItem('nm-window', String(win)); } catch (e) { /* private mode */ }
    document.querySelectorAll('#win button').forEach(x => x.classList.toggle('on', x === b));
    poll();
  });
  document.querySelectorAll('#inc-area button').forEach(b => b.onclick = () => {
    incArea = b.dataset.a; document.querySelectorAll('#inc-area button').forEach(x => x.classList.toggle('on', x === b)); if (live) render(live);
  });
  $('inc-group').onchange = () => { incGroup = $('inc-group').checked; if (live) render(live); };
  // Remember which folded groups the reader opened, so the once-a-second refresh doesn't close them.
  $('events').addEventListener('toggle', e => {
    const k = e.target.dataset && e.target.dataset.k; if (!k) return;
    if (e.target.open) openGroups.add(k); else openGroups.delete(k);
  }, true);
  document.querySelectorAll('#inc-filter button').forEach(b => b.onclick = () => {
    incFilter = b.dataset.f; document.querySelectorAll('#inc-filter button').forEach(x => x.classList.toggle('on', x === b)); if (live) render(live);
  });

  // ---------------------------------------------------------------- tools
  function signalWords(r) { return r == null ? '–' : r >= -55 ? 'Excellent signal' : r >= -65 ? 'Good signal' : r >= -70 ? 'Fair signal' : r >= -78 ? 'Weak signal' : 'Very weak signal'; }
  function renderTools(d) {
    const sp = d.speed || {}, p = sp.progress || {}, last = sp.last || {};
    $('btn-speed').disabled = sp.running;
    if (sp.running) {
      $('sp-status').textContent = p.phase === 'idle latency' ? 'Measuring idle ping…' : p.phase ? 'Testing ' + p.phase + '…' : 'Starting…';
      if (p.phase === 'download' && p.mbps != null) $('sp-down').textContent = p.mbps;
      if (p.phase === 'upload' && p.mbps != null) $('sp-up').textContent = p.mbps;
    } else if (last.error) {
      $('sp-status').textContent = 'Speed test failed. ' + last.error;
    } else if (last.ts) {
      $('sp-status').textContent = 'Last test ' + dt(last.ts) + (d.running ? '' : ' (start a session to save results in a report)');
      $('sp-down').textContent = last.down_mbps ?? '–'; $('sp-up').textContent = last.up_mbps ?? '–';
      $('sp-ping').textContent = (last.idle_ms ?? '–') + ' → ' + (last.down_loaded_ms ?? '–') + ' / ' + (last.up_loaded_ms ?? '–');
      $('sp-grade').textContent = last.grade || '–';
      $('sp-grade-help').textContent = last.bloat_ms != null ? '+' + Math.round(last.bloat_ms) + ' ms when busy' : 'grade A+ to F';
      const g = last.grade;
      $('sp-explain').textContent = !g ? '' : ['A+', 'A'].includes(g) ? 'Great: the connection stays responsive even when fully used.'
        : g === 'B' ? 'OK: a little extra lag when someone downloads or uploads.'
        : 'The connection gets laggy when busy. Turning on SQM / Smart Queue / Adaptive QoS in your router usually fixes this.';
    } else { $('sp-status').textContent = ''; }

    const w = d.wifi, isWifi = d.network && d.network.iface_type === 'wifi';
    $('wifi-none').classList.toggle('hidden', !!(w && isWifi));
    $('wifi-box').classList.toggle('hidden', !(w && isWifi));
    if (w && isWifi) {
      $('w-words').textContent = w.connected === false ? 'Disconnected' : signalWords(w.rssi);
      $('w-rssi').textContent = w.rssi != null ? Math.round(w.rssi) + ' dBm' : '';
      const pct = w.rssi == null ? 0 : Math.max(0, Math.min(100, (w.rssi + 95) / 65 * 100));
      $('w-bar').style.width = pct + '%';
      $('w-bar').style.background = w.rssi >= -65 ? css('--ok') : w.rssi >= -72 ? css('--warn') : css('--bad');
      const snr = w.rssi != null && w.noise != null ? w.rssi - w.noise : null;
      $('w-kv').innerHTML = `<dt>Network</dt><dd>${esc(w.ssid || '(hidden by system)')}</dd>
        <dt>Access point ${NM.ib('access_point')}</dt><dd>${esc(w.bssid || '–')}</dd>
        <dt>Band / channel ${NM.ib('band')}</dt><dd>${esc(w.band || '–')} / ${esc(w.channel || '–')}</dd>
        <dt>Link speed ${NM.ib('link_speed')}</dt><dd>${w.tx_rate ? Math.round(w.tx_rate) + ' Mbps' : '–'}${w.rx_rate ? ' (receive ' + Math.round(w.rx_rate) + ')' : ''}</dd>
        <dt>Standard</dt><dd>${esc(w.phy || '–')}</dd>
        ${snr != null ? `<dt>Noise / SNR ${NM.ib('snr')}</dt><dd>${w.noise} dBm / ${snr} dB</dd>` : ''}
        <dt>Adapter</dt><dd>${esc(w.iface || '–')}</dd>`;
      const ws = d.wifi_series || [];
      chart($('c-wifi'), { min: -90, max: -30, unit: 'dBm', bands: [[ws.length ? ws[0][0] : d.now - 60, d.now, 'transparent']], series: [
        { data: ws.map(p => [p[0], p[1]]), color: css('--s1'), gap: 40 }] });
      const tips = [];
      if (w.rssi != null && w.rssi < -70) tips.push('The signal is weak here. Move closer to the router, or add a mesh access point between.');
      if (w.band === '2.4 GHz') tips.push('You are on 2.4 GHz. If your router offers 5 GHz (often a name ending in 5G), it will be much faster nearby.');
      if (snr != null && snr < 20) tips.push('There is a lot of radio noise. Try another channel or move away from microwaves, baby monitors and USB 3 hubs.');
      if (w.tx_rate && w.tx_rate < 50) tips.push('The radio link speed is low, which limits your internet speed on this device.');
      $('w-advice').innerHTML = tips.length ? '<b>Suggestions</b><ul>' + tips.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : '<span class="muted">This Wi-Fi link looks healthy.</span>';
    }
    const dl = d.dns_last || [], h = d.http_last;
    $('quick').innerHTML = (dl.length ? dl.map(r => `<dt>DNS ${esc(r.server)}${NM.ib('dns')} (${r.role === 'public' ? 'public' : 'yours'})</dt><dd>${r.ms != null ? Math.round(r.ms) + ' ms' : '<b style="color:var(--bad)">' + esc(r.result) + '</b>'}</dd>`).join('') : '<dt>DNS</dt><dd>–</dd>')
      + (h ? `<dt>Web page load ${NM.ib('web')}</dt><dd>${h.ok ? Math.round(h.total_ms) + ' ms (connect ' + Math.round(h.connect_ms) + ', secure ' + Math.round(h.tls_ms) + ', server ' + Math.round(h.ttfb_ms) + ')' : '<b style="color:var(--bad)">' + esc(h.error || 'failed') + '</b>'}</dd>` : '')
      + `<dt>Ping method</dt><dd>${esc(d.ping_method || '–')}</dd>`;
  }

  // ---------------------------------------------------------------- sessions
  async function loadSessions() {
    $('report-wrap').classList.add('hidden'); $('sess-list-card').classList.remove('hidden');
    const rows = await api('/api/sessions');
    $('sess-table').innerHTML = rows.length ? '<tr><th>Session</th><th>When</th><th>Length</th><th>Outages</th></tr>' + rows.map(r =>
      `<tr class="click" data-id="${r.id}"><td><b>${esc(r.name)}</b><div class="muted small">${esc(r.device)} · <span class="pill conn">${esc(r.connection)}</span>${r.imported ? ' <span class="pill">imported</span>' : ''}${r.running ? ' <span class="pill live">running</span>' : ''}</div></td>
       <td class="small">${dt(r.started)}</td><td class="num">${dur((r.ended || Date.now() / 1000) - r.started)}</td><td class="num">${r.outages}</td></tr>`).join('')
      : '<tr><td class="muted">No sessions yet. Start one on the Live tab.</td></tr>';
    document.querySelectorAll('#sess-table tr.click').forEach(tr => tr.onclick = () => { openSession = +tr.dataset.id; loadReport(openSession); });
  }
  async function loadReport(id) {
    $('sess-list-card').classList.add('hidden'); $('report-wrap').classList.remove('hidden');
    $('report').innerHTML = '<div class="card muted">Building report…</div>';
    const r = await api('/api/sessions/' + id + '/report');
    renderReport($('report'), r, {});
    $('btn-refresh').classList.toggle('hidden', !!r.session.ended);
    window.scrollTo(0, 0);
  }
  $('btn-back').onclick = () => { openSession = null; loadSessions(); };
  $('btn-refresh').onclick = () => openSession && loadReport(openSession);
  $('btn-rename').onclick = async () => { const n = prompt('New name for this session:'); if (n) { await api('/api/sessions/' + openSession + '/rename', { name: n }); loadReport(openSession); } };
  $('btn-delete').onclick = async () => { if (confirm('Delete this session and its report?')) { const r = await api('/api/sessions/' + openSession + '/delete', {}); if (r.ok) { openSession = null; loadSessions(); } else alert(r.error || 'Could not delete'); } };

  // ---------------------------------------------------------------- compare
  async function loadCompareLists(keep) {
    const rows = await api('/api/sessions');
    const opts = rows.map(r => {
      const auto = r.name.includes(r.connection) && r.name.includes(r.device);
      const label = auto ? r.name : `${r.name} · ${r.device} · ${r.connection}`;
      return `<option value="${r.id}">${esc(label)} — ${esc(dt(r.started))}${r.imported ? ' (imported)' : ''}${r.running ? ' (running)' : ''}</option>`;
    }).join('');
    const a = $('cmp-a').value, b = $('cmp-b').value;
    $('cmp-a').innerHTML = opts; $('cmp-b').innerHTML = opts;
    // Sensible defaults: a Wi-Fi session first, an Ethernet one second, newest first.
    const wifi = rows.find(r => /^Wi-Fi/.test(r.connection)), eth = rows.find(r => r.connection === 'Ethernet');
    $('cmp-a').value = (keep && keep.a) || a || (wifi ? wifi.id : rows[0] && rows[0].id) || '';
    $('cmp-b').value = (keep && keep.b) || b || (eth ? eth.id : rows[1] && rows[1].id) || '';
  }
  $('cmp-file').onchange = async e => {
    const files = Array.from(e.target.files || []);
    let last = null;
    for (const f of files) {
      $('cmp-upmsg').textContent = 'Uploading ' + f.name + '…';
      const r = await fetch('/api/import?name=' + encodeURIComponent(f.name), { method: 'POST', body: f });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { $('cmp-upmsg').textContent = f.name + ': ' + (j.error || 'upload failed'); return; }
      last = j.session_id;
    }
    e.target.value = '';
    $('cmp-upmsg').textContent = files.length + ' file(s) imported.';
    const fromName = files.length === 1 && /Ethernet/i.test(files[0].name) ? { b: last } : { a: last };
    await loadCompareLists(fromName);
  };
  $('btn-compare').onclick = async () => {
    const a = $('cmp-a').value, b = $('cmp-b').value;
    if (!a || !b || a === b) { $('cmp-msg').textContent = 'Pick two different sessions.'; return; }
    $('cmp-msg').textContent = 'Comparing…';
    try {
      const c = await api('/api/compare?a=' + a + '&b=' + b);
      renderCompare($('compare'), c, {});
      $('cmp-msg').textContent = '';
      $('compare').scrollIntoView({ behavior: 'smooth' });
    } catch (err) { $('cmp-msg').textContent = 'Could not compare: ' + err.message; }
  };

  // ---------------------------------------------------------------- settings
  async function loadSettings() {
    const s = await api('/api/settings');
    $('set-speed').value = s.speedtest_every_min ?? ''; $('set-down').value = s.plan_down_mbps ?? ''; $('set-up').value = s.plan_up_mbps ?? '';
    $('phone-tip').innerHTML = `On your iPhone, open Safari and go to <b>${esc(location.origin)}</b> (your phone must be on the same Wi-Fi). Tap Share → <b>Add to Home Screen</b> to get an app icon. From there you can start and stop sessions, run speed tests and read reports.`;
  }
  $('btn-save').onclick = async () => {
    await api('/api/settings', { speedtest_every_min: $('set-speed').value, plan_down_mbps: $('set-down').value, plan_up_mbps: $('set-up').value });
    $('set-status').textContent = 'Saved.'; setTimeout(() => $('set-status').textContent = '', 2000);
  };

  let saved = 'live';
  try { saved = localStorage.getItem('nm-tab') || 'live'; } catch (e) { /* ignore */ }
  show(['live', 'sessions', 'compare', 'tools', 'settings'].includes(saved) ? saved : 'live');
  poll();
})();
