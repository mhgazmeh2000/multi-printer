/**
 * @file:   web/static/js/ui/components.js
 * @brief:  Small component library (factory pattern) for the glass-lite monitoring UI.
 * @details Every factory returns a "component object":  { el, update(props), ...methods }.
 *          - el      : the root DOM node (build once, insert once)
 *          - update  : patch the SAME node with new data (so polling never rebuilds the DOM,
 *                      and hover / drag state survive refreshes)
 *          All text goes through textContent / text nodes, never innerHTML → no XSS from
 *          printer names, OID descriptions, alert texts, etc.
 * @deps:   optional global Sortable (already shipped in static/js/Sortable.min.js)
 * @exports window.UI
 */
(function (global) {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';

  /* ───────────── DOM helpers ───────────── */
  function create(ns, tag, props, kids) {
    const el = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') el.setAttribute('class', v);
      else if (k === 'text') el.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    append(el, kids);
    return el;
  }
  function append(el, kids) {
    for (const c of kids || []) {
      if (c == null || c === false) continue;
      if (Array.isArray(c)) append(el, c);
      else el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
    }
  }
  const h   = (tag, props, ...kids) => create(null, tag, props, kids);
  const svg = (tag, props, ...kids) => create(SVG_NS, tag, props, kids);
  const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };

  /* ───────────── Formatting ───────────── */
  const fmt = {
    num: (n, d = 1) => (n == null || Number.isNaN(Number(n))) ? '—'
      : Number(n).toLocaleString('fa-IR', { minimumFractionDigits: d, maximumFractionDigits: d }),
    time: (iso, o = { timeStyle: 'medium' }) => iso ? new Date(iso).toLocaleString('fa-IR', { timeZone: 'Asia/Tehran', ...o }) : '—',
    date: (iso, o = { dateStyle: 'medium' }) => iso ? new Date(iso).toLocaleDateString('fa-IR', o) : '—',
    ticks: (t) => { const s = Math.floor(Number(t) / 100); return `${fmt.num(Math.floor(s / 3600), 0)} ساعت و ${fmt.num(Math.floor(s % 3600 / 60), 0)} دقیقه`; },
  };

  /** ok | warn | bad for a value against {min,max}; warn = inner 10% margin of the band edge. */
  function tone(value, limits) {
    if (value == null || !limits) return 'ok';
    if (value < limits.min || value > limits.max) return 'bad';
    const m = (limits.max - limits.min) * 0.1;
    return (value < limits.min + m || value > limits.max - m) ? 'warn' : 'ok';
  }

  /* ───────────── Chip ───────────── */
  function Chip({ label, value, tone: t, ltr = false }) {
    const b = h('b', { class: ltr ? 'ui-ltr' : '' }, value);
    const el = h('span', { class: 'ui-chip' }, label ? label + ' ' : null, b);
    const api = {
      el,
      update(p) {
        if ('value' in p) b.textContent = p.value;
        if ('tone' in p) el.className = 'ui-chip' + (p.tone ? ' ui-chip--' + p.tone : '');
      },
    };
    api.update({ tone: t });
    return api;
  }

  /* ───────────── Panel ───────────── */
  function Panel({ id, title, hint = '', span = 4, body, flush = false }) {
    const hintEl = h('small', { class: 'ui-panel__hint' }, hint);
    const bodyEl = h('div', { class: 'ui-panel__body' + (flush ? ' ui-panel__body--flush' : '') });
    const titleEl = h('h2', { class: 'ui-panel__title' }, title);
    const el = h('section', { class: `ui-panel ui-span-${span}`, 'data-id': id },
      h('header', { class: 'ui-panel__head' }, titleEl, hintEl), bodyEl);
    const api = {
      id, el, bodyEl,
      setTitle: (t) => { titleEl.textContent = t; },
      setHint:  (t) => { hintEl.textContent = t || ''; },
      setBody:  (...nodes) => { clear(bodyEl); append(bodyEl, nodes); },
    };
    if (body) api.setBody(body);
    return api;
  }

  /* ───────────── StatCard (a Panel with a big value + meter) ───────────── */
  function StatCard({ id, title, limits, scale }) {
    const valueEl = h('span'); const unitEl = h('span', { class: 'ui-stat__unit' });
    const deltaEl = h('div', { class: 'ui-stat__delta' });
    const zone = h('i', { class: 'ui-meter__zone' }); const pin = h('u', { class: 'ui-meter__pin', style: { textDecoration: 'none' } });
    const stat = h('div', { class: 'ui-stat' },
      h('div', { class: 'ui-stat__value' }, valueEl, unitEl), deltaEl, h('div', { class: 'ui-meter' }, zone, pin));
    const panel = Panel({ id, title, span: 3, body: stat });
    const pct = (v) => Math.min(100, Math.max(0, (v - scale.min) / (scale.max - scale.min) * 100));
    zone.style.right = pct(limits.min) + '%'; zone.style.width = (pct(limits.max) - pct(limits.min)) + '%';
    return Object.assign(panel, {
      update({ value, unit, prev, active = true }) {
        if (!active || value == null) {
          valueEl.textContent = '—'; unitEl.textContent = ''; deltaEl.textContent = 'سنسور غیرفعال';
          deltaEl.className = 'ui-stat__delta'; stat.className = 'ui-stat ui-stat--bad'; pin.style.display = 'none'; panel.setHint('غیرفعال'); return;
        }
        valueEl.textContent = fmt.num(value); unitEl.textContent = unit || '';
        stat.className = 'ui-stat ui-stat--' + tone(value, limits);
        const d = prev == null ? 0 : +(value - prev).toFixed(1);
        deltaEl.className = 'ui-stat__delta' + (d > 0 ? ' ui-stat__delta--up' : d < 0 ? ' ui-stat__delta--down' : '');
        deltaEl.textContent = d === 0 ? 'بدون تغییر' : `${d > 0 ? '▲' : '▼'} ${fmt.num(Math.abs(d))} نسبت به نمونهٔ قبل`;
        pin.style.display = ''; pin.style.right = pct(value) + '%'; panel.setHint('فعال');
      },
    });
  }

  /* ───────────── KeyValue / DataTable ───────────── */
  function KeyValue({ id, title, hint, span = 4 }) {
    const tbody = h('tbody'); const panel = Panel({ id, title, hint, span, flush: true, body: h('table', { class: 'ui-table ui-kv' }, tbody) });
    return Object.assign(panel, {
      update(rows) { clear(tbody); rows.forEach(([k, v, ltr]) => tbody.appendChild(h('tr', null, h('td', null, k), h('td', null, ltr ? h('span', { class: 'ui-ltr' }, v) : v)))); },
    });
  }

  /** columns: [{label, render(row)→node|string, num?:bool, mono?:bool}] */
  function DataTable({ id, title, hint, span = 8, columns }) {
    const tbody = h('tbody');
    const thead = h('thead', null, h('tr', null, columns.map((c) => h('th', null, c.label))));
    const panel = Panel({ id, title, hint, span, flush: true, body: h('div', { class: 'ui-scroll' }, h('table', { class: 'ui-table' }, thead, tbody)) });
    return Object.assign(panel, {
      update(rows) {
        clear(tbody);
        rows.forEach((r) => tbody.appendChild(h('tr', null, columns.map((c) =>
          h('td', { class: (c.num ? 'is-num ' : '') + (c.mono ? 'ui-mono' : '') }, c.render(r))))));
      },
    });
  }

  /* ───────────── Summary + alerts panel ───────────── */
  function AlertsPanel({ id, title, span = 4 }) {
    const trio = h('div', { class: 'ui-trio' }); const list = h('div');
    const panel = Panel({ id, title, span, flush: true, body: [h('div', { class: 'ui-panel__body' }, trio), list] });
    const cell = (l, v, ok) => h('div', null, h('span', null, l), h('b', { class: ok ? 'is-ok' : '' }, fmt.num(v, 0)));
    return Object.assign(panel, {
      update({ active, inactive, total, alerts }) {
        panel.setHint(`${fmt.num(alerts.length, 0)} هشدار`);
        clear(trio); append(trio, [cell('OID فعال', active, true), cell('غیرفعال', inactive), cell('کل', total)]);
        clear(list);
        if (!alerts.length) list.appendChild(h('div', { class: 'ui-empty' }, h('span', { class: 'ui-dot' }), 'هشدار فعالی وجود ندارد'));
        else list.appendChild(h('table', { class: 'ui-table' }, h('tbody', null, alerts.map((a) =>
          h('tr', null, h('td', null, h('span', { class: 'ui-dot ui-dot--bad' }), typeof a === 'string' ? a : (a.message || JSON.stringify(a))))))));
      },
    });
  }

  /* ───────────── DualAxisChart ─────────────
   * series: [{key,label,unit,limits:{min,max}}]  (exactly two: left axis = a, right axis = b)
   * update({dates:[iso...], values:{[key]: (number|null)[]}})  → null = gap                */
  function DualAxisChart({ id, title, hint, span = 8, series }) {
    const W = 640, H = 240, M = { l: 44, r: 44, t: 14, b: 28 }, IW = W - M.l - M.r, IH = H - M.t - M.b;
    const root = svg('svg', { viewBox: `0 0 ${W} ${H}` });
    const tip = h('div', { class: 'ui-tip' }); const legend = h('div', { class: 'ui-legend' });
    const wrap = h('div', { class: 'ui-chart' }, root, tip);
    const panel = Panel({ id, title, hint, span, body: [wrap, legend] });
    let S = null, data = null, cur, pa, pb;

    const range = (arr, L) => { const ns = arr.filter((v) => v != null); const lo = Math.min(...ns, L.min), hi = Math.max(...ns, L.max), p = (hi - lo) * .08; return [lo - p, hi + p]; };
    function scales() {
      const n = data.dates.length, [al, ah] = range(data.values[series[0].key], series[0].limits), [bl, bh] = range(data.values[series[1].key], series[1].limits);
      return { n, al, ah, bl, bh, X: (i) => M.l + (n > 1 ? i / (n - 1) : .5) * IW,
        Ya: (v) => M.t + (1 - (v - al) / (ah - al)) * IH, Yb: (v) => M.t + (1 - (v - bl) / (bh - bl)) * IH };
    }
    const path = (vals, Y) => { let d = '', pen = false; vals.forEach((v, i) => { if (v == null) { pen = false; return; } d += `${pen ? 'L' : 'M'}${S.X(i).toFixed(1)} ${Y(v).toFixed(1)}`; pen = true; }); return d; };

    function draw() {
      clear(root); S = scales();
      const [A, B] = series, va = data.values[A.key], vb = data.values[B.key];
      root.appendChild(svg('rect', { class: 'ui-chart__band', x: M.l, y: S.Ya(A.limits.max), width: IW, height: S.Ya(A.limits.min) - S.Ya(A.limits.max) }));
      for (let i = 0; i <= 4; i++) {
        const y = M.t + IH * i / 4;
        root.appendChild(svg('line', { class: 'ui-chart__grid', x1: M.l, x2: W - M.r, y1: y, y2: y }));
        root.appendChild(svg('text', { class: 'ui-chart__label ui-chart__label--a', x: M.l - 6, y: y + 4, 'text-anchor': 'end' }, Math.round(S.ah - (S.ah - S.al) * i / 4) + (A.unit === '°C' ? '°' : '')));
        root.appendChild(svg('text', { class: 'ui-chart__label ui-chart__label--b', x: W - M.r + 6, y: y + 4 }, Math.round(S.bh - (S.bh - S.bl) * i / 4) + (B.unit === '%' ? '%' : '')));
      }
      [B.limits.min, B.limits.max].forEach((v) => root.appendChild(svg('line', { class: 'ui-chart__limit', x1: M.l, x2: W - M.r, y1: S.Yb(v), y2: S.Yb(v) })));
      data.dates.forEach((d, i) => {
        if (i % 5 === 0) root.appendChild(svg('text', { class: 'ui-chart__label', x: S.X(i), y: H - 8, 'text-anchor': 'middle' }, fmt.date(d, { month: 'numeric', day: 'numeric' })));
        if (va[i] == null && vb[i] == null) root.appendChild(svg('line', { class: 'ui-chart__gap', x1: S.X(i), x2: S.X(i), y1: M.t, y2: M.t + IH }));
      });
      root.appendChild(svg('path', { class: 'ui-line ui-line--b', d: path(vb, S.Yb) }));
      root.appendChild(svg('path', { class: 'ui-line ui-line--a', d: path(va, S.Ya) }));
      cur = svg('line', { class: 'ui-chart__cursor', y1: M.t, y2: M.t + IH, style: { display: 'none' } });
      pa = svg('circle', { class: 'ui-pt--a', r: 4, style: { display: 'none' } }); pb = svg('circle', { class: 'ui-pt--b', r: 4, style: { display: 'none' } });
      root.append(cur, pa, pb);
      legendRows();
    }
    function legendRows() {
      clear(legend);
      series.forEach((s, idx) => {
        const ns = data.values[s.key].filter((v) => v != null); if (!ns.length) return;
        const avg = ns.reduce((a, b) => a + b, 0) / ns.length;
        legend.appendChild(h('span', null, h('i', { class: idx ? 'b' : 'a' }), `${s.label}: کمینه `, h('b', null, fmt.num(Math.min(...ns))), ' · میانگین ', h('b', null, fmt.num(avg)), ' · بیشینه ', h('b', null, fmt.num(Math.max(...ns)))));
      });
      const gaps = data.dates.filter((_, i) => data.values[series[0].key][i] == null).length;
      legend.appendChild(h('span', null, 'روز بدون داده ', h('b', null, fmt.num(gaps, 0))));
    }

    root.addEventListener('mousemove', (e) => {
      if (!S) return;
      const r = root.getBoundingClientRect(), x = (e.clientX - r.left) / r.width * W;
      const i = Math.max(0, Math.min(S.n - 1, Math.round((x - M.l) / IW * (S.n - 1)))), px = S.X(i);
      const va = data.values[series[0].key][i], vb = data.values[series[1].key][i];
      cur.setAttribute('x1', px); cur.setAttribute('x2', px); cur.style.display = '';
      const put = (c, y) => { if (y == null) c.style.display = 'none'; else { c.setAttribute('cx', px); c.setAttribute('cy', y); c.style.display = ''; } };
      put(pa, va == null ? null : S.Ya(va)); put(pb, vb == null ? null : S.Yb(vb));
      const line = (s, v, c) => h('div', { style: { color: `var(--ui-series-${c})`, fontWeight: 600 } }, `${s.label}: ${v == null ? 'بدون داده' : fmt.num(v) + ' ' + s.unit}`);
      clear(tip); append(tip, [h('div', null, fmt.date(data.dates[i])), line(series[0], va, 'a'), line(series[1], vb, 'b')]);
      tip.style.display = 'block'; tip.style.left = Math.min(px / W * r.width + 12, r.width - 150) + 'px';
    });
    root.addEventListener('mouseleave', () => { tip.style.display = 'none'; [cur, pa, pb].forEach((n) => n && (n.style.display = 'none')); });

    return Object.assign(panel, {
      update(next) {
        const ok = next && next.dates && next.dates.length > 1 && series.every((s) => (next.values[s.key] || []).some((v) => v != null));
        if (!ok) { data = null; S = null; clear(root); clear(legend); legend.appendChild(h('span', null, 'داده‌ای برای نمایش وجود ندارد')); return; }
        data = next; draw();
      },
    });
  }

  /* ───────────── PanelGrid: ordered, drag-sortable, order persisted ───────────── */
  function PanelGrid({ storageKey, panels, defaultOrder }) {
    const el = h('main', { class: 'ui-grid' });
    const ids = () => defaultOrder.filter((id) => panels[id]);
    const load = () => { try { const o = JSON.parse(localStorage.getItem(storageKey)); if (Array.isArray(o)) return o.filter((id) => panels[id]).concat(ids().filter((id) => !o.includes(id))); } catch (_) { /* ignore */ } return ids(); };
    const save = () => { try { localStorage.setItem(storageKey, JSON.stringify([...el.children].map((c) => c.dataset.id))); } catch (_) { /* ignore */ } };
    const place = (order) => order.forEach((id) => el.appendChild(panels[id].el));
    place(load());
    if (global.Sortable) global.Sortable.create(el, { handle: '.ui-panel__head', animation: 0, ghostClass: 'ui-panel--ghost', onEnd: save });
    return { el, reset() { try { localStorage.removeItem(storageKey); } catch (_) { /* ignore */ } place(ids()); } };
  }


  /* shared toast / confirm / prompt (no native dialogs) */
  function showToast(message, type) {
    let el = document.getElementById('toast');
    if (!el) { el = h('div', { id: 'toast' }); document.body.appendChild(el); }
    const clsMap = { success: 's', error: 'e', warning: 'w', warn: 'w', info: '' };
    el.textContent = message;
    el.className = 'show ' + (clsMap[type] || type || '');
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.className = ''; }, 3000);
  }
  function showConfirm(message) {
    return new Promise((resolve) => {
      const overlay = h('div', { class: 'ui-modal-overlay', style: { display: 'flex' } });
      const modal = h('div', { class: 'ui-modal', role: 'dialog', 'aria-modal': 'true' });
      const body = h('div', { class: 'ui-modal__body' }, message);
      const footer = h('div', { class: 'ui-modal__footer' });
      const cancelBtn = h('button', { class: 'ui-btn ui-btn--ghost', type: 'button' }, 'انصراف');
      const okBtn = h('button', { class: 'ui-btn ui-btn--primary', type: 'button' }, 'تأیید');
      footer.appendChild(cancelBtn); footer.appendChild(okBtn);
      modal.appendChild(body); modal.appendChild(footer);
      overlay.appendChild(modal);
      document.body.appendChild(overlay);
      const cleanup = (val) => { overlay.remove(); resolve(val); };
      cancelBtn.addEventListener('click', () => cleanup(false));
      okBtn.addEventListener('click', () => cleanup(true));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(false); });
    });
  }
  function showPrompt(message, defaultValue) {
    return new Promise((resolve) => {
      const overlay = h('div', { class: 'ui-modal-overlay', style: { display: 'flex' } });
      const modal = h('div', { class: 'ui-modal', role: 'dialog', 'aria-modal': 'true' });
      const body = h('div', { class: 'ui-modal__body' });
      body.appendChild(document.createTextNode(message || ''));
      const input = h('input', { class: 'ui-input', type: 'text' });
      if (defaultValue != null) input.value = defaultValue;
      body.appendChild(input);
      const footer = h('div', { class: 'ui-modal__footer' });
      const cancelBtn = h('button', { class: 'ui-btn ui-btn--ghost', type: 'button' }, 'انصراف');
      const okBtn = h('button', { class: 'ui-btn ui-btn--primary', type: 'button' }, 'تأیید');
      footer.appendChild(cancelBtn); footer.appendChild(okBtn);
      modal.appendChild(body); modal.appendChild(footer);
      overlay.appendChild(modal);
      document.body.appendChild(overlay);
      input.focus();
      const cleanup = (val) => { overlay.remove(); resolve(val); };
      cancelBtn.addEventListener('click', () => cleanup(null));
      okBtn.addEventListener('click', () => cleanup(input.value));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(null); });
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') cleanup(input.value); if (e.key === 'Escape') cleanup(null); });
    });
  }
  function showAlert(message, type) { showToast(message, type || 'info'); }
  global.showToast = global.showToast || showToast;
  global.showConfirm = showConfirm;
  global.showPrompt = showPrompt;
  global.showAlert = showAlert;


  /* shared toast / confirm / prompt (no native dialogs) */
  function showToast(message, type) {
    let el = document.getElementById('toast');
    if (!el) { el = h('div', { id: 'toast' }); document.body.appendChild(el); }
    const clsMap = { success: 's', error: 'e', warning: 'w', warn: 'w', info: '' };
    el.textContent = message;
    el.className = 'show ' + (clsMap[type] || type || '');
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.className = ''; }, 3000);
  }
  function showConfirm(message) {
    return new Promise((resolve) => {
      const overlay = h('div', { class: 'ui-modal-overlay', style: { display: 'flex' } });
      const modal = h('div', { class: 'ui-modal', role: 'dialog', 'aria-modal': 'true' });
      const body = h('div', { class: 'ui-modal__body' }, message);
      const footer = h('div', { class: 'ui-modal__footer' });
      const cancelBtn = h('button', { class: 'ui-btn ui-btn--ghost', type: 'button' }, 'انصراف');
      const okBtn = h('button', { class: 'ui-btn ui-btn--primary', type: 'button' }, 'تأیید');
      footer.appendChild(cancelBtn); footer.appendChild(okBtn);
      modal.appendChild(body); modal.appendChild(footer);
      overlay.appendChild(modal);
      document.body.appendChild(overlay);
      const cleanup = (val) => { overlay.remove(); resolve(val); };
      cancelBtn.addEventListener('click', () => cleanup(false));
      okBtn.addEventListener('click', () => cleanup(true));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(false); });
    });
  }
  function showPrompt(message, defaultValue) {
    return new Promise((resolve) => {
      const overlay = h('div', { class: 'ui-modal-overlay', style: { display: 'flex' } });
      const modal = h('div', { class: 'ui-modal', role: 'dialog', 'aria-modal': 'true' });
      const body = h('div', { class: 'ui-modal__body' });
      body.appendChild(document.createTextNode(message || ''));
      const input = h('input', { class: 'ui-input', type: 'text' });
      if (defaultValue != null) input.value = defaultValue;
      body.appendChild(input);
      const footer = h('div', { class: 'ui-modal__footer' });
      const cancelBtn = h('button', { class: 'ui-btn ui-btn--ghost', type: 'button' }, 'انصراف');
      const okBtn = h('button', { class: 'ui-btn ui-btn--primary', type: 'button' }, 'تأیید');
      footer.appendChild(cancelBtn); footer.appendChild(okBtn);
      modal.appendChild(body); modal.appendChild(footer);
      overlay.appendChild(modal);
      document.body.appendChild(overlay);
      input.focus();
      const cleanup = (val) => { overlay.remove(); resolve(val); };
      cancelBtn.addEventListener('click', () => cleanup(null));
      okBtn.addEventListener('click', () => cleanup(input.value));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(null); });
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') cleanup(input.value); if (e.key === 'Escape') cleanup(null); });
    });
  }
  function showAlert(message, type) { showToast(message, type || 'info'); }
  global.showToast = global.showToast || showToast;
  global.showConfirm = showConfirm;
  global.showPrompt = showPrompt;
  global.showAlert = showAlert;

  // ── Central reusable table sorting (static + dynamically rendered tables) ──
  // One contract for every table in the app:
  //   state = { key: '<column>', order: 'asc' | 'desc' }
  //   TableSort.headerHtml(key, label, state, { onclick }) → <th data-sort=...>
  //   TableSort.toggle(state, key) alternates DESC/ASC for the active column.
  //   TableSort.init(table, onSort) binds static headers (users, SMS history).
  //   TableSort.query(state) builds the sort_by/sort_order query string.
  // The server does the real sorting; the UI only shows the returned order and
  // the indicator (CSS is-sort-asc / is-sort-desc + aria-sort).
  const sortState = new WeakMap();
  function sortStateOf(el) { return sortState.get(el) || { key: null, order: null }; }
  function updateSortIndicators(el, key, order) {
    el.querySelectorAll('th[data-sort]').forEach((th) => {
      th.classList.add('ui-sortable');
      const active = th.getAttribute('data-sort') === key;
      th.classList.toggle('is-sort-asc', active && order === 'asc');
      th.classList.toggle('is-sort-desc', active && order === 'desc');
      th.setAttribute('aria-sort', active ? (order === 'asc' ? 'ascending' : 'descending') : 'none');
    });
  }
  const TableSort = {
    toggle(state, key, firstOrder) {
      const prev = state || {};
      const first = firstOrder || 'desc';
      let order;
      if (prev.key === key) order = prev.order === 'desc' ? 'asc' : 'desc';
      else order = first;
      return { key, order };
    },
    headerHtml(key, label, state, opts) {
      const active = Boolean(state && state.key === key);
      const order = active ? (state.order || 'desc') : null;
      const cls = 'ui-sortable' + (active ? (order === 'asc' ? ' is-sort-asc' : ' is-sort-desc') : '');
      const aria = active ? (order === 'asc' ? 'ascending' : 'descending') : 'none';
      const click = (opts && opts.onclick) || '';
      const onclickAttr = click ? ` onclick="${click}"` : '';
      const keyAttr = click ? ` onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click();}"` : '';
      return `<th class="${cls}" data-sort="${key}" aria-sort="${aria}" tabindex="0"${onclickAttr}${keyAttr}>${label}</th>`;
    },
    query(state, byParam, orderParam) {
      if (!state || !state.key) return '';
      const params = new URLSearchParams();
      params.set(byParam || 'sort_by', state.key);
      params.set(orderParam || 'sort_order', state.order || 'desc');
      return params.toString();
    },
  };
  function initSortableTable(table, onSort, opts) {
    const el = typeof table === 'string' ? document.querySelector(table) : table;
    if (!el || el.__tableSortBound) return;
    el.__tableSortBound = true;
    if (opts && opts.state) sortState.set(el, opts.state);
    const activate = (th) => {
      const key = th.getAttribute('data-sort');
      const next = TableSort.toggle(sortStateOf(el), key, opts && opts.firstOrder);
      sortState.set(el, next);
      updateSortIndicators(el, next.key, next.order);
      if (typeof onSort === 'function') onSort(next.key, next.order);
    };
    el.addEventListener('click', (e) => {
      const th = e.target.closest && e.target.closest('th[data-sort]');
      if (th && el.contains(th)) activate(th);
    });
    el.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const th = e.target.closest && e.target.closest('th[data-sort]');
      if (th && el.contains(th)) { e.preventDefault(); activate(th); }
    });
    el.querySelectorAll('th[data-sort]').forEach((th) => {
      th.classList.add('ui-sortable');
      if (!th.hasAttribute('tabindex')) th.setAttribute('tabindex', '0');
    });
  }
  /* ───────────── Tabs (accessible, keyboard + persisted) ─────────────
     Markup contract: container [data-ui-tabs] with buttons
     [role="tab"][data-tab="key"] and panels [role="tabpanel"][data-tab-panel="key"].
     Active tab is kept in localStorage and the URL hash (#tab-<key>) so a reload restores it. */
  function initTabs(root, opts) {
    opts = opts || {};
    const el = typeof root === 'string' ? document.querySelector(root) : root;
    if (!el) return null;
    if (el.__uiTabs) return el.__uiTabs;
    const tabs = Array.from(el.querySelectorAll('[role="tab"][data-tab]'));
    const panels = Array.from(el.querySelectorAll('[role="tabpanel"][data-tab-panel]'));
    const keys = tabs.map((t) => t.dataset.tab);
    if (!keys.length) return null;
    const persistKey = opts.persistKey || el.dataset.persist || '';
    const storageKey = persistKey ? 'ui.tabs.' + persistKey : '';
    const keyFromHash = () => {
      try {
        const h = String(global.location.hash || '').replace(/^#/, '');
        return h.indexOf('tab-') === 0 ? h.slice(4) : '';
      } catch (_) { return ''; }
    };
    const readStored = () => {
      const fromHash = keyFromHash();
      if (fromHash && keys.includes(fromHash)) return fromHash;
      if (storageKey) {
        try {
          const saved = global.localStorage.getItem(storageKey);
          if (saved && keys.includes(saved)) return saved;
        } catch (_) { /* storage blocked */ }
      }
      return null;
    };
    const writeStored = (key) => {
      if (storageKey) { try { global.localStorage.setItem(storageKey, key); } catch (_) { /* ignore */ } }
      try {
        if (keyFromHash() !== key && global.history && global.history.replaceState) {
          global.history.replaceState(null, '', '#tab-' + key);
        }
      } catch (_) { /* ignore */ }
    };
    const apply = (key) => {
      tabs.forEach((t) => {
        const on = t.dataset.tab === key;
        t.classList.toggle('is-active', on);
        t.setAttribute('aria-selected', on ? 'true' : 'false');
        t.setAttribute('tabindex', on ? '0' : '-1');
      });
      panels.forEach((p) => {
        const on = p.dataset.tabPanel === key;
        p.classList.toggle('is-active', on);
        if (on) p.removeAttribute('hidden'); else p.setAttribute('hidden', '');
      });
    };
    const api = {
      el, keys, active: null,
      activate(key, options) {
        options = options || {};
        if (!keys.includes(key)) return false;
        const prev = api.active;
        apply(key);
        api.active = key;
        if (!options.initial) writeStored(key);
        if (prev !== key && typeof opts.onChange === 'function') opts.onChange(key, prev);
        if (options.focus) {
          const tab = tabs.find((t) => t.dataset.tab === key);
          if (tab) tab.focus();
        }
        return true;
      },
    };
    const isRtl = () => {
      try { return getComputedStyle(el).direction === 'rtl'; } catch (_) { return true; }
    };
    tabs.forEach((tab, index) => {
      tab.addEventListener('click', () => api.activate(tab.dataset.tab));
      tab.addEventListener('keydown', (event) => {
        const rtl = isRtl();
        let next = null;
        if (event.key === 'ArrowRight') next = index + (rtl ? -1 : 1);
        else if (event.key === 'ArrowLeft') next = index + (rtl ? 1 : -1);
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = keys.length - 1;
        else if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          api.activate(tab.dataset.tab, { focus: true });
          return;
        }
        if (next == null) return;
        event.preventDefault();
        api.activate(keys[(next + keys.length) % keys.length], { focus: true });
      });
    });
    global.addEventListener('hashchange', () => {
      const key = keyFromHash();
      if (key && keys.includes(key) && key !== api.active) api.activate(key, { initial: true });
    });
    el.__uiTabs = api;
    api.activate(readStored() || keys[0], { initial: true });
    return api;
  }
  global.TableSort = TableSort;
  global.initSortableTable = initSortableTable;
  global.initTabs = initTabs;
  global.updateSortIndicators = updateSortIndicators;
  global.sortStateOf = sortStateOf;

  global.UI = { h, svg, clear, fmt, tone, Chip, Panel, StatCard, KeyValue, DataTable, AlertsPanel, DualAxisChart, PanelGrid };
})(window);
