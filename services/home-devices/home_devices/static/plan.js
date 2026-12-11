'use strict';
// The floor plan: the house's DXF drawn as SVG, devices on top as HTML
// markers (so they stay finger-sized at any zoom). Tap a marker to switch it;
// in "Move devices" mode, drag markers around, onto the plan from the tray,
// or off the plan to unplace them.
//
// Shares app.js's globals: devices, api, csrf, t, ICONS, render.
const SVGNS = 'http://www.w3.org/2000/svg';
const ON_STATES = ['on', 'open', 'playing', 'heat', 'cool', 'auto', 'cleaning'];
const plan = { list: [], doc: null, id: null, view: null, editing: false, dragging: false, picked: null };

function store(key, value) {
  try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); }
  catch { return null; }
}

async function upload(path, file, method = 'POST') {
  const res = await fetch(path, { method, body: file,
    headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrf } });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.code === 'plan_unreadable'
    ? t('devices.plan_unreadable', { reason: body.error }) : (body.error || res.status));
  return body;
}

// --- drawing the plan --------------------------------------------------------

function el(tag, attrs = {}) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}

// DXF is y-up, SVG y-down: every y is negated once, here.
const pt = p => `${p[0]},${-p[1]}`;

function drawDrawing() {
  const svg = document.getElementById('plan-svg');
  svg.replaceChildren();
  const doc = plan.doc;
  if (!doc) return;
  // Outside areas (the street), under everything: grey, labelled, never a room.
  const areas = el('g', { class: 'areas' });
  ((doc.sketch && doc.sketch.areas) || []).forEach(a => {
    areas.append(el('polygon', { class: 'area ' + a.kind, points: a.poly.map(pt).join(' ') }));
    if (a.name) {
      const xs = a.poly.map(p => p[0]), ys = a.poly.map(p => p[1]);
      const w = Math.max(...xs) - Math.min(...xs), h = Math.max(...ys) - Math.min(...ys);
      const cx = Math.min(...xs) + w / 2, cy = Math.min(...ys) + h / 2;
      const label = el('text', { class: 'area-label', x: cx, y: -cy, 'font-size': Math.max(0.3, Math.min(0.8, Math.min(w, h) / 4)),
        'text-anchor': 'middle', 'dominant-baseline': 'central' });
      // A tall, narrow strip reads along its length.
      if (h > 2 * w) label.setAttribute('transform', `rotate(-90 ${cx} ${-cy})`);
      label.textContent = a.name;
      areas.append(label);
    }
  });
  const rooms = el('g', { class: 'rooms' });
  const tint = roomTint(doc);
  if (tint) rooms.append(tint);
  const lines = el('g', { class: 'lines' });
  doc.lines.forEach(ln => lines.append(el(ln.closed ? 'polygon' : 'polyline',
    { points: ln.pts.map(pt).join(' ') })));
  const texts = el('g', { class: 'texts' });
  const ANCHOR = ['start', 'middle', 'end'], BASE = ['hanging', 'central', 'alphabetic'];
  doc.texts.forEach(tx => {
    const a = (tx.attach || 7) - 1;
    const node = el('text', { x: tx.x, y: -tx.y, 'font-size': tx.h, 'text-anchor': ANCHOR[a % 3],
      'dominant-baseline': BASE[Math.floor(a / 3)] });
    if (tx.rot) node.setAttribute('transform', `rotate(${-tx.rot} ${tx.x} ${-tx.y})`);
    tx.text.split('\n').forEach((line, i) => {
      const span = el('tspan', { x: tx.x, dy: i ? '1.25em' : 0 });
      span.textContent = line;
      node.append(span);
    });
    texts.append(node);
  });
  const rot = el('g', { id: 'plan-rot' });
  rot.append(areas, rooms, lines, texts);
  svg.append(rot);
  applyRotation();
  drawHere();
  if (window.roomsRedraw) roomsRedraw();
}

// The rooms the server found, one faint colour each: the grid painted onto a
// canvas once, then laid under the drawing as an image.
const ROOM_COLOURS = [[47, 111, 222], [222, 140, 47], [60, 170, 110], [170, 80, 200], [210, 70, 90],
  [40, 170, 190], [150, 150, 40], [120, 100, 220]];
