// =============================================================================
// @file:         web/static/js/log-filter.js
// @brief:        Shared event-filter component: one icon dropdown with multi-select, used by
//                every event list (dashboard global log, per-device logs, security page).
// @details:      Responsibilities: render the filter markup, remember the selected type codes
//                per container, toggle a type on click and announce the change.
//                Main API: LogFilter.html(containerId, types[]), LogFilter.selected(containerId)
// @dependencies: css/style.css (.dropdown), css/ui/components.css (.log-filter-toggle, .filter-btn)
// @notes:        An empty selection means "all". One delegated click listener drives every
//                instance, so the markup carries no inline handlers; consumers listen to
//                document "logfilter:change" (detail: {containerId}).
// =============================================================================

(function (global) {
  'use strict';

  const ALL_LABEL = 'همه رویدادها';
  const TITLE = 'فیلتر نوع رویداد — چند انتخاب با هم';

  const catalogs = {};  // containerId -> [{type, label, icon}]
  const picked = {};    // containerId -> selected type codes (empty = all)

  const selected = (containerId) => (picked[containerId] || []).slice();
  const isOn = (codes, type) => (type === 'all' ? !codes.length : codes.includes(type));

  function label(containerId) {
    const codes = picked[containerId] || [];
    if (!codes.length) return ALL_LABEL;
    if (codes.length > 1) return `${codes.length} فیلتر`;
    const hit = (catalogs[containerId] || []).find((entry) => entry.type === codes[0]);
    return hit ? hit.label : codes[0];
  }

  const item = (type, text, on) =>
    `<button type="button" class="dropdown-item filter-btn${on ? ' active' : ''}" role="menuitemcheckbox"
             aria-checked="${on}" data-filter-type="${type}">${text}</button>`;

  function html(containerId, types = []) {
    catalogs[containerId] = types;
    const codes = picked[containerId] || [];
    const id = `lf-${containerId}`;
    const items = types
      .map((entry) => item(entry.type, entry.icon ? `${entry.icon} ${entry.label}` : entry.label, isOn(codes, entry.type)))
      .join('');

    return `<div class="dropdown log-filter" id="${id}" data-log-filter="${containerId}">
          <button type="button" class="log-filter-toggle" id="${id}-toggle" data-log-filter-toggle
                  aria-haspopup="menu" aria-expanded="false" aria-controls="${id}-menu" title="${TITLE}">
            <svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></svg>
            <span class="log-filter-toggle__label" data-filter-current>${label(containerId)}</span>
            <span class="log-filter-toggle__chev" aria-hidden="true">▾</span>
          </button>
          <div class="dropdown-menu" id="${id}-menu" role="menu" aria-multiselectable="true" aria-label="فیلتر نوع رویداد">${item('all', ALL_LABEL, isOn(codes, 'all'))}${items}</div>
        </div>`;
  }

  const setOpen = (wrapper, open) => {
    wrapper.classList.toggle('open', open);
    wrapper.querySelector('[aria-expanded]').setAttribute('aria-expanded', String(open));
  };

  const closeMenus = () => document.querySelectorAll('.log-filter.open').forEach((wrapper) => setOpen(wrapper, false));

  // Mirror the selection on the menu items and on the trigger label.
  function paint(wrapper) {
    const containerId = wrapper.dataset.logFilter;
    const codes = picked[containerId] || [];
    wrapper.querySelectorAll('[data-filter-type]').forEach((node) => {
      const on = isOn(codes, node.dataset.filterType);
      node.classList.toggle('active', on);
      node.setAttribute('aria-checked', String(on));
    });
    wrapper.querySelector('[data-filter-current]').textContent = label(containerId);
  }

  document.addEventListener('click', (event) => {
    const wrapper = event.target.closest && event.target.closest('.log-filter');
    if (!wrapper) {
      closeMenus();
      return;
    }

    if (event.target.closest('[data-log-filter-toggle]')) {
      const open = !wrapper.classList.contains('open');
      closeMenus();
      setOpen(wrapper, open);
      return;
    }

    const node = event.target.closest('[data-filter-type]');
    if (!node) return;

    const containerId = wrapper.dataset.logFilter;
    const type = node.dataset.filterType;
    const codes = picked[containerId] || [];
    picked[containerId] = type === 'all'
      ? []
      : isOn(codes, type) ? codes.filter((code) => code !== type) : codes.concat(type);

    paint(wrapper);
    document.dispatchEvent(new CustomEvent('logfilter:change', { detail: { containerId } }));
  });

  global.LogFilter = { html, selected };
})(window);
