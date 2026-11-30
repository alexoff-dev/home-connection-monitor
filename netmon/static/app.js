/* Dashboard logic. Polls /api/live every second while visible. */
(function () {
  'use strict';
  const { esc, css, chart, legend, eventItem, dur, dt } = window.NM;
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
    ['live', 'sessions', 'tools', 'settings'].forEach(x => $('tab-' + x).classList.toggle('hidden', x !== t));
    if (t === 'sessions') { if (openSession) loadReport(openSession); else loadSessions(); }
    if (t === 'settings') loadSettings();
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
    try { live = await api('/api/live'); render(live); }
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
    const c = d.current || {};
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
    const k1 = (d.kpi || {}).last_minute || {}, k5 = (d.kpi || {}).last_5min || {}, w = d.wifi || {};
    const t = d.totals || {};
    let tiles = [
      tile('Internet ping', fmt(k1.med, 'ms'), verdict(k1.med, 40, 100), 'last minute, median'),
      tile('Jitter', fmt(k5.jitter, 'ms', 1), verdict(k5.jitter, 10, 30), 'ping variation, 5 min'),
      tile('Packet loss', fmt(k5.loss, '%', 1), verdict(k5.loss, 0.5, 2), 'last 5 minutes'),
      tile('Router ping', fmt(k1.gw_med, 'ms', 1), verdict(k1.gw_med, 10, 25), 'inside your home'),
      tile('DNS lookup', fmt(d.kpi && d.kpi.dns_ms, 'ms'), verdict(d.kpi && d.kpi.dns_ms, 50, 150), 'name → address'),
    ];
    if (d.network && d.network.iface_type === 'wifi') tiles.push(tile('Wi-Fi signal', fmt(w.rssi, 'dBm'), verdict(w.rssi, -60, -70, true), w.band ? w.band + ' · ch ' + (w.channel || '?') : 'signal strength'));
    tiles.push(tile('Uptime', fmt(t.uptime_pct, '%', 2), verdict(t.uptime_pct, 99.9, 99, true), t.outages + ' outage(s), ' + t.blips + ' hiccup(s)'));
    $('kpis').innerHTML = d.running ? tiles.join('') : '';

    const ser = d.series || [];
    const now = d.now;
    const bands = ser.filter(p => p[1] !== 'up' && p[1] !== 'waking').map(p => [p[0], p[0] + 1, css('--bad-bg')]);
    chart($('c-live'), { unit: 'ms', x0: Math.max(now - 900, ser.length ? ser[0][0] : now - 900), x1: now, bands, series: [
      { data: ser.map(p => [p[0], p[2]]), color: css('--s2'), width: 1.2, gap: 3 },
      { data: ser.map(p => [p[0], p[3]]), color: css('--s1'), gap: 3 }] });
    $('c-live-legend').innerHTML = legend([['Internet', css('--s1')], ['Router', css('--s2')], ['No connection', css('--bad')]]);

    const ev = d.events || [];
    $('events').innerHTML = ev.length ? ev.slice(0, 25).map(eventItem).join('') : '<li class="muted" style="display:block">No incidents yet.</li>';
    $('totals').innerHTML = d.running ? `<dt>Monitoring for</dt><dd>${dur(t.elapsed)}</dd><dt>Uptime</dt><dd>${t.uptime_pct ?? '–'}%</dd>
      <dt>Outages</dt><dd>${t.outages} (${dur(t.downtime)} offline)</dd><dt>Brief hiccups</dt><dd>${t.blips}</dd>
      ${t.asleep ? `<dt>Device asleep</dt><dd>${dur(t.asleep)} (not counted)</dd>` : ''}` : '<dt>Status</dt><dd>Not running</dd>';
    const n = d.network || {};
    $('netinfo').innerHTML = `<dt>Connection</dt><dd>${esc(n.iface_type === 'wifi' ? 'Wi-Fi' : n.iface_type === 'ethernet' ? 'Cable' : '–')} ${n.iface_desc ? '(' + esc(n.iface_desc) + ')' : ''}</dd>
      <dt>Provider</dt><dd>${esc(n.isp || '–')}</dd><dt>Public IP</dt><dd>${esc(n.public_ip || '–')}</dd>
      <dt>Router</dt><dd>${esc(n.gateway || '–')}</dd><dt>This device</dt><dd>${esc(n.local_ip || '–')}</dd>
      <dt>DNS</dt><dd>${esc((n.dns_servers || []).join(', ') || '–')}</dd>`;
  }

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
      $('sp-status').textContent = 'Speed test failed: ' + last.error;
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
        <dt>Access point</dt><dd>${esc(w.bssid || '–')}</dd>
        <dt>Band / channel</dt><dd>${esc(w.band || '–')} / ${esc(w.channel || '–')}</dd>
        <dt>Link speed</dt><dd>${w.tx_rate ? Math.round(w.tx_rate) + ' Mbps' : '–'}${w.rx_rate ? ' (receive ' + Math.round(w.rx_rate) + ')' : ''}</dd>
        <dt>Standard</dt><dd>${esc(w.phy || '–')}</dd>
        ${snr != null ? `<dt>Noise / SNR</dt><dd>${w.noise} dBm / ${snr} dB</dd>` : ''}
        <dt>Adapter</dt><dd>${esc(w.iface || '–')}</dd>`;
      const ws = d.wifi_series || [];
      chart($('c-wifi'), { min: -95, max: -30, unit: 'dBm', bands: [[ws.length ? ws[0][0] : d.now - 60, d.now, 'transparent']], series: [
        { data: ws.map(p => [p[0], p[1]]), color: css('--s1'), gap: 40 }] });
      const tips = [];
      if (w.rssi != null && w.rssi < -70) tips.push('The signal is weak here. Move closer to the router, or add a mesh access point between.');
      if (w.band === '2.4 GHz') tips.push('You are on 2.4 GHz. If your router offers 5 GHz (often a name ending in 5G), it will be much faster nearby.');
      if (snr != null && snr < 20) tips.push('There is a lot of radio noise. Try another channel or move away from microwaves, baby monitors and USB 3 hubs.');
      if (w.tx_rate && w.tx_rate < 50) tips.push('The radio link speed is low, which limits your internet speed on this device.');
      $('w-advice').innerHTML = tips.length ? '<b>Suggestions</b><ul>' + tips.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : '<span class="muted">This Wi-Fi link looks healthy.</span>';
    }
    const dl = d.dns_last || [], h = d.http_last;
    $('quick').innerHTML = (dl.length ? dl.map(r => `<dt>DNS ${esc(r.server)} (${r.role === 'public' ? 'public' : 'yours'})</dt><dd>${r.ms != null ? Math.round(r.ms) + ' ms' : '<b style="color:var(--bad)">' + esc(r.result) + '</b>'}</dd>`).join('') : '<dt>DNS</dt><dd>–</dd>')
      + (h ? `<dt>Web page load</dt><dd>${h.ok ? Math.round(h.total_ms) + ' ms (connect ' + Math.round(h.connect_ms) + ', secure ' + Math.round(h.tls_ms) + ', server ' + Math.round(h.ttfb_ms) + ')' : '<b style="color:var(--bad)">' + esc(h.error || 'failed') + '</b>'}</dd>` : '')
      + `<dt>Ping method</dt><dd>${esc(d.ping_method || '–')}</dd>`;
  }

  // ---------------------------------------------------------------- sessions
  async function loadSessions() {
    $('report-wrap').classList.add('hidden'); $('sess-list-card').classList.remove('hidden');
    const rows = await api('/api/sessions');
    $('sess-table').innerHTML = rows.length ? '<tr><th>Session</th><th>When</th><th>Length</th><th>Outages</th></tr>' + rows.map(r =>
      `<tr class="click" data-id="${r.id}"><td><b>${esc(r.name)}</b><div class="muted small">${esc(r.device)}${r.running ? ' · <span class="pill live">running</span>' : ''}</div></td>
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
  show(['live', 'sessions', 'tools', 'settings'].includes(saved) ? saved : 'live');
  poll();
})();