function roomTint(doc) {
  const g = doc.grid;
  if (!g || !g.runs) return null;
  const canvas = document.createElement('canvas');
  canvas.width = g.w; canvas.height = g.h;
  const ctx = canvas.getContext('2d'), img = ctx.createImageData(g.w, g.h);
  let i = 0;
  for (let k = 0; k < g.runs.length; k += 2) {
    const room = g.runs[k], n = g.runs[k + 1];
    if (room >= 0) {
      const [r, gr, b] = ROOM_COLOURS[room % ROOM_COLOURS.length];
      for (let j = i; j < i + n; j++) {
        // Grid rows run bottom to top; the canvas's top to bottom.
        const row = g.h - 1 - Math.floor(j / g.w), o = (row * g.w + (j % g.w)) * 4;
        img.data[o] = r; img.data[o + 1] = gr; img.data[o + 2] = b; img.data[o + 3] = 255;
      }
    }
    i += n;
  }
  ctx.putImageData(img, 0, 0);
  return el('image', { href: canvas.toDataURL(), x: g.x0, y: -(g.y0 + g.h * g.cell),
    width: g.w * g.cell, height: g.h * g.cell, preserveAspectRatio: 'none' });
}

function fit() {
  if (!plan.doc) return;
  let [x0, y0, x1, y1] = plan.doc.bounds;
  // The drawing's bounds leave out the outside areas, which are not in it.
  ((plan.doc.sketch && plan.doc.sketch.areas) || []).forEach(a => a.poly.forEach(([x, y]) => {
    x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
  }));
  // The corners as the rotated group shows them (SVG space, y down).
  const r = plan.rot * Math.PI / 180, c = Math.cos(r), s = Math.sin(r);
  const pts = [[x0, -y0], [x1, -y0], [x0, -y1], [x1, -y1]].map(([x, y]) => [x * c - y * s, x * s + y * c]);
  const vx0 = Math.min(...pts.map(p => p[0])), vx1 = Math.max(...pts.map(p => p[0]));
  const vy0 = Math.min(...pts.map(p => p[1])), vy1 = Math.max(...pts.map(p => p[1]));
  const pad = Math.max(vx1 - vx0, vy1 - vy0) * 0.04 || 1;
  setView({ x: vx0 - pad, y: vy0 - pad, w: vx1 - vx0 + 2 * pad, h: vy1 - vy0 + 2 * pad });
}

function setView(v) {
  plan.view = v;
  document.getElementById('plan-svg').setAttribute('viewBox', `${v.x} ${v.y} ${v.w} ${v.h}`);
  placeMarkers();
  if (window.roomsRedraw) roomsRedraw();
}

// Screen pixels <-> drawing units, through the SVG's own matrix (which
// already accounts for preserveAspectRatio's letterboxing).
function toScreen(x, y) {
  const svg = document.getElementById('plan-svg');
  const m = drawingCTM(), box = document.getElementById('plan-stage').getBoundingClientRect();
  if (!m) return null;
  const p = new DOMPoint(x, -y).matrixTransform(m);
  return { left: p.x - box.left, top: p.y - box.top };
}

// Through the rotated group, so a marker, a tap and a drop land on the same
// spot of the house whatever way the plan is turned.
function drawingCTM() {
  const g = document.getElementById('plan-rot');
  return (g || document.getElementById('plan-svg')).getScreenCTM();
}

function toDrawing(clientX, clientY) {
  const m = drawingCTM();
  if (!m) return null;
  const p = new DOMPoint(clientX, clientY).matrixTransform(m.inverse());
  return { x: Math.round(p.x * 1000) / 1000, y: Math.round(-p.y * 1000) / 1000 };
}

// --- turning the plan -------------------------------------------------------------
// Three ways, chosen with the 🧭 button and kept on this phone:
//   auto     upright on a wide screen, a quarter turn clockwise on a tall one;
//   compass  what is in front of you is at the top (the phone's own compass,
//            calibrated once by pointing it at the street: the plan's right);
//   fixed    as drawn.
// Never while rooms are being edited: the editor works on the plan as drawn.
plan.rot = 0;
plan.rotMode = localStorage.getItem('plan.rotMode') || 'auto';
plan.heading = null;                                   // the phone's, degrees from north
plan.streetHeading = Number(localStorage.getItem('plan.streetHeading'));   // the plan's +x
if (!Number.isFinite(plan.streetHeading) || localStorage.getItem('plan.streetHeading') === null) plan.streetHeading = null;

function wantedRotation() {
  if (typeof rooms !== 'undefined' && rooms.on) return 0;
  if (plan.rotMode === 'fixed') return 0;
  if (plan.rotMode === 'compass' && plan.heading !== null && plan.streetHeading !== null) {
    // Facing the street (the plan's +x) puts the street at the top: a quarter
    // turn anticlockwise. Every other heading turns from there.
    return ((plan.streetHeading - plan.heading - 90) % 360 + 540) % 360 - 180;
  }
  // The phone held upright (the window, not the plan's box: the box measures
  // nothing while the plan is still loading).
  return window.innerHeight > window.innerWidth ? 90 : 0;
}

