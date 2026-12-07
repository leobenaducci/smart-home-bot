'use strict';
// Ubicación / Location: teach the house which room a phone is in, from what the
// phone hears, and register a tag (a cat's collar). The listening is done by the
// Alfred app (window.AndroidNearby, the app's Bluetooth/Wi-Fi scan); in a plain
// browser the section only says where to open it. Nothing here switches a device.

function nearbyBridge() { return window.AndroidNearby || null; }

// One scan through the app: resolves with {ble: [...], wifi: [...]}.
function nearbyScan(ms) {
  const bridge = nearbyBridge();
  if (!bridge) return Promise.reject(new Error(t('devices.locate_no_app')));
  return new Promise((resolve, reject) => {
    const cb = '__nearby' + Date.now() + Math.floor(Math.random() * 1000);
    const timer = setTimeout(() => { delete window[cb]; reject(new Error(t('devices.locate_scan_failed'))); }, ms + 8000);
    window[cb] = raw => {
      clearTimeout(timer); delete window[cb];
      try {
        const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
        if (r.error) reject(new Error(t('devices.locate_err_' + r.error))); else resolve(r);
      } catch (e) { reject(e); }
    };
    bridge.scan(ms, cb);
  });
}

const loc = { rooms: [], calibrated: {}, tags: [], busy: false, quality: null, stop: false };
const WALK_SAMPLES = 10;        // about forty seconds: a 3 s listen each, plus the post

function confText(c) { return t('devices.locate_conf_' + (c || 'none')); }

async function locLoad() {
  const [r, q] = await Promise.all([api('api/locate'), api('api/locate/quality').catch(() => null)]);
  Object.assign(loc, r);
  loc.quality = q;
  locRender();
}

// One room's line: how much was learned there, and how well it is told apart
// from the rest when one of its walks is left out.
function roomLine(room, n) {
  const q = loc.quality && loc.quality.rooms && loc.quality.rooms[room];
  const walks = q ? q.walks : 1;
  let line = t('devices.locate_room_walks', { room, walks, n });
  if (!q || q.accuracy === null || q.accuracy === undefined) return line + ' · ' + t('devices.locate_needs_walk');
  line += ' · ' + t('devices.locate_room_right', { pct: Math.round(q.accuracy * 100) });
  if (q.accuracy < 0.8 && q.confused_with && q.confused_with.length)
    line += ' · ' + t('devices.locate_confused', { other: q.confused_with.join(', ') });
  return line;
}

function locRender() {
  const sel = document.getElementById('loc-room');
  const keep = sel.value;
  sel.replaceChildren(...loc.rooms.map(r => new Option(`${r}${loc.calibrated[r] ? ` (${loc.calibrated[r]})` : ''}`, r)));
  if (keep) sel.value = keep;
  const done = Object.entries(loc.calibrated);
  const list = document.getElementById('loc-rooms');
  list.replaceChildren(...done.map(([room, n]) => {
    const row = document.createElement('div'); row.className = 'loc-row';
    const label = document.createElement('span');
    label.textContent = roomLine(room, n);
    const q = loc.quality && loc.quality.rooms && loc.quality.rooms[room];
    if (q && q.accuracy !== null && q.accuracy !== undefined) row.classList.add(q.accuracy >= 0.8 ? 'loc-good' : 'loc-weak');
    const forget = document.createElement('button');
    forget.textContent = t('devices.locate_forget');
    forget.addEventListener('click', async () => {
      if (!confirm(t('devices.locate_forget_confirm', { room }))) return;
      await api('api/locate/fingerprints?room=' + encodeURIComponent(room), { method: 'DELETE' });
      locLoad();
    });
    row.append(label, forget);
    return row;
  }));
  document.getElementById('loc-none').hidden = done.length > 0;
  const tags = document.getElementById('loc-tags');
  tags.replaceChildren(...loc.tags.map(tag => {
    const row = document.createElement('div'); row.className = 'loc-row';
    const label = document.createElement('span');
    const last = tag.last;
    const when = last ? Math.round((Date.now() / 1000 - last.at) / 60) : null;
    label.textContent = `🏷️ ${tag.name} — ` + (last
      ? t('devices.locate_tag_last', { room: last.room || t('devices.locate_unknown_room'), min: when })
      : t('devices.locate_tag_never'));
    const rm = document.createElement('button');
    rm.textContent = t('devices.locate_remove');
    rm.addEventListener('click', async () => {
      if (!confirm(t('devices.locate_remove_confirm', { name: tag.name }))) return;
      await api('api/locate/tags/' + encodeURIComponent(tag.id), { method: 'DELETE' });
      locLoad();
    });
    row.append(label, rm);
    return row;
  }));
}

function say(text) { document.getElementById('loc-status').textContent = text; }

