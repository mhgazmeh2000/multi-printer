/**
 * @file:   web/static/js/sensors-dashboard.js
 * @brief:  Page controller for /sensors — wires the API to the UI components (static/js/ui/components.js).
 * @details Layers:  api (HTTP)  →  state (plain object)  →  view (components, patched via update()).
 *          Live data refreshes every POLL_INT seconds; history + OID profile refresh every 5 min.
 * @apis:   GET /api/printers · GET /api/stats/sensor/daily?ip=&days=30 · GET /api/scan/oids/<ip>
 */
(function () {
  'use strict';
  const { h, clear, fmt, Chip, StatCard, KeyValue, DataTable, AlertsPanel, DualAxisChart, PanelGrid } = window.UI;

  const LIMITS = {                       // allowed ranges — edit to taste
    temperature: { min: 18, max: 27, scale: { min: 10, max: 40 }, label: 'دما', unit: '°C' },
    humidity:    { min: 30, max: 60, scale: { min: 0, max: 100 }, label: 'رطوبت', unit: '%' },
  };
  const HISTORY_DAYS = 30, SLOW_MS = 5 * 60 * 1000, LS_IP = 'sensors-dash-ip', LS_ORDER = 'sensors-dash-order';
  const POLL_MS = (Number(window.POLL_INT) || 30) * 1000;

  /* ───────── api ───────── */
  const request = window.apiFetch || ((u, o) => fetch(u, { credentials: 'same-origin', ...(o || {}) }));
  async function getJson(url, optional) {
    const r = await request(url, { cache: 'no-store' });
    if (!r.ok) { if (optional) return null; throw new Error(`${url} → ${r.status}`); }
    return r.json();
  }
  const api = {
    sensors: async () => { const j = await getJson('/api/printers'); return (Array.isArray(j) ? j : (j.printers || [])).filter((p) => p.device_type === 'sensor'); },
    history: (ip) => getJson(`/api/stats/sensor/daily?ip=${encodeURIComponent(ip)}&days=${HISTORY_DAYS}`, true),
    oids:    (ip) => getJson(`/api/scan/oids/${encodeURIComponent(ip)}`, true),
  };

  /* ───────── state ───────── */
  const state = { sensors: [], ip: null, live: null, prev: null, view: null, slowAt: 0, oid: { active: 0, inactive: 0, total: 0 } };
  const reading = (d, kind, port) => ((d && d.sensor_readings) || []).find((r) => r.kind === kind && r.port === port);
  const portsOf = (d) => [...new Set(((d && d.sensor_readings) || []).map((r) => r.port))].sort((a, b) => a - b);

  /* ───────── OID row helpers ───────── */
  function oidValue(key, raw) {
    if (/^sensor_(temp|hum)\d$/.test(key)) return fmt.num(raw / 10) + (key.includes('temp') ? ' °C' : ' %');
    if (key === 'sys_uptime') return fmt.ticks(raw);
    if (/_st$/.test(key)) return raw === '1' ? 'عادی (۱)' : String(raw);
    return String(raw);
  }

  /* ───────── view ───────── */
  const mount = document.getElementById('sensors-root');

  function buildView(sensor) {
    clear(mount);
    const ports = portsOf(sensor);

    const chips = { online: Chip({ label: 'وضعیت', value: '—' }), ip: Chip({ label: 'آی‌پی', value: '—', ltr: true }),
      poll: Chip({ label: 'آخرین poll', value: '—' }), ms: Chip({ label: 'پاسخ', value: '—', ltr: true }) };
    const select = h('select', { class: 'ui-select', 'aria-label': 'انتخاب سنسور', onChange: (e) => selectSensor(e.target.value) });
    const title = h('h1', null, '');
    const resetBtn = h('button', { class: 'ui-btn', type: 'button', title: 'عنوان هر پنل را بگیرید و بکشید' }, 'بازنشانی چیدمان');
    const bar = h('div', { class: 'ui-toolbar' }, title,
      h('div', { class: 'ui-toolbar__group' }, select, ...Object.values(chips).map((c) => c.el), resetBtn));

    const panels = {};
    const defaultOrder = [];
    ['temperature', 'humidity'].forEach((kind) => ports.forEach((p) => {
      const L = LIMITS[kind], id = `${kind}-${p}`;
      panels[id] = StatCard({ id, title: `${L.label} · پورت ${fmt.num(p, 0)}`, limits: L, scale: L.scale });
      defaultOrder.push(id);
    }));
    panels.chart = DualAxisChart({ id: 'chart', title: 'دما و رطوبت — میانگین روزانه', hint: `${fmt.num(HISTORY_DAYS, 0)} روز اخیر`, span: 8,
      series: [{ key: 'temperature', label: 'دما', unit: '°C', limits: LIMITS.temperature }, { key: 'humidity', label: 'رطوبت', unit: '%', limits: LIMITS.humidity }] });
    panels.info = KeyValue({ id: 'info', title: 'مشخصات دستگاه', span: 4 });
    panels.oids = DataTable({ id: 'oids', title: 'OIDهای پایش‌شده', span: 8, columns: [
      { label: '', render: (r) => h('span', { class: 'ui-dot' + (r.active ? '' : ' ui-dot--bad') }) },
      { label: 'شرح', render: (r) => r.description },
      { label: 'OID', num: true, mono: true, render: (r) => r.oid },
      { label: 'مقدار خام', num: true, mono: true, render: (r) => String(r.last_value ?? '') },
      { label: 'مقدار', render: (r) => /^sensor_(temp|hum)\d$/.test(r.key) ? h('span', { class: 'ui-ltr' }, oidValue(r.key, r.last_value)) : oidValue(r.key, r.last_value) }] });
    panels.alerts = AlertsPanel({ id: 'alerts', title: 'هشدارها و وضعیت OID', span: 4 });
    defaultOrder.push('chart', 'info', 'oids', 'alerts');

    const grid = PanelGrid({ storageKey: `${LS_ORDER}:${ports.join('-')}`, panels, defaultOrder });
    resetBtn.addEventListener('click', grid.reset);
    mount.append(bar, grid.el);
    return { title, select, chips, panels, ports };
  }

  function fillSelect(v) {
    clear(v.select);
    state.sensors.forEach((s) => v.select.appendChild(h('option', { value: s.ip, selected: s.ip === state.ip }, `${s.nickname || s.name || s.ip} (${s.ip})`)));
    v.select.style.display = state.sensors.length > 1 ? '' : 'none';
  }

  function paintLive(v) {
    const d = state.live; if (!d) return;
    v.title.textContent = d.nickname || d.name || d.ip;
    v.chips.online.update({ value: d.online ? 'آنلاین' : 'آفلاین', tone: d.online ? 'ok' : 'bad' });
    v.chips.ip.update({ value: d.ip }); v.chips.poll.update({ value: fmt.time(d.last_poll) });
    v.chips.ms.update({ value: `${fmt.num(d.poll_ms, 0)} ms` });
    v.ports.forEach((p) => ['temperature', 'humidity'].forEach((kind) => {
      const r = reading(d, kind, p), pr = reading(state.prev, kind, p);
      v.panels[`${kind}-${p}`].update({ value: r && r.value, unit: r && r.unit, prev: pr && pr.value, active: !!r && r.status === 'active' });
    }));
    const dev = d.device || {};
    v.panels.alerts.update({ ...state.oid, alerts: d.alerts || [] });
    v.panels.info.update([['مدل', dev.model || '—', true], ['فریم‌ور', dev.firmware || '—', true], ['سریال', dev.serial || '—', true], ['آی‌پی', d.ip, true],
      ['مدت روشن بودن', dev.uptime_str || '—', true], ['زمان پاسخ آخرین poll', `${fmt.num(d.poll_ms, 0)} میلی‌ثانیه`], ['آخرین poll', fmt.time(d.last_poll, { dateStyle: 'medium', timeStyle: 'medium' })]]);
  }

  async function paintSlow(v) {
    const ip = state.ip;
    const [hist, oid] = await Promise.all([api.history(ip).catch(() => null), api.oids(ip).catch(() => null)]);
    if (ip !== state.ip) return;                                   // user switched sensor meanwhile
    v.panels.chart.update(hist && { dates: hist.dates, values: { temperature: hist.avg_temperature, humidity: hist.avg_humidity } });
    const rows = oid ? Object.entries(oid.oids || {}).map(([key, o]) => ({ key, ...o })) : [];
    v.panels.oids.update(rows);
    v.panels.oids.setHint(oid ? `${fmt.num(oid.oid_active, 0)} فعال از ${fmt.num(oid.oid_total, 0)}` : 'پروفایل OID یافت نشد');
    state.oid = { active: oid ? oid.oid_active : 0, inactive: oid ? oid.oid_inactive : 0, total: oid ? oid.oid_total : 0 };
    v.panels.alerts.update({ ...state.oid, alerts: (state.live && state.live.alerts) || [] });
    state.slowAt = Date.now();
  }

  /* ───────── flow ───────── */
  async function refresh() {
    try {
      state.sensors = await api.sensors();
      if (!state.sensors.length) { clear(mount); mount.appendChild(h('div', { class: 'ui-empty' }, 'سنسوری تعریف نشده است.')); state.view = null; return; }
      if (!state.sensors.some((s) => s.ip === state.ip)) state.ip = state.sensors[0].ip;
      const next = state.sensors.find((s) => s.ip === state.ip);
      const rebuild = !state.view || state.view.ports.join() !== portsOf(next).join();
      state.prev = state.live && state.live.ip === next.ip ? state.live : null;
      state.live = next;
      if (rebuild) { state.view = buildView(next); fillSelect(state.view); state.slowAt = 0; }
      paintLive(state.view);
      if (Date.now() - state.slowAt > SLOW_MS) await paintSlow(state.view);
    } catch (e) { console.error('sensors refresh failed', e); }
  }
  function selectSensor(ip) {
    state.ip = ip; state.live = null; state.prev = null; state.view = null; state.oid = { active: 0, inactive: 0, total: 0 };
    try { localStorage.setItem(LS_IP, ip); } catch (_) { /* ignore */ }
    refresh();
  }

  try { state.ip = localStorage.getItem(LS_IP); } catch (_) { /* ignore */ }
  refresh();
  setInterval(refresh, POLL_MS);
})();