function applyRotation() {
  const g = document.getElementById('plan-rot');
  if (!g) return;
  plan.rot = wantedRotation();
  g.setAttribute('transform', `rotate(${plan.rot})`);
  // Words stay upright: each label turns back by the same angle about itself.
  g.querySelectorAll('text').forEach(tx => {
    if (!tx.dataset.base) tx.dataset.base = tx.getAttribute('transform') || ' ';
    const x = tx.getAttribute('x'), y = tx.getAttribute('y');
    tx.setAttribute('transform', `${tx.dataset.base.trim()} rotate(${-plan.rot} ${x} ${y})`.trim());
  });
}

// A new angle: turn, then frame the house again (a quarter turn changes its shape).
function rotationChanged(refit) {
  const before = plan.rot;
  applyRotation();
  if (plan.rot !== before) { if (refit) fit(); else placeMarkers(); }
}

function readHeading(e) {
  if (typeof e.webkitCompassHeading === 'number') return e.webkitCompassHeading;
  if (e.absolute && typeof e.alpha === 'number') return (360 - e.alpha) % 360;
  return null;
}

let lastTurnAt = 0;
function onOrientation(e) {
  const h = readHeading(e);
  if (h === null) return;
  plan.heading = h;
  if (plan.rotMode !== 'compass' || Date.now() - lastTurnAt < 120) return;
  lastTurnAt = Date.now();
  const g = document.getElementById('plan-rot');
  if (g && Math.abs(((wantedRotation() - plan.rot) + 540) % 360 - 180) >= 3) {
    applyRotation(); placeMarkers();
  }
}

function setRotMode(mode) {
  plan.rotMode = mode;
  localStorage.setItem('plan.rotMode', mode);
  const b = document.getElementById('plan-turn');
  if (b) { b.title = t('devices.plan_turn_' + mode); b.dataset.mode = mode; b.textContent = mode === 'compass' ? '🧭' : mode === 'auto' ? '⤾' : '⬆'; }
  rotationChanged(true);
}

function wireRotation() {
  window.addEventListener('deviceorientationabsolute', onOrientation);
  window.addEventListener('deviceorientation', e => { if (typeof e.webkitCompassHeading === 'number') onOrientation(e); });
  window.addEventListener('resize', () => rotationChanged(true));
  const b = document.getElementById('plan-turn');
  if (!b) return;
  b.addEventListener('click', () => {
    if (plan.rotMode === 'auto') {
      if (plan.heading === null) { alert(t('devices.plan_turn_no_compass')); setRotMode('fixed'); return; }
      if (plan.streetHeading === null || confirm(t('devices.plan_turn_recalibrate'))) {
        if (!confirm(t('devices.plan_turn_calibrate'))) { setRotMode('fixed'); return; }
        plan.streetHeading = plan.heading;
        localStorage.setItem('plan.streetHeading', String(Math.round(plan.heading)));
      }
      setRotMode('compass');
    } else if (plan.rotMode === 'compass') setRotMode('fixed');
    else setRotMode('auto');
  });
  setRotMode(plan.rotMode);
}

// --- you are here: the room the phone is in, live (a mini map with the compass) ---
// Needs the Alfred app (it listens) and rooms calibrated on the Location
// section. Every few seconds while on and the page is in front: a short
// listen, the devices service's answer, the room lit and a marker in it.
// A new room re-centres the view on it; the zoom stays where you left it.
plan.here = null;            // {room, confidence}
plan.follow = false;
const HERE_EVERY_MS = 6000;

function hereRoom() {
  const rs = (plan.doc && plan.doc.sketch && plan.doc.sketch.rooms) || [];
  return plan.here ? rs.find(r => r.name === plan.here.room) : null;
}

function roomMiddle(r) {
  const xs = r.poly.map(p => p[0]), ys = r.poly.map(p => p[1]);
  return { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: (Math.min(...ys) + Math.max(...ys)) / 2 };
}

function drawHere() {
  const g = document.getElementById('plan-rot');
  if (!g) return;
  g.querySelector('polygon.here')?.remove();
  const r = plan.follow && hereRoom();
  if (!r) return;
  const poly = el('polygon', { class: 'here ' + plan.here.confidence, points: r.poly.map(pt).join(' ') });
  const after = g.querySelector('g.areas');
  g.insertBefore(poly, after ? after.nextSibling : g.firstChild);
}

