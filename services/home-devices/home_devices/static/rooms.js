'use strict';
// The room editor: a plan made from a sketch (rooms as named outlines --
// rectangles, L's, any shape -- doors as segments, in metres: what a headset
// walk of the house comes out as) can be corrected here.
//
//   tap a room            select it; drag it to move it
//   drag a wall           push it in or out (the walls beside it stretch)
//   drag a corner         move it; a straight wall it ends stays straight, so a
//                         rectangle's corner resizes the rectangle
//   double-tap a wall     add a step there: two corners, then drag one half of
//                         the wall to make an L or a notch
//   Delete                the selected corner (a room keeps at least three),
//                         or else the room or door
//
// Everything snaps to the other rooms' corners and to the corners the walk
// touched (the dots under the rooms), or to 5 cm. Saving turns the sketch
// back into the plan, so the room tint, a device taking its room's name and
// the assistant all see the change.
//
// Shares plan.js's and app.js's globals: plan, el, toDrawing, setView,
// loadPlans, api, t, devices, render.
const rooms = { on: false, sk: null, sel: null, undo: [], turns: 0, lastTap: null };

const NUDGE = 0.05, SNAP_PX = 12, EPS = 1e-6;
const clone = o => JSON.parse(JSON.stringify(o));
const r3 = v => Math.round(v * 1000) / 1000;

function pxToUnits() {
  const m = document.getElementById('plan-svg').getScreenCTM();
  return m ? 1 / Math.abs(m.a) : 0.05;
}

function remember(snapshot) {
  rooms.undo.push(snapshot || clone({ sk: rooms.sk, turns: rooms.turns }));
  if (rooms.undo.length > 80) rooms.undo.shift();
  document.getElementById('rooms-undo').disabled = false;
}

function selectedRoom() {
  return rooms.sel && rooms.sel.type === 'room' ? rooms.sk.rooms.find(r => r.id === rooms.sel.id) : null;
}

const hasVertex = () => rooms.sel && rooms.sel.v !== null && rooms.sel.v !== undefined;

// --- geometry --------------------------------------------------------------------

function inside(poly, x, y) {
  let c = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) c = !c;
  }
  return c;
}

// Good enough for a label while editing: the corners' average, or, when that
// falls outside (an L), the middle of the widest run across the shape there.
function labelAt(poly) {
  const cx = poly.reduce((a, p) => a + p[0], 0) / poly.length;
  const cy = poly.reduce((a, p) => a + p[1], 0) / poly.length;
  if (inside(poly, cx, cy)) return [cx, cy];
  const xs = [];
  poly.forEach((a, i) => {
    const b = poly[(i + 1) % poly.length];
    if ((a[1] > cy) !== (b[1] > cy)) xs.push(a[0] + (cy - a[1]) * (b[0] - a[0]) / (b[1] - a[1]));
  });
  xs.sort((a, b) => a - b);
  let best = null;
  for (let k = 0; k + 1 < xs.length; k += 2) if (!best || xs[k + 1] - xs[k] > best[1] - best[0]) best = [xs[k], xs[k + 1]];
  return best ? [(best[0] + best[1]) / 2, cy] : [cx, cy];
}

function bbox(poly) {
  const xs = poly.map(p => p[0]), ys = poly.map(p => p[1]);
  return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
}

// Two corners at the same place, or a corner in the middle of a straight
// wall, are leftovers of editing: dropped before saving.
function tidy(poly) {
  let p = poly.filter((q, i) => {
    const n = poly[(i + 1) % poly.length];
    return Math.hypot(q[0] - n[0], q[1] - n[1]) > 0.002;
  });
  let changed = true;
  while (changed && p.length > 3) {
    changed = false;
    for (let i = 0; i < p.length; i++) {
      const a = p[(i - 1 + p.length) % p.length], b = p[i], c = p[(i + 1) % p.length];
      const cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]);
      if (Math.abs(cross) < 1e-4) { p.splice(i, 1); changed = true; break; }
    }
  }
  return p.map(q => [r3(q[0]), r3(q[1])]);
}

