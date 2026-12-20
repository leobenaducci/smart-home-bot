'use strict';
// Dispositivos / Devices. Relative URLs throughout: the portal carries this
// page under its own prefix.
const ICONS = { light:'💡', switch:'🔌', plug:'🔌', fan:'🌀', cover:'🪟', climate:'🌡️', lock:'🔒',
  media:'📺', vacuum:'🧹', sensor:'📟', binary_sensor:'🚪', button:'🔘', camera:'📷', repeater:'📶', other:'❔' };
let devices = [], csrf = '';
const t = (k, p) => window.i18n.t(k, p);
const iconOf = d => d.icon || ICONS[d.kind] || ICONS.other;

// A device that dropped off its network is drawn, not just dimmed: a black
// outline of what it is with a slash through it, the one marker on the plan
// with no colour and no emoji, so "gone" cannot be read as "off". 24x24, one
// stroke, `currentColor`, so it follows the page's own foreground in light and
// dark. The slash has a halo in the marker's background colour that cuts the
// outline where they cross.
const GLYPHS = {
  light: 'M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z',
  switch: 'M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4',
  plug: 'M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4',
  fan: 'M12 10.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3zM12 10.5C12 5 16 4 17 6.5c1 2.5-3 4-5 4M13.5 12c5.5 0 6.5 4 4 5-2.5 1-4-3-4-5M12 13.5c0 5.5-4 6.5-5 4-1-2.5 3-4 5-4M10.5 12C5 12 4 8 6.5 7c2.5-1 4 3 4 5',
  cover: 'M5 3h14v18H5zM12 3v18M5 12h14',
  climate: 'M10 14.5V5a2 2 0 0 1 4 0v9.5a4 4 0 1 1-4 0z',
  lock: 'M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3',
  media: 'M3 5h18v12H3zM8 21h8M12 17v4',
  vacuum: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z',
  sensor: 'M6 3h12v18H6zM9 7h6M9 11h6',
  binary_sensor: 'M6 3h10v18H6zM16 3l3 2v16h-3M13 12h.01',
  button: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  camera: 'M3 7h12v10H3zM15 11l6-3v8l-6-3',
  repeater: 'M5 10a10 10 0 0 1 14 0M8 13a6 6 0 0 1 8 0M11 16a2 2 0 0 1 2 0M12 19h.01',
  other: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .9-1 1.7M12 17h.01',
};

function svgEl(tag, attrs = {}) {
  const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}