function centreOn(x, y) {
  const v = plan.view; if (!v) return;
  const rad = plan.rot * Math.PI / 180, c = Math.cos(rad), s = Math.sin(rad);
  const vx = x * c - (-y) * s, vy = x * s + (-y) * c;      // drawing -> the rotated group's space
  setView({ ...v, x: vx - v.w / 2, y: vy - v.h / 2 });
}

async function hereTick() {
  if (!plan.follow) return;
  if (!document.hidden && typeof nearbyScan === 'function') {
    try {
      const scan = await nearbyScan(2000);
      const r = await api('api/locate', { method: 'POST', body: JSON.stringify({ scan }) });
      const before = plan.here && plan.here.room;
      plan.here = r.room ? { room: r.room, confidence: r.confidence } : null;
      document.getElementById('plan-here').title = plan.here
        ? t('devices.here_status', { room: plan.here.room, conf: t('devices.locate_conf_' + plan.here.confidence) })
        : t('devices.here_unknown');
      drawHere(); placeMarkers();
      const room = hereRoom();
      if (room && plan.here.room !== before) { const m = roomMiddle(room); centreOn(m.x, m.y); }
    } catch (e) { /* a missed listen: try again next time */ }
  }
  if (plan.follow) plan.hereTimer = setTimeout(hereTick, HERE_EVERY_MS);
}

function setFollow(on) {
  plan.follow = on;
  clearTimeout(plan.hereTimer);
  const b = document.getElementById('plan-here');
  b.classList.toggle('primary', on);
  if (!on) { plan.here = null; drawHere(); placeMarkers(); b.title = t('devices.here_off'); return; }
  b.title = t('devices.here_looking');
  hereTick();
}

function wireHere() {
  const b = document.getElementById('plan-here');
  if (!b) return;
  if (!window.AndroidNearby) { b.hidden = true; return; }    // only the app can listen
  b.title = t('devices.here_off');
  b.addEventListener('click', () => setFollow(!plan.follow));
}

// --- the household's phones: whose is in which room ---------------------------
// From each phone's last placement (the app listens in the background at home,
// and whenever someone talks to Alfred). An admin sees everyone, anyone else
// only themselves -- the service decides, this only draws. A person goes in
// the middle of their room's label; several in one room stand side by side.
plan.people = [];
const PEOPLE_EVERY_MS = 60000;

async function peopleTick() {
  if (!document.hidden) {
    try { plan.people = (await api('api/people')).people || []; placeMarkers(); }
    catch (e) { /* the next tick will do */ }
  }
  setTimeout(peopleTick, PEOPLE_EVERY_MS);
}

function ago(s) {
  const m = Math.round(s / 60);
  return m < 1 ? t('devices.person_now') : m < 60 ? t('devices.person_minutes', { n: m })
    : t('devices.person_hours', { n: Math.round(m / 60) });
}

function peopleMarkers() {
  const rooms = (plan.doc && plan.doc.rooms) || [];
  const byRoom = {};
  for (const p of plan.people) {
    if (p.me && plan.follow) continue;               // the live "you" marker says it better
    const r = rooms.find(r => r.name === p.room);
    if (r) (byRoom[r.name] = byRoom[r.name] || { r, ps: [] }).ps.push(p);
  }
  const out = [];
  for (const { r, ps } of Object.values(byRoom)) {
    const s = toScreen(r.x, r.y);
    if (!s) continue;
    ps.forEach((p, i) => {
      const m = document.createElement('div');
      m.className = 'marker person ' + p.confidence + (p.age_s > 1800 ? ' stale' : '');
      m.textContent = (p.name.trim()[0] || '?').toUpperCase();
      m.title = t('devices.person_seen', { name: p.me ? t('devices.here_you') : p.name, room: p.room, ago: ago(p.age_s) });
      const label = document.createElement('span');
      label.className = 'label'; label.textContent = p.me ? t('devices.here_you') : p.name;
      m.append(label);
      m.style.left = `${s.left + (i - (ps.length - 1) / 2) * 40}px`;
      m.style.top = `${s.top - 28}px`;
      out.push(m);
    });
  }
  return out;
}

// --- device markers ------------------------------------------------------------

function isOn(d) { return ON_STATES.includes((d.primary_state || {}).state); }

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