async function guarded(fn) {
  if (loc.busy) return;
  loc.busy = true;
  document.querySelectorAll('#locate-section button:not(#loc-stop)').forEach(b => { b.disabled = true; });
  try { await fn(); } catch (e) { say(e.message); }
  loc.busy = false;
  document.querySelectorAll('#locate-section button').forEach(b => { b.disabled = false; });
}

// A walk around the room: a short listen every few seconds while the person
// moves, each saved under one walk id. A room is its spread, not one spot in it.
// Wi-Fi refreshes only every half minute or so on Android; the listens in
// between count on Bluetooth alone (the house drops the stale Wi-Fi).
async function learnHere() {
  const room = document.getElementById('loc-room').value;
  if (!room) return;
  const walk = 'w' + Date.now().toString(36) + Math.floor(Math.random() * 1296).toString(36);
  const bar = document.getElementById('loc-progress');
  const stop = document.getElementById('loc-stop');
  loc.stop = false;
  bar.value = 0; bar.max = WALK_SAMPLES; bar.hidden = false; stop.hidden = false;
  let saved = 0, failed = 0, last = null, gpsNote = '';
  try {
    for (let i = 0; i < WALK_SAMPLES && !loc.stop; i++) {
      say(t('devices.locate_walking', { room, i: i + 1, n: WALK_SAMPLES }) + gpsNote);
      const scan = await nearbyScan(3000);
      // How sharp the location fix is right now: metres under open sky, tens
      // of metres under a roof. Shown so an outdoor room visibly gets one.
      gpsNote = scan.gps && scan.gps.acc ? ' · ' + t('devices.locate_gps', { m: Math.round(scan.gps.acc) }) : '';
      if (scan.bt === 'off') { say(t('devices.locate_bt_off')); return; }
      try {
        last = await api('api/locate/fingerprints', { method: 'POST', body: JSON.stringify({ room, scan, walk }) });
        saved++;
      } catch (e) {
        if (++failed > 3) throw e;           // heard almost nothing, again and again
      }
      bar.value = i + 1;
    }
  } finally {
    bar.hidden = true; stop.hidden = true;
  }
  if (!saved) { say(t('devices.locate_walk_empty')); return; }
  await locLoad();
  const q = loc.quality && loc.quality.rooms && loc.quality.rooms[room];
  say(t('devices.locate_walk_done', { room, n: saved, walks: q ? q.walks : 1 }));
}

async function whereAmI() {
  say(t('devices.locate_listening'));
  const scan = await nearbyScan(3000);
  const r = await api('api/locate', { method: 'POST', body: JSON.stringify({ scan }) });
  if (!r.room) { say(t('devices.locate_cannot', { heard: r.heard })); return; }
  const others = r.candidates.slice(1).filter(c => c.share >= 0.1).map(c => `${c.room} ${Math.round(c.share * 100)}%`).join(', ');
  say(t('devices.locate_you_are', { room: r.room, conf: confText(r.confidence) }) + (others ? ` (${others})` : ''));
  if (r.tags.length) locLoad();
}

// A tag: held against the phone, it is the loudest thing the phone hears.
async function addTag() {
  if (!confirm(t('devices.locate_tag_hold'))) return;
  say(t('devices.locate_listening'));
  const scan = await nearbyScan(4000);
  const near = (scan.ble || []).filter(b => b.rssi >= -70).sort((a, b) => b.rssi - a.rssi).slice(0, 6);
  if (!near.length) { say(t('devices.locate_tag_none')); return; }
  const lines = near.map((b, i) => `${i + 1}. ${b.name || (b.ibeacon ? 'iBeacon' : t('devices.locate_unnamed'))} · ${b.addr} · ${b.rssi} dBm`);
  const pick = prompt(t('devices.locate_tag_pick') + '\n\n' + lines.join('\n'), '1');
  const b = near[(parseInt(pick, 10) || 0) - 1];
  if (!b) { say(''); return; }
  const name = prompt(t('devices.locate_tag_name'), b.name || '');
  if (!name || !name.trim()) { say(''); return; }
  const ib = b.ibeacon;
  const key = ib && ib.uuid ? `ibeacon:${ib.uuid.toLowerCase()}:${ib.major}:${ib.minor}` : `ble:${b.addr.toLowerCase()}`;
  await api('api/locate/tags', { method: 'POST', body: JSON.stringify({ name: name.trim(), key, kind: 'pet' }) });
  say(t('devices.locate_tag_added', { name: name.trim() }));
  locLoad();
}

window.locateStart = async () => {
  const sec = document.getElementById('locate-section');
  const app = !!nearbyBridge();
  document.getElementById('loc-app-only').hidden = app;
  document.getElementById('loc-controls').hidden = !app;
  document.getElementById('loc-here').addEventListener('click', () => guarded(learnHere));
  document.getElementById('loc-where').addEventListener('click', () => guarded(whereAmI));
  document.getElementById('loc-stop').addEventListener('click', () => { loc.stop = true; });
  document.getElementById('loc-tag-add').addEventListener('click', () => guarded(addTag));
  sec.hidden = false;
  await locLoad();
};
