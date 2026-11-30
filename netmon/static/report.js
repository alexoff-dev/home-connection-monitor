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

  /* chart(canvas, {series:[{data:[[t,y]], color, label, width}], bands:[[t0,t1,color]], unit, min, max, yInvert}) */
  function chart(canvas, o) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 600, h = canvas.clientHeight || 190;
    canvas.width = w * dpr; canvas.height = h * dpr;
    const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
    const L = 44, R = 10, T = 8, B = 22, pw = w - L - R, ph = h - T - B;
    let xs = [], ys = [];
    o.series.forEach(s => s.data.forEach(p => { xs.push(p[0]); if (p[1] != null) ys.push(p[1]); }));
    (o.bands || []).forEach(b => { xs.push(b[0]); xs.push(b[1]); });
    g.font = '11px -apple-system, Segoe UI, Roboto, sans-serif';
    g.fillStyle = css('--muted');
    if (!xs.length) { g.fillText('Waiting for data…', L + 8, T + ph / 2); return; }
    const x0 = o.x0 != null ? o.x0 : Math.min.apply(null, xs), x1 = o.x1 != null ? o.x1 : Math.max.apply(null, xs);
    let ymin = o.min != null ? o.min : 0, ymax = o.max != null ? o.max : niceMax(Math.max.apply(null, ys.concat([1])) * 1.1);
    if (o.max == null && ys.length) { const sorted = ys.slice().sort((a, b) => a - b); const p98 = sorted[Math.floor(sorted.length * 0.98)]; ymax = niceMax(Math.max(p98 * 1.25, 5)); }
    const X = t => L + (x1 > x0 ? (t - x0) / (x1 - x0) * pw : pw);
    const Y = v => T + ph - (Math.min(Math.max(v, ymin), ymax) - ymin) / (ymax - ymin) * ph;
    (o.bands || []).forEach(b => { g.fillStyle = b[2]; g.fillRect(X(b[0]), T, Math.max(2, X(b[1]) - X(b[0])), ph); });
    g.strokeStyle = css('--grid'); g.lineWidth = 1; g.fillStyle = css('--muted'); g.textAlign = 'right'; g.textBaseline = 'middle';
    for (let i = 0; i <= 4; i++) {
      const v = ymin + (ymax - ymin) * i / 4, y = Math.round(Y(v)) + 0.5;
      g.beginPath(); g.moveTo(L, y); g.lineTo(w - R, y); g.stroke();
      g.fillText((Math.abs(v) >= 100 ? Math.round(v) : +v.toFixed(1)) + (i === 4 && o.unit ? ' ' + o.unit : ''), L - 6, y);
    }
    g.textAlign = 'center'; g.textBaseline = 'top';
    const span = x1 - x0, n = Math.max(2, Math.floor(pw / 80));
    for (let i = 0; i <= n; i++) { const t = x0 + span * i / n; g.fillText(span > 86400 * 2 ? new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) : hhmm(t, span < 600), X(t), T + ph + 6); }
    o.series.forEach(s => {
      g.strokeStyle = s.color; g.lineWidth = s.width || 1.6; g.lineJoin = 'round'; g.beginPath();
      let pen = false, prevT = null;
      const gap = s.gap || (span / 120);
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
    return `<li class="${esc(e.severity)}"><span class="sev"></span><div><div class="t">${esc(e.title)}</div>
      <div class="meta">${when}</div>${e.what ? `<div class="what">${esc(e.what)}</div>` : ''}
      ${e.todo ? `<div class="todo"><b>What to do:</b> ${esc(e.todo)}</div>` : ''}</div></li>`;
  }

  function kpiTile(k) {
    const v = k.value == null ? '–' : k.value;
    return `<div class="kpi ${esc(k.verdict || '')}"><div class="name">${esc(k.name)}</div><div class="value">${esc(v)}<small>${k.value == null ? '' : esc(k.unit)}</small></div><div class="help">${esc(k.help)}</div></div>`;
  }

  function renderReport(el, r, opts) {
    opts = opts || {};
    const s = r.session, n = r.network || {};
    const crit = r.incidents.filter(e => e.severity === 'critical' || e.severity === 'warning');
    const other = r.incidents.filter(e => !(e.severity === 'critical' || e.severity === 'warning'));
    const wifi = r.wifi;
    let html = `
    <div class="card"><div class="head"><div class="grade ${esc(r.grade)}">${esc(r.grade)}</div>
      <div><div class="headline">${esc(r.headline)}</div>
      <div class="muted small">${esc(s.name)} · ${esc(s.device)} · ${dt(s.started)} → ${s.ended ? dt(s.ended) : 'still running'} · ${dur(s.monitored)} monitored${s.asleep > 60 ? ' (+' + dur(s.asleep) + ' asleep)' : ''}</div></div></div>
      ${opts.standalone ? '' : `<div class="controls noprint" style="margin-top:12px">
        <a class="btn small" href="/api/sessions/${s.id}/export.html">Download report (HTML)</a>
        <a class="btn small" href="/api/sessions/${s.id}/events.csv">Incidents (CSV)</a>
        <a class="btn small" href="/api/sessions/${s.id}/export.csv">All measurements (CSV)</a>
        <button class="btn small" onclick="window.print()">Print / PDF</button></div>`}
    </div>
    <div class="card"><h2>What's going on</h2><ul class="findings">${r.findings.map(f => `<li class="${f.level}"><b>${esc(f.title)}</b><div>${esc(f.text)}</div>${f.todo ? `<div class="todo">→ ${esc(f.todo)}</div>` : ''}</li>`).join('')}</ul></div>
    <div class="card"><h2>Is it good enough for…</h2><div class="uses">${r.uses.map(u => `<div class="use ${esc(u.rating || '')}"><div>${esc(u.use)}</div><div class="r">${esc(u.rating || 'no data')}</div><div class="muted small">${esc(u.why)}</div></div>`).join('')}</div></div>
    <div class="card"><h2>Key numbers</h2><div class="grid k">${r.kpis.map(kpiTile).join('')}</div></div>
    <div class="card"><h2>Ping and outages over time</h2><canvas class="chart" id="rc-lat"></canvas>
      ${legend([['Internet ping (median)', css('--s1')], ['Router ping', css('--s2')], ['Outage', css('--bad')]])}
      <h3 style="margin-top:14px">Packet loss</h3><canvas class="chart" id="rc-loss" style="height:120px"></canvas></div>
    <div class="card"><h2>Incidents (${crit.length})</h2>${crit.length ? `<ul class="events">${crit.map(eventItem).join('')}</ul>` : '<p class="muted">No problems recorded. 🎉</p>'}
      ${other.length ? `<details style="margin-top:8px"><summary class="muted">Other events (${other.length}): brief hiccups, access point switches, sleep…</summary><ul class="events">${other.map(eventItem).join('')}</ul></details>` : ''}</div>`;
    if (wifi) {
      html += `<div class="card"><h2>Wi-Fi</h2><div class="grid two"><dl class="kv">
        <dt>Network</dt><dd>${esc(wifi.ssid || '–')}</dd>
        <dt>Signal</dt><dd>${wifi.rssi_med != null ? esc(wifi.rssi_med) + ' dBm (' + esc(wifi.signal_words) + '), range ' + esc(wifi.rssi_min) + ' to ' + esc(wifi.rssi_max) : '–'}</dd>
        <dt>Weak signal time</dt><dd>${wifi.weak_pct != null ? esc(wifi.weak_pct) + '%' : '–'}</dd>
        <dt>Link speed</dt><dd>${wifi.rate_med ? esc(wifi.rate_med) + ' Mbps (lowest ' + esc(wifi.rate_min) + ')' : '–'}</dd>
        <dt>Band / channel</dt><dd>${esc((wifi.bands || []).join(', ') || '–')} / ${esc((wifi.channels || []).join(', ') || '–')}</dd>
        <dt>Standard</dt><dd>${esc(wifi.phy || '–')}</dd>
        <dt>Access points used</dt><dd>${esc(wifi.access_points)} (switched ${esc(wifi.roams)} times)</dd>
        <dt>Disconnects</dt><dd>${esc(wifi.disconnects)}</dd></dl>
        <div><canvas class="chart" id="rc-wifi" style="height:160px"></canvas>${legend([['Signal (dBm)', css('--s1')]])}</div></div></div>`;
    }
    const sp = r.speedtests || [];
    html += `<div class="card"><h2>Speed tests</h2>${sp.length ? `<table class="list"><tr><th>Time</th><th>Download</th><th>Upload</th><th>Ping idle → busy</th><th>Bufferbloat</th></tr>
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
      if (c3 && wifi) chart(c3, { unit: 'dBm', min: -95, max: -30, series: [{ data: wifi.series.map(p => [p[0], p[1]]), color: css('--s1'), gap: 60 }] });
    };
    draw();
    if (!el._resizeBound) { el._resizeBound = true; window.addEventListener('resize', () => { if (el.isConnected && el.offsetParent && el._draw) el._draw(); }); }
    el._draw = draw;
  }

  window.NM = { esc, css, chart, legend, eventItem, kpiTile, dur, dt, hhmm };
  window.renderReport = renderReport;
})();