function missingGlyph(d) {
  const svg = el('svg', { viewBox: '0 0 24 24', width: 24, height: 24, fill: 'none',
    'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
  svg.setAttribute('class', 'missing-glyph');
  svg.append(el('path', { d: GLYPHS[d.kind] || GLYPHS.other, stroke: 'currentColor', 'stroke-width': 1.6 }));
  svg.append(el('path', { d: 'M4 4L20 20', class: 'halo', 'stroke-width': 4.5 }));
  svg.append(el('path', { d: 'M4 4L20 20', stroke: 'currentColor', 'stroke-width': 1.8 }));
  return svg;
}

function marker(d) {
  const b = document.createElement('button');
  b.className = 'marker' + (isOn(d) ? ' on' : '') + (d.missing ? ' missing' : '') +
    (d.id === plan.picked ? ' picked' : '') + (d.id === identLatest() ? ' found' : '');
  if (d.missing) b.append(missingGlyph(d)); else b.textContent = iconOf(d);
  b.title = `${d.name}${d.room ? ' — ' + d.room : ''}`;
  b.dataset.id = d.id;
  const label = document.createElement('span');
  label.className = 'label'; label.textContent = d.name;
  b.append(label);
  b.addEventListener('pointerdown', e => startDrag(e, d, b));
  return b;
}

function placeMarkers() {
  const layer = document.getElementById('plan-markers');
  if (!plan.doc) { layer.replaceChildren(); return; }
  const here = devices.filter(d => d.status === 'active' && (d.position || {}).plan === plan.id);
  const marks = here.map(d => {
    const m = marker(d), s = toScreen(d.position.x, d.position.y);
    if (s) { m.style.left = `${s.left}px`; m.style.top = `${s.top}px`; }
    return m;
  });
  marks.push(...peopleMarkers());
  if (typeof findMarkers === 'function') marks.push(...findMarkers());
  const room = plan.follow && typeof hereRoom === 'function' && hereRoom();
  if (room) {
    const mid = roomMiddle(room), s = toScreen(mid.x, mid.y);
    const me = document.createElement('div');
    me.className = 'marker you ' + plan.here.confidence;
    me.textContent = '📍';
    const label = document.createElement('span');
    label.className = 'label'; label.textContent = t('devices.here_you');
    me.append(label);
    if (s) { me.style.left = `${s.left}px`; me.style.top = `${s.top}px`; }
    marks.push(me);
  }
  layer.replaceChildren(...marks);
}

// The devices not on the plan yet, one row per kind (lights first: there are
// most of them), in the order a person walking the house would name them.
const KIND_ORDER = ['light', 'switch', 'plug', 'fan', 'camera', 'media', 'climate', 'cover', 'lock',
  'vacuum', 'sensor', 'binary_sensor', 'button', 'repeater', 'other'];
function looseDevices() {
  const num = s => (/^\d+$/.test(s) ? Number(s) : Infinity);
  return devices.filter(d => d.status === 'active' && !d.position)
    .sort((a, b) => KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind) ||
      num(a.name) - num(b.name) || a.name.localeCompare(b.name));
}

function fillTray() {
  const tray = document.getElementById('plan-tray');
  const loose = looseDevices();
  if (plan.picked && !devices.some(d => d.id === plan.picked)) plan.picked = null;
  const picked = devices.find(d => d.id === plan.picked);
  document.getElementById('plan-tray-hint').textContent = picked
    ? t('devices.plan_tap_spot', { name: picked.name })
    : loose.length ? t('devices.plan_unplaced') : t('devices.plan_all_placed');
  const rows = [];
  let kind = null, line = null;
  for (const d of loose) {
    if (d.kind !== kind) {
      kind = d.kind;
      line = document.createElement('div');
      line.className = 'tray-row';
      const label = document.createElement('span');
      label.className = 'tray-kind';
      label.textContent = `${ICONS[kind] || ICONS.other} ${t('devices.kind_' + kind)}`;
      line.append(label);
      rows.push(line);
    }
    const chip = document.createElement('button');
    chip.className = 'chip' + (d.id === plan.picked ? ' picked' : '') + (isOn(d) ? ' on' : '') +
      (d.id === identLatest() ? ' found' : '');
    chip.textContent = d.name;
    chip.addEventListener('pointerdown', e => startDrag(e, d, null));
    line.append(chip);
  }
  tray.replaceChildren(...rows);
  document.getElementById('plan-stage').classList.toggle('picking', !!picked);
}

// Tap-to-place: a device picked (from the tray, or one already on the plan to
// move it), then a tap on the plan puts it there. A name that is only a
// number -- what the bulbs are called in Home Assistant -- is asked for then,
// with the kind and the room it landed in offered; then the next device of
// the same kind is picked, so a row of lamps is a row of taps.
function pick(d) {
  plan.picked = plan.picked === d.id ? null : d.id;
  fillTray(); placeMarkers();
}

async function placePicked(clientX, clientY) {
  const d = devices.find(x => x.id === plan.picked);
  const p = d && toDrawing(clientX, clientY);
  if (!p) return;
  const nextOfKind = looseDevices().filter(x => x.kind === d.kind && x.id !== d.id)[0];
  try {
    await update(d.id, { position: { plan: plan.id, ...p } });
    const placed = devices.find(x => x.id === d.id);
    if (placed && (!placed.name || /^\d+$/.test(placed.name.trim()))) {
      const offer = [t('devices.kind1_' + placed.kind), placed.room].filter(Boolean).join(' ');
      const name = prompt(t('devices.plan_name_device', { name: placed.name }), offer);
      if (name && name.trim()) await update(d.id, { name: name.trim() });
    }
    plan.picked = !d.position && nextOfKind ? nextOfKind.id : null;
  } catch (err) { alert(err.message); }
  fillTray(); placeMarkers();
}

// --- finding a light by switching it by hand -------------------------------
// The person flips a light at its wall switch or in its own app; the page
// watches what the backends already report and shows which one changed, then
// picks it so the next tap on the plan places it. Read-only on purpose: this
// page never switches a light to find it -- no flashing, and never turning on
// one somebody left off.
const IDENT_POLL_MS = 1500;
const ident = { on: false, timer: null, last: null, hits: [] };

function hel(tag, attrs = {}) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) if (v) e.setAttribute(k, v);
  return e;
}

