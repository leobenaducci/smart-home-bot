'use strict';
// Looking for a phone in the house (home_devices/finder.py). Alfred's answer
// links here with ?find=<search>: the lost phone listens and broadcasts a
// beacon for five minutes. This page shows where it is on the plan and, in the
// Alfred app, listens too: the beacon's strength is the meter, and each listen
// taken while walking is a point the server triangulates the phone from.
// Outside the app it only shows the pins.

const find = { tok: null, view: null, smooth: null, missed: 0, stopped: false };
const FIND_EVERY_MS = 3000;

function findEl(id) { return document.getElementById(id); }

function beaconRssi(scan, b) {
  let best = null;
  for (const e of (scan && scan.ble) || []) {
    const ib = e.ibeacon;
    if (ib && ib.uuid === b.uuid && ib.major === b.major && ib.minor === b.minor)
      best = best === null ? e.rssi : Math.max(best, e.rssi);
  }
  return best;
}

function findMeter(view) {
  const bar = findEl('find-meter'), label = findEl('find-meter-label');
  if (find.smooth === null) {
    bar.value = 0;
    label.textContent = window.AndroidNearby ? t('devices.find_meter_none') : t('devices.find_no_app');
    return;
  }
  const s = find.smooth, tx = (view && view.beacon && view.beacon.tx_1m) || -59;
  bar.value = Math.max(0, Math.min(100, Math.round((s + 95) * 2)));
  const word = s > -60 ? 'find_very_close' : s > -72 ? 'find_close' : s > -85 ? 'find_far' : 'find_very_far';
  const metres = Math.pow(10, (tx - s) / 23);
  label.textContent = `${t('devices.' + word)} · ${t('devices.find_about', { m: metres < 10 ? metres.toFixed(1) : Math.round(metres) })}`;
}

function findRender(view) {
  find.view = view;
  const tg = view.target || {};
  findEl('find-title').textContent = tg.me ? t('devices.find_mine') : t('devices.find_title', { name: tg.name });
  findEl('find-where').textContent = tg.room
    ? t('devices.find_where', { room: tg.room, ago: ago(tg.age_s || 0) }) +
      (view.estimate ? ' · ' + t('devices.find_estimate', { n: view.estimate.samples }) : ' · ' + t('devices.find_walk'))
    : tg.last_seen
      ? t('devices.find_last_seen', { room: tg.last_seen.room, ago: ago(tg.last_seen.age_s) })
      : t('devices.find_phone_waiting');
  findEl('find-left').textContent = view.left_s > 0
    ? t('devices.find_left', { n: Math.max(1, Math.round(view.left_s / 60)) }) : t('devices.find_over');
  findMeter(view);
  // The lost phone's plan, if it is not the one on screen.
  if (tg.plan && plan.id !== tg.plan && typeof choose === 'function') choose(tg.plan);
  else placeMarkers();
}

function findMarkers() {
  const v = find.view;
  if (!v || !plan.doc) return [];
  const out = [];
  const pin = (p, cls, text, label) => {
    if (!p || p.plan !== plan.id || p.x === undefined) return;
    const s = toScreen(p.x, p.y);
    if (!s) return;
    const m = document.createElement('div');
    m.className = 'marker ' + cls;
    m.textContent = text;
    const l = document.createElement('span');
    l.className = 'label'; l.textContent = label;
    m.append(l);
    m.style.left = `${s.left}px`; m.style.top = `${s.top}px`;
    out.push(m);
  };
  const tg = v.target || {};
  pin(v.estimate || (tg.x !== undefined ? tg : null), 'lost' + (v.estimate ? '' : ' rough'), '📱',
      tg.me ? t('devices.find_your_phone') : tg.name);
  if (v.finder) pin(v.finder, 'you medium', '📍', t('devices.here_you'));
  return out;
}

async function findTick() {
  if (find.stopped) return;
  try {
    let view;
    if (window.AndroidNearby && !document.hidden && find.view) {
      const scan = await nearbyScan(1500);
      const r = beaconRssi(scan, find.view.beacon);
      if (r === null) { if (++find.missed >= 3) find.smooth = null; }
      else { find.missed = 0; find.smooth = find.smooth === null ? r : 0.6 * find.smooth + 0.4 * r; }
      view = await api(`api/find/${encodeURIComponent(find.tok)}/finder`,
        { method: 'POST', body: JSON.stringify({ scan, beacon_rssi: r }) });
    } else {
      view = await api(`api/find/${encodeURIComponent(find.tok)}`);
    }
    findRender(view);
    if (view.left_s <= 0) { find.stopped = true; return; }
  } catch (e) {
    if (String(e.message).includes('over') || String(e.message) === '410') {
      find.stopped = true; findEl('find-left').textContent = t('devices.find_over'); return;
    }
  }
  setTimeout(findTick, FIND_EVERY_MS);
}

window.findStart = () => {
  find.tok = new URLSearchParams(location.search).get('find');
  if (!find.tok) return;
  findEl('find-panel').hidden = false;
  findEl('find-ring').addEventListener('click', async () => {
    try { await api(`api/find/${encodeURIComponent(find.tok)}/ring`, { method: 'POST', body: '{}' }); }
    catch (e) { alert(e.message); }
  });
  findEl('find-stop').addEventListener('click', async () => {
    find.stopped = true;
    try { await api(`api/find/${encodeURIComponent(find.tok)}/stop`, { method: 'POST', body: '{}' }); } catch (e) { /* it ends anyway */ }
    findEl('find-left').textContent = t('devices.find_over');
  });
  findTick();
};