// Shared by the list (app.js) and the plan (plan.js).
function missingGlyph(d) {
  const svg = svgEl('svg', { viewBox: '0 0 24 24', width: 24, height: 24, fill: 'none',
    'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
  svg.setAttribute('class', 'missing-glyph');
  svg.append(svgEl('path', { d: GLYPHS[d.kind] || GLYPHS.other, stroke: 'currentColor', 'stroke-width': 1.6 }));
  svg.append(svgEl('path', { d: 'M4 4L20 20', class: 'halo', 'stroke-width': 4.5 }));
  svg.append(svgEl('path', { d: 'M4 4L20 20', stroke: 'currentColor', 'stroke-width': 1.8 }));
  return svg;
}

async function api(path, opts = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (opts.method && opts.method !== 'GET') headers['X-CSRF-Token'] = csrf;
  const res = await fetch(path, { ...opts, headers });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || res.status);
  return body;
}

// What counts as "on" for a device's main state, shared by the list and the
// rooms view so the two never disagree about the same lamp.
const ON = ['on', 'open', 'playing', 'heat', 'cool', 'auto', 'cleaning', 'heat_cool', 'dry', 'fan_only'];

function stateText(d) {
  const first = d.primary_state || Object.values(d.states || {})[0];
  if (!first) return '';
  const unit = first.attributes.unit_of_measurement || '';
  return `${first.state}${unit ? ' ' + unit : ''}`;
}

function row(d) {
  const el = document.getElementById('row').content.firstElementChild.cloneNode(true);
  el.classList.toggle('missing', !!d.missing);
  const icon = el.querySelector('.icon');
  if (d.missing) icon.append(missingGlyph(d)); else icon.textContent = iconOf(d);
  icon.title = t('devices.icon_change');
  icon.addEventListener('click', async () => {
    const v = prompt(t('devices.icon_prompt'), d.icon || '');
    if (v === null) return;
    try { await update(d.id, { icon: v.trim() }); } catch (e) { alert(e.message); }
  });
  const name = el.querySelector('.name'), room = el.querySelector('.room');
  name.value = d.name; room.value = d.room;
  room.placeholder = t('devices.room');
  const found = d.discovered || {};
  const via = (d.routes || []).map(r => r.backend.toUpperCase() + (r.missing ? '?' : '')).join(' · ');
  el.querySelector('.info').textContent =
    [via, [found.manufacturer, found.model].filter(Boolean).join(' '), d.missing ? t('devices.missing') : '']
      .filter(Boolean).join(' — ');
  el.querySelector('.state').textContent = stateText(d);
  const save = (field, input) => input.addEventListener('change', () =>
    update(d.id, { [field]: input.value }).catch(e => alert(e.message)));
  save('name', name); save('room', room);
  const actions = el.querySelector('.actions');
  const button = (label, status, primary) => {
    const b = document.createElement('button');
    b.textContent = t(label); if (primary) b.className = 'primary';
    b.addEventListener('click', () => update(d.id, { status }).catch(e => alert(e.message)));
    actions.append(b);
  };
  if (d.status === 'active' && (d.actions || []).includes('toggle')) {
    const st = (d.primary_state || {}).state;
    const on = ON.includes(st);
    const b = document.createElement('button');
    b.className = 'power' + (on ? ' on' : '');
    b.textContent = on ? t('devices.turn_off') : t('devices.turn_on');
    b.addEventListener('click', async () => {
      b.disabled = true;
      try {
        const { device } = await api(`api/devices/${encodeURIComponent(d.id)}/action`,
          { method: 'POST', body: JSON.stringify({ action: on ? 'off' : 'on' }) });
        devices = devices.map(x => x.id === d.id ? device : x); render();
      } catch (e) { alert(e.message); b.disabled = false; }
    });
    actions.append(b);
  }
  if ((d.actions || []).includes('identify')) {
    const b = document.createElement('button');
    b.textContent = t('devices.identify'); b.title = t('devices.identify_hint');
    b.addEventListener('click', async () => {
      b.disabled = true;
      try { await api(`api/devices/${encodeURIComponent(d.id)}/action`,
        { method: 'POST', body: JSON.stringify({ action: 'identify' }) }); }
      catch (e) { alert(e.message); }
      b.disabled = false;
    });
    actions.append(b);
  }
  if (d.status !== 'ignored') {
    const sel = document.createElement('select');
    sel.className = 'merge';
    const others = devices.filter(x => x.id !== d.id && x.status !== 'ignored' &&
      ['light', 'plug', 'switch'].includes(x.kind) === ['light', 'plug', 'switch'].includes(d.kind));
    sel.append(new Option(t('devices.same_as'), ''));
    others.sort((a, b) => a.name.localeCompare(b.name))
      .forEach(x => sel.append(new Option(`${x.name}${x.room ? ' — ' + x.room : ''}`, x.id)));
    sel.addEventListener('change', async () => {
      const into = devices.find(x => x.id === sel.value);
      if (!into || !confirm(t('devices.merge_confirm', { a: d.name, b: into.name }))) { sel.value = ''; return; }
      try {
        const { device } = await api(`api/devices/${encodeURIComponent(d.id)}/merge`,
          { method: 'POST', body: JSON.stringify({ into: into.id }) });
        devices = devices.filter(x => x.id !== d.id).map(x => x.id === device.id ? device : x); render();
      } catch (e) { alert(e.message); sel.value = ''; }
    });
    actions.append(sel);
  }
  if (d.manual) {          // added by hand: there is nothing to ignore, only to remove
    const b = document.createElement('button');
    b.textContent = t('devices.remove');
    b.addEventListener('click', async () => {
      if (!confirm(t('devices.remove_confirm', { name: d.name }))) return;
      try { await api(`api/devices/${encodeURIComponent(d.id)}`, { method: 'DELETE' });
        devices = devices.filter(x => x.id !== d.id); render(); }
      catch (e) { alert(e.message); }
    });
    actions.append(b);
    return el;
  }
  if (d.status === 'new') { button('devices.accept', 'active', true); button('devices.ignore', 'ignored'); }
  else if (d.status === 'active') button('devices.ignore', 'ignored');
  else button('devices.restore', 'active');
  return el;
}

// A thing no backend can see -- a lamp on an ordinary switch, the fridge --
// added by hand so it can go on the plan and Alfred can say where it is.
function wireAddDevice() {
  const kind = document.getElementById('add-kind');
  ['light', 'plug', 'fan', 'camera', 'media', 'climate', 'cover', 'lock', 'vacuum', 'sensor', 'other']
    .forEach(k => kind.append(new Option(`${ICONS[k]} ${t('devices.kind_' + k)}`, k)));
  document.getElementById('add-form').addEventListener('submit', async e => {
    e.preventDefault();
    const name = document.getElementById('add-name');
    try {
      const { device } = await api('api/devices', { method: 'POST',
        body: JSON.stringify({ name: name.value, kind: kind.value }) });
      devices.push(device); name.value = '';
      render();
    } catch (err) { alert(err.message); }
  });
}

async function update(id, changes) {
  const { device } = await api(`api/devices/${encodeURIComponent(id)}`,
    { method: 'PATCH', body: JSON.stringify(changes) });
  devices = devices.map(d => d.id === id ? device : d);
  render();
}

function render() {
  const q = document.getElementById('filter').value.trim().toLowerCase();
  const match = d => !q || `${d.name} ${d.room} ${d.kind}`.toLowerCase().includes(q);
  const groups = { new: [], active: [], ignored: [] };
  devices.forEach(d => (groups[d.status] || groups.new).push(d));
  const fill = (id, list) => document.getElementById(id).replaceChildren(...list.map(row));
  fill('new-list', groups.new);
  fill('active-list', groups.active.filter(match));
  fill('ignored-list', groups.ignored);
  document.getElementById('new-section').hidden = !groups.new.length;
  document.getElementById('new-count').textContent = groups.new.length ? `(${groups.new.length})` : '';
  document.getElementById('tab-new').textContent = groups.new.length ? `(${groups.new.length})` : '';
  document.getElementById('ignored-count').textContent = groups.ignored.length ? `(${groups.ignored.length})` : '';
  document.getElementById('empty').hidden = devices.length > 0;
  if (window.roomsRender) window.roomsRender();
  if (window.planRender) window.planRender();
}

// Two pages: the map (plans, people, room calibration) and the device list.
// Which one is open is remembered on this device, and the hash links to one.
function showPage(name) {
  if (!['map', 'rooms', 'list'].includes(name)) name = 'map';
  document.querySelectorAll('.page-tabs .tab').forEach(b => b.classList.toggle('current', b.dataset.page === name));
  document.getElementById('page-map').hidden = name !== 'map';
  document.getElementById('page-list').hidden = name !== 'list';
  document.getElementById('page-rooms').hidden = name !== 'rooms';
  try { localStorage.setItem('devices.page', name); } catch { /* private mode */ }
  if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  if (name === 'map' && window.planShown) window.planShown();   // it was laid out at zero size
}

function wirePages() {
  document.querySelectorAll('.page-tabs .tab').forEach(b => b.addEventListener('click', () => showPage(b.dataset.page)));
  let start = location.hash.slice(1);
  if (!start) { try { start = localStorage.getItem('devices.page') || ''; } catch { start = ''; } }
  showPage(start);
}

async function refresh() {
  // Skip while someone is typing in a row, so a refresh does not eat the edit.
  if (document.activeElement && document.activeElement.closest('.row')) return;
  if (window.planBusy && window.planBusy()) return;
  devices = (await api('api/devices')).devices;
  render();
}

(async () => {
  const cfg = await api('api/config');
  await window.i18n.load('static/i18n', cfg.locale);
  document.documentElement.lang = cfg.locale;
  window.i18n.apply();
  if (window.themePaint) window.themePaint();
  const pill = document.getElementById('backend');
  const ok = cfg.backends.ha === 'connected';
  pill.textContent = `Home Assistant: ${ok ? t('devices.connected') : cfg.backends.ha} · WiZ: ${
    cfg.backends.wiz === 'running' ? t('devices.connected') : cfg.backends.wiz}`;
  pill.classList.toggle('bad', !ok);
  try { csrf = (await (await fetch('_csrf')).json()).csrf || ''; } catch { /* outside the portal */ }
  document.getElementById('filter').addEventListener('input', render);
  wireAddDevice();
  wirePages();
  await refresh();
  await window.planStart().catch(e => console.warn('plans:', e));
  if (window.locateStart) await window.locateStart().catch(e => console.warn('locate:', e));
  setInterval(() => refresh().catch(() => {}), 10000);
})();