// --- drawing -----------------------------------------------------------------------

function drawRooms() {
  const svg = document.getElementById('plan-svg');
  svg.querySelector('g.sketch')?.remove();
  if (!rooms.on) return;
  const g = el('g', { class: 'sketch' });
  const u = pxToUnits();
  for (const [x, y, kind] of rooms.sk.points || []) {
    g.append(el('circle', { class: kind === 'door' ? 'ref at-door' : 'ref', cx: x, cy: -y, r: 3 * u }));
  }
  // The selected room last, so it and its handles sit above its neighbours.
  const selId = rooms.sel && rooms.sel.type === 'room' ? rooms.sel.id : null;
  const order = rooms.sk.rooms.slice().sort((a, b) => (a.id === selId) - (b.id === selId));
  order.forEach(r => {
    const sel = r.id === selId;
    const shape = el('polygon', { class: 'room' + (sel ? ' sel' : ''),
      points: r.poly.map(p => `${p[0]},${-p[1]}`).join(' ') });
    shape.addEventListener('pointerdown', e => grab(e, { type: 'room', id: r.id, part: 'body' }));
    g.append(shape);
    const [lx, ly] = labelAt(r.poly), b = bbox(r.poly);
    const label = el('text', { class: 'name', x: lx, y: -ly,
      // Readable at the whole-house zoom, never wider than the room.
      'font-size': Math.min(Math.max(13 * u, 0.12), Math.min(b.x1 - b.x0, b.y1 - b.y0) / 3, 0.6),
      'text-anchor': 'middle', 'dominant-baseline': 'central' });
    label.textContent = r.name;
    g.append(label);
    if (!sel) return;
    const w = Math.max(10 * u, 0.08);
    r.poly.forEach((a, i) => {
      const c = r.poly[(i + 1) % r.poly.length];
      const horiz = Math.abs(a[1] - c[1]) < EPS, vert = Math.abs(a[0] - c[0]) < EPS;
      const edge = el('line', { class: 'edge' + (horiz ? ' h' : vert ? ' v' : ''),
        x1: a[0], y1: -a[1], x2: c[0], y2: -c[1], 'stroke-width': w });
      edge.addEventListener('pointerdown', e => grab(e, { type: 'room', id: r.id, part: 'edge', i }));
      g.append(edge);
    });
    r.poly.forEach((p, i) => {
      const on = rooms.sel.v === i;
      const v = el('circle', { class: 'vertex' + (on ? ' on' : ''), cx: p[0], cy: -p[1], r: (on ? 9 : 7) * u });
      v.addEventListener('pointerdown', e => grab(e, { type: 'room', id: r.id, part: 'vertex', i }));
      g.append(v);
    });
  });
  rooms.sk.doors.forEach((d, i) => {
    const sel = rooms.sel && rooms.sel.type === 'door' && rooms.sel.i === i;
    const ln = el('line', { class: 'door' + (sel ? ' sel' : ''), x1: d.x1, y1: -d.y1, x2: d.x2, y2: -d.y2,
      'stroke-width': Math.min(Math.max(4 * u, 0.05), 0.15) });
    ln.addEventListener('pointerdown', e => grab(e, { type: 'door', i, part: 'body' }));
    g.append(ln);
    if (sel) {
      for (const end of ['1', '2']) {
        const c = el('circle', { class: 'end', cx: d['x' + end], cy: -d['y' + end], r: 8 * u });
        c.addEventListener('pointerdown', e => grab(e, { type: 'door', i, part: end }));
        g.append(c);
      }
    }
  });
  svg.append(g);
  document.getElementById('rooms-rename').disabled = !selectedRoom();
  document.getElementById('rooms-delete').disabled = !rooms.sel;
}

// --- snapping ------------------------------------------------------------------------

