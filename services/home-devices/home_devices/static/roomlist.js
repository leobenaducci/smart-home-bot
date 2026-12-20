'use strict';
// The Rooms page: every room with what is in it, the way a lights app shows a
// house -- one card a room, the room's reading at the top, one switch for all
// its lights, and each device a tile that switches it. Built from the same
// `devices` list the other two pages draw (app.js), so it never disagrees with
// them; app.js calls roomsRender() after every refresh.

const LIGHTS = ['light'];          // what the room's own switch turns on and off

function roomReading(list) {
  // The room's temperature and humidity: the average of what reports one,
  // rounded -- two thermometers in a room should not make two headings.
  const avg = key => {
    const v = list.map(d => (d.readings || {})[key]).filter(Boolean).map(r => r.value);
    return v.length ? Math.round(v.reduce((a, b) => a + b, 0) / v.length) : null;
  };
  const tC = avg('temperature'), h = avg('humidity');
  return [tC !== null ? `🌡️ ${tC}°` : '', h !== null ? `💧 ${h}%` : ''].filter(Boolean).join('  ');
}

function tileState(d) {
  if (d.missing) return t('devices.missing');
  const r = typeof readingText === 'function' ? readingText(d) : '';
  const st = (d.primary_state || {}).state;
  if (d.kind === 'light' || d.kind === 'switch' || d.kind === 'plug' || d.kind === 'fan') {
    if (ON.includes(st)) {
      const b = ((d.primary_state || {}).attributes || {}).brightness;
      return b ? `${Math.round(b / 2.55)}%` : t('devices.state_on');
    }
    if (st === 'off') return t('devices.state_off');
  }
  return [r, st && !r ? stateText(d) : ''].filter(Boolean).join(' · ');
}

async function act(d, action) {
  const { device } = await api(`api/devices/${encodeURIComponent(d.id)}/action`,
    { method: 'POST', body: JSON.stringify({ action }) });
  devices = devices.map(x => x.id === d.id ? device : x);
}

function tile(d) {
  const on = ON.includes((d.primary_state || {}).state);
  const can = !d.missing && (d.actions || []).includes('toggle');
  const el = document.createElement(can ? 'button' : 'div');
  el.className = 'tile' + (on ? ' on' : '') + (d.missing ? ' missing' : '') + (can ? '' : ' still');
  const icon = document.createElement('span');
  icon.className = 'tile-icon';
  if (d.missing) icon.append(missingGlyph(d)); else icon.textContent = iconOf(d);
  const name = document.createElement('span');
  name.className = 'tile-name'; name.textContent = d.name;
  const state = document.createElement('span');
  state.className = 'tile-state'; state.textContent = tileState(d);
  el.append(icon, name, state);
  el.title = d.name;
  if (can) el.addEventListener('click', async () => {
    el.disabled = true;
    try { await act(d, on ? 'off' : 'on'); render(); }
    catch (e) { alert(e.message); el.disabled = false; }
  });
  return el;
}

function roomCard(room, list) {
  const card = document.createElement('section');
  card.className = 'room-card' + (room ? '' : ' unplaced');
  const head = document.createElement('div');
  head.className = 'room-card-head';
  const title = document.createElement('h2');
  title.textContent = room || t('devices.rooms_none');
  const count = document.createElement('span');
  count.className = 'count'; count.textContent = `(${list.length})`;
  title.append(' ', count);
  head.append(title);
  const reading = roomReading(list);
  if (reading) {
    const r = document.createElement('span');
    r.className = 'room-reading'; r.textContent = reading;
    head.append(r);
  }
  // One switch for the room's lights, as the lights extension has: off when
  // any is on (the dark-room case is "turn it all off"), otherwise on.
  const lights = list.filter(d => LIGHTS.includes(d.kind) && !d.missing && (d.actions || []).includes('toggle'));
  if (room && lights.length) {
    const anyOn = lights.some(d => ON.includes((d.primary_state || {}).state));
    const b = document.createElement('button');
    b.className = 'power' + (anyOn ? ' on' : '');
    b.textContent = anyOn ? t('devices.room_off') : t('devices.room_on');
    b.addEventListener('click', async () => {
      b.disabled = true;
      const action = anyOn ? 'off' : 'on';
      const results = await Promise.allSettled(lights.map(d => act(d, action)));
      const failed = lights.filter((d, i) => results[i].status === 'rejected').map(d => d.name);
      render();
      // Name the ones that did not answer: "the room is off" with one lamp
      // still lit is worse than an error.
      if (failed.length) alert(t('devices.room_failed', { names: failed.join(', ') }));
    });
    head.append(b);
  }
  const grid = document.createElement('div');
  grid.className = 'tiles';
  grid.append(...list.map(tile));
  card.append(head, grid);
  return card;
}

window.roomsRender = function () {
  const host = document.getElementById('room-cards');
  if (!host) return;
  // Leave a card alone while one of its buttons is waiting on a device.
  if (host.querySelector('button:disabled')) return;
  const active = devices.filter(d => d.status === 'active');
  const byRoom = new Map();
  for (const d of active) {
    const room = (d.room || '').trim();
    if (!byRoom.has(room)) byRoom.set(room, []);
    byRoom.get(room).push(d);
  }
  const rooms = [...byRoom.keys()].filter(Boolean).sort((a, b) => a.localeCompare(b));
  const sortIn = list => list.sort((a, b) =>
    (LIGHTS.includes(b.kind) - LIGHTS.includes(a.kind)) || a.name.localeCompare(b.name));
  const cards = rooms.map(r => roomCard(r, sortIn(byRoom.get(r))));
  if (byRoom.has('')) cards.push(roomCard('', sortIn(byRoom.get(''))));
  host.replaceChildren(...cards);
  document.getElementById('rooms-empty').hidden = rooms.length > 0;
};