function identLatest() { return ident.on && ident.hits.length ? ident.hits[0].id : null; }

async function identPoll() {
  let now;
  try { now = (await api('api/states')).states; } catch { return; }
  let changed = null;
  if (ident.last) {
    for (const [id, st] of Object.entries(now)) {
      const was = ident.last[id];
      if (!was) continue;
      const flip = was.state !== st.state;
      const dim = !flip && st.state === 'on' && was.brightness != null && st.brightness != null &&
        Math.abs(st.brightness - was.brightness) >= 25;          // about a tenth of the range
      if (flip || dim) {
        changed = { id, how: flip ? (st.state === 'on' ? 'turned_on' : 'turned_off') : 'dimmed', at: Date.now() };
        ident.hits = [changed, ...ident.hits.filter(h => h.id !== id)].slice(0, 4);
      }
    }
  }
  ident.last = now;
  if (changed && plan.editing && !plan.dragging) {
    plan.picked = changed.id;               // the next tap on the plan places it
    try { devices = (await api('api/devices')).devices; } catch { /* keep the old list */ }
    if (window.planRender) window.planRender();
  }
  drawIdent();
}

function drawIdent() {
  const list = document.getElementById('plan-ident');
  if (!ident.on) { list.replaceChildren(); return; }
  if (!ident.hits.length) {
    const w = hel('p', { class: 'hint' }); w.textContent = t('devices.find_waiting');
    list.replaceChildren(w); return;
  }
  list.replaceChildren(...ident.hits.map((h, i) => {
    const d = devices.find(x => x.id === h.id);
    if (!d) return hel('span');
    const row = hel('div', { class: 'ident-hit' + (i === 0 ? ' latest' : '') });
    const what = hel('span', { class: 'what' });
    const where = (d.position || {}).plan === plan.id ? t('devices.find_on_plan')
      : d.room || t('devices.find_not_placed');
    what.textContent = `${iconOf(d)} ${d.name} — ${t('devices.find_' + h.how)} · ${where}`;
    const when = hel('span', { class: 'when' });
    when.textContent = t('devices.find_ago', { n: Math.max(0, Math.round((Date.now() - h.at) / 1000)) });
    const go = hel('button', { class: d.id === plan.picked ? 'primary' : '' });
    go.textContent = t(d.position ? 'devices.find_move' : 'devices.find_place');
    go.addEventListener('click', () => { plan.picked = d.id; fillTray(); placeMarkers(); drawIdent(); });
    row.append(what, when, go);
    return row;
  }));
}

function identSet(on) {
  ident.on = on;
  clearInterval(ident.timer); ident.timer = null;
  ident.last = null;
  if (!on) ident.hits = [];
  const b = document.getElementById('plan-identify');
  b.textContent = t(on ? 'devices.find_stop' : 'devices.find');
  b.classList.toggle('primary', on);
  document.getElementById('plan-ident-hint').hidden = !on;
  if (on) { identPoll(); ident.timer = setInterval(identPoll, IDENT_POLL_MS); }
  drawIdent(); placeMarkers(); fillTray();
}

// --- dragging, and tapping ---------------------------------------------------