// Where a coordinate along `axis` (0: x, 1: y) may land: another room's corner
// or one the walk touched, if within a finger's reach on screen; else the
// nearest 5 cm. Returns [value, whether it landed on something].
function snapAxis(v, axis, skipId) {
  const reach = SNAP_PX * pxToUnits();
  let best = null;
  const offer = c => { if (Math.abs(c - v) <= reach && (best === null || Math.abs(c - v) < Math.abs(best - v))) best = c; };
  rooms.sk.rooms.forEach(r => { if (r.id !== skipId) r.poly.forEach(p => offer(p[axis])); });
  (rooms.sk.points || []).forEach(p => offer(p[axis]));
  return best === null ? [Math.round(v / NUDGE) * NUDGE, false] : [best, true];
}
const snap = (v, axis, skipId) => snapAxis(v, axis, skipId)[0];

// A whole shape moving by (dx, dy): the corner that snaps closest decides,
// per axis, so the room lands flush against whatever it is dragged to.
function snapShift(poly, dx, dy, skipId) {
  const out = [dx, dy];
  for (const axis of [0, 1]) {
    const d = axis ? dy : dx;
    let best = null;
    for (const p of poly) {
      const [s, hit] = snapAxis(p[axis] + d, axis, skipId);
      if (hit && (best === null || Math.abs(s - p[axis] - d) < Math.abs(best - d))) best = s - p[axis];
    }
    out[axis] = best === null ? Math.round(d / NUDGE) * NUDGE : best;
  }
  return out;
}

// --- dragging ------------------------------------------------------------------------

