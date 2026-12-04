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

const loc = { rooms: [], calibrated: {}, tags: [], busy: false };

function confText(c) { return t('devices.locate_conf_' + (c || 'none')); }

async function locLoad() {
  const r = await api('api/locate');
  Object.assign(loc, r);
  locRender();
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
    label.textContent = t('devices.locate_room_samples', { room, n });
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
  document.querySelectorAll('#locate-section button').forEach(b => { b.disabled = true; });
  try { await fn(); } catch (e) { say(e.message); }
  loc.busy = false;
  document.querySelectorAll('#locate-section button').forEach(b => { b.disabled = false; });
}

async function learnHere() {
  const room = document.getElementById('loc-room').value;
  if (!room) return;
  say(t('devices.locate_listening'));
  const scan = await nearbyScan(3500);
  if (scan.bt === 'off') { say(t('devices.locate_bt_off')); return; }
  const r = await api('api/locate/fingerprints', { method: 'POST', body: JSON.stringify({ room, scan }) });
  const now = r.now && r.now.room ? `${r.now.room}, ${confText(r.now.confidence)}` : t('devices.locate_unknown_room');
  say(t('devices.locate_learned', { room, heard: r.heard, n: r.samples, now }));
  locLoad();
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
  document.getElementById('loc-tag-add').addEventListener('click', () => guarded(addTag));
  sec.hidden = false;
  await locLoad();
};
