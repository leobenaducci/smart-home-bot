'use strict';
// The room editor: a plan made from a sketch (rooms as named rectangles,
// doors as segments, in metres -- what a headset walk of the house comes out
// as) can be corrected here. Tap a room to select it; drag it to move it, drag
// one of its edges to resize it; edges snap to the other rooms and to the
// corners the walk touched (the dots under the rooms). Doors move the same
// way, by the line or by an end. Saving turns the sketch back into the plan,
// so the room tint, a device taking its room's name and the assistant all see
// the change.
//
// Shares plan.js's and app.js's globals: plan, el, toDrawing, setView, fit,
// loadPlans, api, t, devices, render.
const rooms = { on: false, sk: null, sel: null, undo: [], turns: 0, drag: null };

const NUDGE = 0.05, SNAP_PX = 12, MIN = 0.3;
const clone = o => JSON.parse(JSON.stringify(o));
const r3 = v => Math.round(v * 1000) / 1000;

function pxToUnits() {
  const m = document.getElementById('plan-svg').getScreenCTM();
  return m ? 1 / Math.abs(m.a) : 0.05;
}

function remember() {
  rooms.undo.push(clone({ sk: rooms.sk, turns: rooms.turns }));
  if (rooms.undo.length > 60) rooms.undo.shift();
  document.getElementById('rooms-undo').disabled = false;
}

// --- drawing -----------------------------------------------------------------