function grab(e, what) {
  if (e.button !== undefined && e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  // A double tap on a wall adds a step there. Counted here rather than with
  // `dblclick`: every press redraws the handles, so the browser never sees
  // two clicks on one element.
  const now = Date.now(), last = rooms.lastTap;
  rooms.lastTap = null;
  if (what.part === 'edge' && last && last.id === what.id && last.i === what.i && now - last.at < 400 &&
      Math.hypot(e.clientX - last.x, e.clientY - last.y) < 12) {
    const r = rooms.sk.rooms.find(x => x.id === what.id);
    if (r) { split(r, what.i, e); return; }
  }
  rooms.sel = what.type === 'room'
    ? { type: 'room', id: what.id, v: what.part === 'vertex' ? what.i : null }
    : { type: 'door', i: what.i };
  const start = toDrawing(e.clientX, e.clientY);
  if (!start) return;
  const before = clone({ sk: rooms.sk, turns: rooms.turns });
  let moved = false;
  const room = what.type === 'room' ? rooms.sk.rooms.find(r => r.id === what.id) : null;
  const door = what.type === 'door' ? rooms.sk.doors[what.i] : null;
  const orig = clone(room ? room.poly : door);
  const move = ev => {
    const p = toDrawing(ev.clientX, ev.clientY);
    if (!p) return;
    const dx = p.x - start.x, dy = p.y - start.y;
    if (!moved && Math.hypot(dx, dy) < 4 * pxToUnits()) return;
    moved = true;
    if (room) {
      if (what.part === 'body') moveRoom(room, orig, dx, dy);
      else if (what.part === 'edge') moveEdge(room, orig, what.i, dx, dy);
      else moveVertex(room, orig, what.i, dx, dy, true);
    } else dragDoor(door, orig, what.part, dx, dy);
    drawRooms();
  };
  const up = () => {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    window.removeEventListener('pointercancel', up);
    if (moved) remember(before);
    else if (what.part === 'edge') rooms.lastTap = { id: what.id, i: what.i, at: Date.now(), x: e.clientX, y: e.clientY };
    drawRooms();
  };
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
  window.addEventListener('pointercancel', up);
  drawRooms();
}

function moveRoom(r, o, dx, dy) {
  const [sx, sy] = snapShift(o, dx, dy, r.id);
  r.poly = o.map(p => [r3(p[0] + sx), r3(p[1] + sy)]);
}

// A wall pushed along its normal: a straight one lands on a snap line, a
// slanted one just follows the finger.
function moveEdge(r, o, i, dx, dy) {
  const j = (i + 1) % o.length, a = o[i], b = o[j];
  const poly = clone(o);
  if (Math.abs(a[1] - b[1]) < EPS) {
    const y = r3(snap(a[1] + dy, 1, r.id));
    poly[i][1] = y; poly[j][1] = y;
  } else if (Math.abs(a[0] - b[0]) < EPS) {
    const x = r3(snap(a[0] + dx, 0, r.id));
    poly[i][0] = x; poly[j][0] = x;
  } else {
    const ex = b[0] - a[0], ey = b[1] - a[1], L = Math.hypot(ex, ey);
    const nx = -ey / L, ny = ex / L, k = dx * nx + dy * ny;
    for (const q of [i, j]) { poly[q][0] = r3(o[q][0] + k * nx); poly[q][1] = r3(o[q][1] + k * ny); }
  }
  r.poly = poly;
}

// A corner moved; a straight wall ending at it stays straight (the corner at
// its other end follows on that one axis), so a rectangle stays a rectangle.
function moveVertex(r, o, i, dx, dy, snapping) {
  const n = o.length, poly = clone(o);
  const x = r3(snapping ? snap(o[i][0] + dx, 0, r.id) : o[i][0] + dx);
  const y = r3(snapping ? snap(o[i][1] + dy, 1, r.id) : o[i][1] + dy);
  for (const k of [(i - 1 + n) % n, (i + 1) % n]) {
    if (Math.abs(o[k][1] - o[i][1]) < EPS) poly[k][1] = y;
    if (Math.abs(o[k][0] - o[i][0]) < EPS) poly[k][0] = x;
  }
  poly[i] = [x, y];
  r.poly = poly;
}

function dragDoor(d, o, part, dx, dy) {
  const ends = part === 'body' ? ['1', '2'] : [part];
  for (const k of ends) {
    d['x' + k] = r3(snap(o['x' + k] + dx, 0, null));
    d['y' + k] = r3(snap(o['y' + k] + dy, 1, null));
  }
}

// Two corners where the wall was double-tapped: a step, so one half of the
// wall can be dragged out of line with the other.
function split(r, i, e) {
  const p = toDrawing(e.clientX, e.clientY);
  if (!p || r.poly.length + 2 > 64) return;
  remember();
  const a = r.poly[i], b = r.poly[(i + 1) % r.poly.length];
  const ex = b[0] - a[0], ey = b[1] - a[1];
  const k = Math.max(0.05, Math.min(0.95, ((p.x - a[0]) * ex + (p.y - a[1]) * ey) / (ex * ex + ey * ey)));
  let q = [a[0] + k * ex, a[1] + k * ey];
  if (Math.abs(ey) < EPS) q = [r3(snap(q[0], 0, null)), a[1]];
  else if (Math.abs(ex) < EPS) q = [a[0], r3(snap(q[1], 1, null))];
  r.poly.splice(i + 1, 0, [...q], [...q]);
  rooms.sel = { type: 'room', id: r.id, v: i + 2 };
  drawRooms();
}

// --- the toolbar -----------------------------------------------------------------------

function viewCentre() {
  const v = plan.view;
  return v ? { x: v.x + v.w / 2, y: -(v.y + v.h / 2) } : { x: 0, y: 0 };
}

function addRoom() {
  remember();
  const c = viewCentre(), n = rooms.sk.rooms.length + 1;
  const id = 'n' + Date.now().toString(36);
  const x = r3(c.x - 1.5), y = r3(c.y - 1.5);
  rooms.sk.rooms.push({ id, name: `${t('devices.rooms_new')} ${n}`,
    poly: [[x, y], [r3(x + 3), y], [r3(x + 3), r3(y + 3)], [x, r3(y + 3)]] });
  rooms.sel = { type: 'room', id, v: null };
  drawRooms();
}

function addDoor() {
  remember();
  const c = viewCentre();
  rooms.sk.doors.push({ x1: r3(c.x - 0.45), y1: r3(c.y), x2: r3(c.x + 0.45), y2: r3(c.y) });
  rooms.sel = { type: 'door', i: rooms.sk.doors.length - 1 };
  drawRooms();
}

function renameRoom() {
  const r = selectedRoom();
  if (!r) return;
  const name = prompt(t('devices.rooms_name_prompt'), r.name);
  if (name === null || !name.trim()) return;
  remember();
  r.name = name.trim().slice(0, 40);
  drawRooms();
}

function deleteSelected() {
  if (!rooms.sel) return;
  const r = selectedRoom();
  if (r && hasVertex()) {   // a corner, when one is selected
    if (r.poly.length <= 3) return;
    remember();
    r.poly.splice(rooms.sel.v, 1);
    rooms.sel.v = null;
    drawRooms();
    return;
  }
  remember();
  if (rooms.sel.type === 'room') rooms.sk.rooms = rooms.sk.rooms.filter(x => x.id !== rooms.sel.id);
  else rooms.sk.doors.splice(rooms.sel.i, 1);
  rooms.sel = null;
  drawRooms();
}

// A quarter turn clockwise about the origin: what was up is now to the right.
// The devices on this plan turn with it when the plan is saved.
const turnPoint = (x, y) => [y, -x];
function rotate() {
  remember();
  rooms.sk.rooms.forEach(r => { r.poly = r.poly.map(p => turnPoint(p[0], p[1]).map(r3)); });
  rooms.sk.doors.forEach(d => {
    [d.x1, d.y1] = turnPoint(d.x1, d.y1).map(r3);
    [d.x2, d.y2] = turnPoint(d.x2, d.y2).map(r3);
  });
  rooms.sk.points = (rooms.sk.points || []).map(([x, y, k]) => [...turnPoint(x, y).map(r3), k]);
  (rooms.sk.areas || []).forEach(a => { a.poly = a.poly.map(p => turnPoint(p[0], p[1]).map(r3)); });
  rooms.turns = (rooms.turns + 1) % 4;
  fitSketch();
}

// The view around the sketch's rooms, as the plan's own Fit does for a drawing.
function fitSketch() {
  const all = rooms.sk.rooms.flatMap(r => r.poly);
  if (!all.length) { drawRooms(); return; }
  const b = bbox(all), pad = 1;
  setView({ x: b.x0 - pad, y: -b.y1 - pad, w: b.x1 - b.x0 + 2 * pad, h: b.y1 - b.y0 + 2 * pad });
}

function undo() {
  const last = rooms.undo.pop();
  if (!last) return;
  const turned = rooms.turns !== last.turns;
  rooms.sk = last.sk; rooms.turns = last.turns; rooms.sel = null;
  document.getElementById('rooms-undo').disabled = !rooms.undo.length;
  if (turned) fitSketch(); else drawRooms();
}

async function save() {
  const btn = document.getElementById('rooms-save');
  btn.disabled = true;
  try {
    const id = plan.id;
    const sk = clone(rooms.sk);
    sk.rooms.forEach(r => { r.poly = tidy(r.poly); });
    await api(`api/plans/${encodeURIComponent(id)}/sketch`, { method: 'PUT', body: JSON.stringify(sk) });
    // The devices on the plan turn with it, so each stays in its room.
    if (rooms.turns) {
      for (const d of devices.filter(d => (d.position || {}).plan === id)) {
        let [x, y] = [d.position.x, d.position.y];
        for (let k = 0; k < rooms.turns; k++) [x, y] = turnPoint(x, y);
        await api(`api/devices/${encodeURIComponent(d.id)}`,
          { method: 'PATCH', body: JSON.stringify({ position: { plan: id, x: r3(x), y: r3(y) }, room: d.room }) });
      }
    }
    leave(true);
    devices = (await api('api/devices')).devices;
    await loadPlans(id);
    render();
  } catch (e) { alert(e.message); }
  finally { btn.disabled = false; }
}

// A sketch saved before rooms could be any shape has rectangles: as outlines.
function asOutlines(sk) {
  sk.rooms = sk.rooms.map(r => r.poly ? r : { id: r.id, name: r.name,
    poly: [[r.x, r.y], [r.x + r.w, r.y], [r.x + r.w, r.y + r.h], [r.x, r.y + r.h]] });
  sk.doors = sk.doors || [];
  return sk;
}

function enter() {
  if (!plan.doc || !plan.doc.sketch) return;
  if (plan.editing) document.getElementById('plan-edit').click();   // not both editors at once
  rooms.on = true;
  rooms.sk = asOutlines(clone(plan.doc.sketch));
  rooms.sel = null; rooms.undo = []; rooms.turns = 0;
  document.getElementById('rooms-undo').disabled = true;
  document.getElementById('rooms-bar').hidden = false;
  document.getElementById('plan-rooms').hidden = true;
  document.getElementById('plan-edit').hidden = true;
  document.getElementById('plan-stage').classList.add('rooms');
  fitSketch();
}

function leave(saved) {
  if (!saved && rooms.undo.length && !confirm(t('devices.rooms_unsaved'))) return;
  rooms.on = false; rooms.sel = null;
  document.getElementById('rooms-bar').hidden = true;
  document.getElementById('plan-stage').classList.remove('rooms');
  document.getElementById('plan-edit').hidden = !plan.doc;
  document.getElementById('plan-rooms').hidden = !(plan.doc && plan.doc.sketch);
  drawRooms();
}

window.roomsRedraw = () => { if (rooms.on) drawRooms(); };
window.roomsShow = () => {
  if (rooms.on && (!plan.doc || !plan.doc.sketch)) leave(true);
  document.getElementById('plan-rooms').hidden = rooms.on || !(plan.doc && plan.doc.sketch);
};

window.roomsStart = () => {
  document.getElementById('plan-rooms').addEventListener('click', enter);
  document.getElementById('rooms-add').addEventListener('click', addRoom);
  document.getElementById('rooms-door').addEventListener('click', addDoor);
  document.getElementById('rooms-rename').addEventListener('click', renameRoom);
  document.getElementById('rooms-delete').addEventListener('click', deleteSelected);
  document.getElementById('rooms-rotate').addEventListener('click', rotate);
  document.getElementById('rooms-undo').addEventListener('click', undo);
  document.getElementById('rooms-save').addEventListener('click', save);
  document.getElementById('rooms-cancel').addEventListener('click', () => leave(false));
  // A tap on empty plan clears the selection; arrows nudge it 5 cm.
  document.getElementById('plan-svg').addEventListener('pointerdown', e => {
    if (rooms.on && e.target.closest('g.sketch') === null && rooms.sel) { rooms.sel = null; drawRooms(); }
  });
  window.addEventListener('keydown', e => {
    if (!rooms.on || !rooms.sel || e.target.closest('input, textarea')) return;
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); deleteSelected(); return; }
    const step = { ArrowLeft: [-NUDGE, 0], ArrowRight: [NUDGE, 0], ArrowUp: [0, NUDGE], ArrowDown: [0, -NUDGE] }[e.key];
    if (!step) return;
    e.preventDefault();
    remember();
    const r = selectedRoom();
    if (r && hasVertex()) moveVertex(r, clone(r.poly), rooms.sel.v, step[0], step[1], false);
    else if (r) r.poly = r.poly.map(p => [r3(p[0] + step[0]), r3(p[1] + step[1])]);
    else {
      const d = rooms.sk.doors[rooms.sel.i];
      d.x1 = r3(d.x1 + step[0]); d.x2 = r3(d.x2 + step[0]); d.y1 = r3(d.y1 + step[1]); d.y2 = r3(d.y2 + step[1]);
    }
    drawRooms();
  });
};