function startDrag(e, d, markerEl) {
  if (e.button !== undefined && e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  const x0 = e.clientX, y0 = e.clientY;
  let ghost = null;
  const move = ev => {
    if (!ghost && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 6) return;
    if (!plan.editing) return;
    if (!ghost) {
      plan.dragging = true;
      ghost = document.createElement('div');
      ghost.className = 'marker ghost';
      ghost.textContent = iconOf(d);
      document.body.append(ghost);
      if (markerEl) markerEl.style.visibility = 'hidden';
    }
    ghost.style.left = `${ev.clientX}px`; ghost.style.top = `${ev.clientY}px`;
  };
  const up = async ev => {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    window.removeEventListener('pointercancel', up);
    plan.dragging = false;
    if (!ghost) {                       // a tap
      if (plan.editing) pick(d);       // placing: never switches anything
      else if (markerEl) tap(d, markerEl);
      return;
    }
    ghost.remove();
    if (ev.type === 'pointercancel') { placeMarkers(); return; }
    const stage = document.getElementById('plan-stage').getBoundingClientRect();
    const inside = ev.clientX >= stage.left && ev.clientX <= stage.right &&
                   ev.clientY >= stage.top && ev.clientY <= stage.bottom;
    let changes;
    if (inside) {
      const p = toDrawing(ev.clientX, ev.clientY);
      if (!p) return;
      changes = { position: { plan: plan.id, ...p } };
    } else if (markerEl) {
      changes = { position: null };     // dragged off the plan
    } else {
      return;
    }
    try { await update(d.id, changes); }
    catch (err) { alert(err.message); placeMarkers(); }
  };
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
  window.addEventListener('pointercancel', up);
}

async function tap(d, markerEl) {
  if (!(d.actions || []).includes('toggle')) return;
  markerEl.disabled = true;
  try {
    const { device } = await api(`api/devices/${encodeURIComponent(d.id)}/action`,
      { method: 'POST', body: JSON.stringify({ action: isOn(d) ? 'off' : 'on' }) });
    devices = devices.map(x => x.id === d.id ? device : x);
    render();
  } catch (err) { alert(err.message); markerEl.disabled = false; }
}

// --- panning and zooming -----------------------------------------------------

function zoom(factor, clientX, clientY) {
  const v = plan.view; if (!v) return;
  const m = document.getElementById('plan-svg').getScreenCTM();
  const c = m ? new DOMPoint(clientX, clientY).matrixTransform(m.inverse()) : { x: v.x + v.w / 2, y: v.y + v.h / 2 };
  setView({ x: c.x - (c.x - v.x) * factor, y: c.y - (c.y - v.y) * factor, w: v.w * factor, h: v.h * factor });
}

function wirePanZoom() {
  const stage = document.getElementById('plan-stage');
  const pointers = new Map();
  let last = null;
  stage.addEventListener('wheel', e => {
    if (!plan.view) return;
    e.preventDefault();
    zoom(Math.exp(e.deltaY * 0.0015), e.clientX, e.clientY);
  }, { passive: false });
  stage.addEventListener('pointerdown', e => {
    if (e.target.closest('.marker')) return;
    stage.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    last = null;
  });
  stage.addEventListener('pointermove', e => {
    if (!pointers.has(e.pointerId) || !plan.view) return;
    const prev = pointers.get(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const m = document.getElementById('plan-svg').getScreenCTM();
    if (!m) return;
    if (pointers.size === 1) {          // pan
      const v = plan.view;
      setView({ ...v, x: v.x - (e.clientX - prev.x) / m.a, y: v.y - (e.clientY - prev.y) / m.d });
    } else if (pointers.size === 2) {   // pinch
      const [a, b] = [...pointers.values()];
      const dist = Math.hypot(a.x - b.x, a.y - b.y);
      if (last) zoom(last / dist, (a.x + b.x) / 2, (a.y + b.y) / 2);
      last = dist;
    }
  });
  const end = e => { pointers.delete(e.pointerId); last = null; };
  stage.addEventListener('pointerup', end);
  stage.addEventListener('pointercancel', end);
  new ResizeObserver(() => placeMarkers()).observe(stage);
  // A tap on the plan (not a pan: the finger barely moved) places the picked device.
  let down = null;
  stage.addEventListener('pointerdown', e => { down = { x: e.clientX, y: e.clientY }; }, true);
  stage.addEventListener('click', e => {
    if (!plan.editing || !plan.picked || !down || e.target.closest('.marker, .fit')) return;
    if (Math.hypot(e.clientX - down.x, e.clientY - down.y) > 6) return;
    placePicked(e.clientX, e.clientY);
  });
}

// --- plans: choosing, adding, replacing --------------------------------------

async function loadPlans(selectId) {
  plan.list = (await api('api/plans')).plans;
  const want = selectId || plan.id || store('devices.plan');
  const pick = plan.list.find(p => p.id === want) || plan.list[0];
  await choose(pick ? pick.id : null);
}

async function choose(id) {
  plan.id = id;
  plan.doc = id ? await api(`api/plans/${encodeURIComponent(id)}`) : null;
  if (id) store('devices.plan', id);
  drawTabs();
  drawDrawing();
  document.getElementById('plan-body').hidden = !plan.doc;
  if (plan.doc) requestAnimationFrame(fit);
  fillTray();
}

function drawTabs() {
  const tabs = document.getElementById('plan-tabs');
  tabs.replaceChildren(...plan.list.map(p => {
    const b = document.createElement('button');
    b.className = 'tab' + (p.id === plan.id ? ' current' : '');
    b.textContent = p.name;
    b.addEventListener('click', () => choose(p.id).catch(e => alert(e.message)));
    return b;
  }));
  document.getElementById('plan-menu').hidden = !plan.doc;
  document.getElementById('plan-edit').hidden = !plan.doc;
  if (window.roomsShow) roomsShow();
}

function pickFile(then) {
  const input = document.createElement('input');
  input.type = 'file'; input.accept = '.dxf,image/vnd.dxf,application/dxf';
  input.addEventListener('change', () => { if (input.files[0]) then(input.files[0]); });
  input.click();
}

function wirePlanButtons() {
  document.getElementById('plan-add').addEventListener('click', () => pickFile(async file => {
    const name = prompt(t('devices.plan_name_prompt'), file.name.replace(/\.dxf$/i, ''));
    if (name === null) return;
    try {
      const doc = await upload(`api/plans?name=${encodeURIComponent(name)}&source=${encodeURIComponent(file.name)}`, file);
      await loadPlans(doc.id);
    } catch (e) { alert(e.message); }
  }));
  document.getElementById('plan-replace').addEventListener('click', () => pickFile(async file => {
    try {
      await upload(`api/plans/${encodeURIComponent(plan.id)}?source=${encodeURIComponent(file.name)}`, file, 'PUT');
      await loadPlans(plan.id);
    } catch (e) { alert(e.message); }
  }));
  document.getElementById('plan-rename').addEventListener('click', async () => {
    const name = prompt(t('devices.plan_rename'), plan.doc.name);
    if (!name) return;
    try {
      await api(`api/plans/${encodeURIComponent(plan.id)}`, { method: 'PATCH', body: JSON.stringify({ name }) });
      await loadPlans(plan.id);
    } catch (e) { alert(e.message); }
  });
  document.getElementById('plan-delete').addEventListener('click', async () => {
    if (!confirm(t('devices.plan_delete_confirm', { name: plan.doc.name }))) return;
    try {
      await api(`api/plans/${encodeURIComponent(plan.id)}`, { method: 'DELETE' });
      plan.id = null;
      devices = (await api('api/devices')).devices;
      await loadPlans();
      render();
    } catch (e) { alert(e.message); }
  });
  document.getElementById('plan-fit').addEventListener('click', fit);
  document.getElementById('plan-edit').addEventListener('click', () => {
    plan.editing = !plan.editing;
    if (!plan.editing) plan.picked = null;
    fillTray(); placeMarkers();
    const b = document.getElementById('plan-edit');
    b.textContent = t(plan.editing ? 'devices.plan_done' : 'devices.plan_edit');
    b.classList.toggle('primary', plan.editing);
    document.getElementById('plan-tray-wrap').hidden = !plan.editing;
    document.getElementById('plan-stage').classList.toggle('editing', plan.editing);
    if (!plan.editing && ident.on) identSet(false);
  });
  document.getElementById('plan-identify').addEventListener('click', () => identSet(!ident.on));
  document.querySelectorAll('#plan-menu button').forEach(b =>
    b.addEventListener('click', () => b.closest('details').removeAttribute('open')));
}

// Called by app.js after every render: the markers and the tray follow the list.
window.planRender = () => { placeMarkers(); fillTray(); };
window.planBusy = () => plan.dragging;
// The map tab was hidden while the plan loaded, so its first fit had no size.
window.planShown = () => { if (plan.doc) { fit(); placeMarkers(); } };

window.planStart = async () => {
  wirePlanButtons();
  wirePanZoom();
  wireRotation();
  wireHere();
  if (window.roomsStart) roomsStart();
  await loadPlans();
  peopleTick();
  if (window.findStart) window.findStart();
};