function drawRooms() {
  const svg = document.getElementById('plan-svg');
  svg.querySelector('g.sketch')?.remove();
  if (!rooms.on) return;
  const g = el('g', { class: 'sketch' });
  const u = pxToUnits();
  for (const [x, y, kind] of rooms.sk.points || []) {
    g.append(el('circle', { class: kind === 'door' ? 'ref at-door' : 'ref', cx: x, cy: -y, r: 3 * u }));
  }
  // The selected room last, so it and its edge handles sit above its neighbours.
  const order = rooms.sk.rooms.slice().sort((a, b) =>
    (rooms.sel && rooms.sel.id === a.id ? 1 : 0) - (rooms.sel && rooms.sel.id === b.id ? 1 : 0));
  order.forEach(r => {
    const sel = rooms.sel && rooms.sel.type === 'room' && rooms.sel.id === r.id;
    const rect = el('rect', { class: 'room' + (sel ? ' sel' : ''), x: r.x, y: -(r.y + r.h), width: r.w, height: r.h });
    rect.addEventListener('pointerdown', e => grab(e, { type: 'room', id: r.id, part: 'body' }));
    g.append(rect);
    const label = el('text', { class: 'name', x: r.x + r.w / 2, y: -(r.y + r.h / 2),
      // Readable at the whole-house zoom, never wider than the room.
      'font-size': Math.min(Math.max(13 * u, 0.12), Math.min(r.w, r.h) / 3, 0.6), 'text-anchor': 'middle',
      'dominant-baseline': 'central' });
    label.textContent = r.name;
    g.append(label);
    if (sel) {
      const t = Math.max(10 * u, 0.08);
      const edges = {
        left: [r.x - t / 2, -(r.y + r.h), t, r.h], right: [r.x + r.w - t / 2, -(r.y + r.h), t, r.h],
        top: [r.x, -(r.y + r.h) - t / 2, r.w, t], bottom: [r.x, -r.y - t / 2, r.w, t],
      };
      for (const [part, [x, y, w, h]] of Object.entries(edges)) {
        const hnd = el('rect', { class: 'edge ' + part, x, y, width: w, height: h });
        hnd.addEventListener('pointerdown', e => grab(e, { type: 'room', id: r.id, part }));
        g.append(hnd);
      }
    }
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
  const one = rooms.sel && rooms.sel.type === 'room';
  document.getElementById('rooms-rename').disabled = !one;
  document.getElementById('rooms-delete').disabled = !rooms.sel;
}

// --- snapping ------------------------------------------------------------------

// Where an edge along `axis` (0: x, 1: y) may land: the other rooms' edges and
// the walk's touches, if one is within a finger's reach on screen.
function snap(v, axis, skipId) {
  const reach = SNAP_PX * pxToUnits();
  let best = null;
  const offer = c => { if (Math.abs(c - v) <= reach && (best === null || Math.abs(c - v) < Math.abs(best - v))) best = c; };
  rooms.sk.rooms.forEach(r => {
    if (r.id === skipId) return;
    if (axis === 0) { offer(r.x); offer(r.x + r.w); } else { offer(r.y); offer(r.y + r.h); }
  });
  (rooms.sk.points || []).forEach(p => offer(p[axis]));
  return best === null ? Math.round(v / NUDGE) * NUDGE : best;
}

// --- dragging --------------------------------------------------------------------

function grab(e, what) {
  if (e.button !== undefined && e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  rooms.sel = what.type === 'room' ? { type: 'room', id: what.id } : { type: 'door', i: what.i };
  const start = toDrawing(e.clientX, e.clientY);
  if (!start) return;
  const before = clone(rooms.sk);
  let moved = false;
  const room = what.type === 'room' ? rooms.sk.rooms.find(r => r.id === what.id) : null;
  const door = what.type === 'door' ? rooms.sk.doors[what.i] : null;
  const orig = clone(room || door);
  const move = ev => {
    const p = toDrawing(ev.clientX, ev.clientY);
    if (!p) return;
    const dx = p.x - start.x, dy = p.y - start.y;
    if (!moved && Math.hypot(dx, dy) < 4 * pxToUnits()) return;
    moved = true;
    if (room) dragRoom(room, orig, what.part, dx, dy);
    else dragDoor(door, orig, what.part, dx, dy);
    drawRooms();
  };
  const up = () => {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    window.removeEventListener('pointercancel', up);
    if (moved) { rooms.undo.push(clone({ sk: before, turns: rooms.turns })); document.getElementById('rooms-undo').disabled = false; }
    drawRooms();
  };
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
  window.addEventListener('pointercancel', up);
  drawRooms();
}

function dragRoom(r, o, part, dx, dy) {
  if (part === 'body') {
    // The nearer edge snaps; the room keeps its size.
    let x = o.x + dx, y = o.y + dy;
    const sx = snap(x, 0, r.id), sx2 = snap(x + o.w, 0, r.id);
    x = Math.abs(sx - x) <= Math.abs(sx2 - (x + o.w)) ? sx : sx2 - o.w;
    const sy = snap(y, 1, r.id), sy2 = snap(y + o.h, 1, r.id);
    y = Math.abs(sy - y) <= Math.abs(sy2 - (y + o.h)) ? sy : sy2 - o.h;
    r.x = r3(x); r.y = r3(y);
  } else if (part === 'left') {
    const x = Math.min(snap(o.x + dx, 0, r.id), o.x + o.w - MIN); r.w = r3(o.x + o.w - x); r.x = r3(x);
  } else if (part === 'right') {
    r.w = r3(Math.max(snap(o.x + o.w + dx, 0, r.id) - o.x, MIN));
  } else if (part === 'bottom') {
    const y = Math.min(snap(o.y + dy, 1, r.id), o.y + o.h - MIN); r.h = r3(o.y + o.h - y); r.y = r3(y);
  } else if (part === 'top') {
    r.h = r3(Math.max(snap(o.y + o.h + dy, 1, r.id) - o.y, MIN));
  }
}

function dragDoor(d, o, part, dx, dy) {
  const ends = part === 'body' ? ['1', '2'] : [part];
  for (const k of ends) {
    d['x' + k] = r3(snap(o['x' + k] + dx, 0, null));
    d['y' + k] = r3(snap(o['y' + k] + dy, 1, null));
  }
}

// --- the toolbar -----------------------------------------------------------------

function viewCentre() {
  const v = plan.view;
  return v ? { x: v.x + v.w / 2, y: -(v.y + v.h / 2) } : { x: 0, y: 0 };
}

function selectedRoom() {
  return rooms.sel && rooms.sel.type === 'room' ? rooms.sk.rooms.find(r => r.id === rooms.sel.id) : null;
}

function addRoom() {
  remember();
  const c = viewCentre(), n = rooms.sk.rooms.length + 1;
  let id = 'n' + Date.now().toString(36);
  const r = { id, name: `${t('devices.rooms_new')} ${n}`, x: r3(c.x - 1.5), y: r3(c.y - 1.5), w: 3, h: 3 };
  rooms.sk.rooms.push(r);
  rooms.sel = { type: 'room', id };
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
  remember();
  if (rooms.sel.type === 'room') rooms.sk.rooms = rooms.sk.rooms.filter(r => r.id !== rooms.sel.id);
  else rooms.sk.doors.splice(rooms.sel.i, 1);
  rooms.sel = null;
  drawRooms();
}

// A quarter turn clockwise about the origin: what was up is now to the right.
// The devices on this plan turn with it when the plan is saved.
const turnPoint = (x, y) => [y, -x];
function rotate() {
  remember();
  rooms.sk.rooms.forEach(r => {
    const [x, y] = turnPoint(r.x, r.y + r.h);
    Object.assign(r, { x: r3(x), y: r3(y), w: r.h, h: r.w });
  });
  rooms.sk.doors.forEach(d => {
    [d.x1, d.y1] = turnPoint(d.x1, d.y1).map(r3);
    [d.x2, d.y2] = turnPoint(d.x2, d.y2).map(r3);
  });
  rooms.sk.points = (rooms.sk.points || []).map(([x, y, k]) => [...turnPoint(x, y).map(r3), k]);
  rooms.turns = (rooms.turns + 1) % 4;
  fitSketch();
}

// The view around the sketch's rooms, as the plan's own Fit does for a drawing.
function fitSketch() {
  const xs = rooms.sk.rooms.flatMap(r => [r.x, r.x + r.w]), ys = rooms.sk.rooms.flatMap(r => [r.y, r.y + r.h]);
  if (!xs.length) return;
  const pad = 1;
  setView({ x: Math.min(...xs) - pad, y: -Math.max(...ys) - pad,
    w: Math.max(...xs) - Math.min(...xs) + 2 * pad, h: Math.max(...ys) - Math.min(...ys) + 2 * pad });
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
    await api(`api/plans/${encodeURIComponent(id)}/sketch`, { method: 'PUT', body: JSON.stringify(rooms.sk) });
    // The devices on the plan turn with it, so each stays in its room.
    for (let k = 0; k < rooms.turns; k++) {
      for (const d of devices.filter(d => (d.position || {}).plan === id)) {
        const [x, y] = turnPoint(d.position.x, d.position.y);
        d.position = { plan: id, x: r3(x), y: r3(y) };
      }
    }
    if (rooms.turns) {
      for (const d of devices.filter(d => (d.position || {}).plan === id)) {
        await api(`api/devices/${encodeURIComponent(d.id)}`,
          { method: 'PATCH', body: JSON.stringify({ position: d.position, room: d.room }) });
      }
    }
    leave(true);
    devices = (await api('api/devices')).devices;
    await loadPlans(id);
    render();
  } catch (e) { alert(e.message); }
  finally { btn.disabled = false; }
}

function enter() {
  if (!plan.doc || !plan.doc.sketch) return;
  if (plan.editing) document.getElementById('plan-edit').click();   // not both editors at once
  rooms.on = true;
  rooms.sk = clone(plan.doc.sketch);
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
    const step = { ArrowLeft: [-NUDGE, 0], ArrowRight: [NUDGE, 0], ArrowUp: [0, NUDGE], ArrowDown: [0, -NUDGE] }[e.key];
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); deleteSelected(); return; }
    if (!step) return;
    e.preventDefault();
    remember();
    if (rooms.sel.type === 'room') {
      const r = selectedRoom(); r.x = r3(r.x + step[0]); r.y = r3(r.y + step[1]);
    } else {
      const d = rooms.sk.doors[rooms.sel.i];
      d.x1 = r3(d.x1 + step[0]); d.x2 = r3(d.x2 + step[0]); d.y1 = r3(d.y1 + step[1]); d.y2 = r3(d.y2 + step[1]);
    }
    drawRooms();
  });
};
