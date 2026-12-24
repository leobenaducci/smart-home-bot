/* What a person typed or tapped is delivered once, or waits where it can be
 * seen (templates/_outbox.html).
 *
 *   node services/home-core/local/test_outbox.js
 *
 * The page's own script, run against a pretend house that can be out of reach,
 * answer late, or do the thing and lose the answer. The house here does each id
 * once, as the real one does (test_outbox.py proves that half).
 */
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.join(__dirname, 'templates', '_outbox.html'), 'utf8');
const ES = JSON.parse(fs.readFileSync(path.join(__dirname, '../../../i18n/es.json'), 'utf8'));
const TOMI = '999000111', MORA = '999000222', HOUR = 3600 * 1000;
const SOURCE = HTML.match(/<script>([\s\S]*)<\/script>/)[1];

let failures = 0;
function check(label, cond, detail) {
  console.log(`  ${cond ? 'PASS' : 'FAIL'}  ${label}` + (cond ? '' : `  <- ${JSON.stringify(detail)}`));
  if (!cond) failures++;
}
const tick = (ms = 5) => new Promise(r => setTimeout(r, ms));

/* The device: what survives the page. IndexedDB, reduced to the calls made. */
function device() {
  const rows = new Map(), store = {};
  const later = fn => setTimeout(fn, 0);
  const objectStore = {
    put(row) { rows.set(row.id, structuredClone(row)); return { result: row.id }; },
    delete(id) { rows.delete(id); return { result: undefined }; },
    getAll() { return { result: [...rows.values()].map(r => structuredClone(r)) }; },
  };
  return { rows, store,
    indexedDB: { open() {
      const q = { result: { transaction() { const tx = { objectStore: () => objectStore }; later(() => tx.oncomplete()); return tx; } } };
      later(() => q.onsuccess()); return q;
    } },
    localStorage: { getItem: k => (k in store ? store[k] : null), setItem(k, v) { store[k] = String(v); }, removeItem(k) { delete store[k]; } } };
}

/* The house. `mode`: ok, down (no network), 503 (the proxy's), lost (done, and
   the answer never arrives). */
function house() {
  const h = { mode: 'ok', did: [], done: {}, refuse: null, asked: [] };
  h.fetch = async (url, o = {}) => {
    if (h.mode === 'down') throw new TypeError('Failed to fetch');
    const reply = (status, data, own = true) => ({ ok: status < 400, status, redirected: false,
      headers: { get: k => (own && k === 'X-House' ? '1' : null) }, json: async () => data });
    if (h.mode === '503') return reply(503, { error: 'No puedo hablar con la casa' }, false);
    if (url.startsWith('/sent?')) return reply(200, { ids: url.split('=')[1].split(',').filter(i => h.done[i]) });
    if (url === '/chat/transcribe') return reply(200, { text: 'compra pan' }, false);
    const id = o.headers['X-Client-Id'], body = JSON.parse(o.body);
    h.asked.push(o.headers['X-Client-User']);
    if (!h.done[id]) {
      if (h.refuse) return reply(409, { error: h.refuse });
      h.done[id] = true; h.did.push({ url, body });
    }
    if (h.mode === 'lost') throw new TypeError('Failed to fetch');
    return reply(200, { ok: true });
  };
  return h;
}

/* One load of a page, signed in as *who*. */
function page(dev, h, who) {
  let src = SOURCE
    .replace(/\{\{ \(session\.get\('user'\) or ''\) \| tojson \}\}/, JSON.stringify(who))
    .replace(/\{\{ \(csrf_token or ''\) \| tojson \}\}/, '"tok"')
    .replace(/\{\{ ask_after_ms \}\}/, String(HOUR))
    .replace(/\{\{ (\{[\s\S]*?\}) \| tojson \}\}/, (_, dict) =>
      dict.replace(/t\('([^']+)'[^)]*\)/g, (__, key) => {
        if (!ES[key]) throw new Error('no es.json text for ' + key);
        return JSON.stringify(ES[key]);
      }));
  if (/\{\{/.test(src)) throw new Error('a Jinja expression this test does not know');
  const el = () => ({ className: '', textContent: '', children: [], classList: { add() {} }, setAttribute() {},
                      appendChild(c) { this.children.push(c); }, addEventListener(_, fn) { this.click = fn; } });
  const win = { addEventListener() {}, confirm: () => true };
  const doc = { addEventListener() {}, createElement: el, hidden: false, querySelector: () => null };
  const loc = { reloaded: 0, reload() { this.reloaded++; } };
  new Function('window', 'document', 'location', 'indexedDB', 'localStorage', 'navigator', 'fetch', 'httpError', 'sayError', 'setTimeout', src)(
    win, doc, loc, dev.indexedDB, dev.localStorage, {}, h.fetch,
    (r, d) => new Error((d && d.error) || 'HTTP ' + r.status), e => e.message,
    (fn, ms) => { const t = setTimeout(fn, ms); t.unref(); return t; });
  const O = win.Outbox;
  O.loc = loc;
  O.say = (text, more) => O.send(O.make(Object.assign({ kind: 'chat', path: '/chat/queue', space: '', conv: 1, said: text,
    body: { content: text, images: [], documents: [] } }, more)));
  O.texts = () => O.list().map(i => i.said || i.label);
  O.mark = i => { const r = O.row(O.list()[i || 0]); return { text: r.children[0].textContent, buttons: r.children.slice(1) }; };
  return O;
}
const said = h => h.did.map(d => d.body.content || d.url);

(async () => {
  console.log('\nsent once, whatever happens to the answer');
  let dev = device(), h = house(), O = page(dev, h, TOMI);
  await O.say('uno');
  check('with a connection it goes out and nothing is left', said(h).join() === 'uno' && !O.list().length && !dev.rows.size, [said(h), O.texts()]);
  h.mode = 'lost';
  await O.say('dos');
  check('the answer was lost: it waits', O.texts().join() === 'dos' && O.mark().text === ES['outbox.waiting'], O.texts());
  await O.flush(); await O.flush();
  h.mode = 'ok'; await O.flush();
  check('sent four times, done once', said(h).join() === 'uno,dos', said(h));
  check('and crossed out', !O.list().length && !dev.rows.size, O.texts());

  console.log('\nwritten down before it is sent');
  let release; const real = h.fetch;
  h.fetch = () => new Promise(() => {});                  // the page is closed before any answer
  O = page(dev, h, TOMI); O.say('tres'); await tick(20);
  check('it is on the device while it is on its way', [...dev.rows.values()].map(r => r.said).join() === 'tres', [...dev.rows.values()]);
  h.fetch = real; O = page(dev, h, TOMI); await O.flush();
  check('the next page sends it', said(h).join() === 'uno,dos,tres', said(h));

  console.log('\nin the order it was said');
  dev = device(); h = house(); O = page(dev, h, TOMI);
  h.mode = 'down'; await O.say('a'); await tick(2); await O.say('b'); await tick(2);
  h.mode = 'ok'; const c = O.say('c');                    // the signal is back before anything was retried
  await c; await O.flush(); await O.flush();
  check('one said later does not overtake them', said(h).join() === 'a,b,c', said(h));
  h.mode = '503'; await O.say('d');
  check('the proxy saying the house is away means wait', O.mark().text === ES['outbox.waiting'], O.mark().text);
  h.mode = 'ok'; await O.flush();
  check('and it goes', said(h).join() === 'a,b,c,d', said(h));

  console.log('\nlate: asks first');
  h.mode = 'down'; await O.say('prende la luz');
  O.list()[0].at -= 2 * HOUR;
  h.mode = 'ok'; await O.flush(); await O.flush();
  check('not sent by itself', !said(h).includes('prende la luz'), said(h));
  check('it asks, saying how old it is', O.mark().text === ES['outbox.late'].replace('{ago}', 'hace 2 horas'), O.mark().text);
  await O.say('hola');
  check('and what is said now does not wait for the answer', said(h).includes('hola'), said(h));
  O.mark().buttons[0].click({ stopPropagation() {} }); await tick(40);
  check('sent when told to', said(h).filter(x => x === 'prende la luz').length === 1, said(h));
  h.mode = 'lost'; await O.say('apaga la luz');
  O.list()[0].at -= 2 * HOUR; h.mode = 'ok'; await O.flush();
  check('late, but the house already had it: nobody is asked', !O.list().length && said(h).filter(x => x === 'apaga la luz').length === 1, O.texts());
  h.mode = 'down'; await O.act({ kind: 'grocery', path: '/grocery/api/toggle', body: { id: 7, bought: true }, label: 'Leche', about: 7 });
  O.list()[0].at -= 5 * HOUR; h.mode = 'ok'; await O.flush();
  check('a tick on a list stays true, and goes by itself', h.did.at(-1).body.id === 7, h.did.at(-1));
  h.mode = 'down'; await O.act({ kind: 'task', path: '/tasks/api/postpone', body: { task_id: 3, minutes: 60 }, label: 'Después' });
  O.list()[0].at -= 0.5 * HOUR; h.mode = 'ok'; await O.flush();
  check('"later" counts from when it was tapped', h.did.at(-1).body.minutes === 30 || h.did.at(-1).body.minutes === 29, h.did.at(-1));
  h.mode = 'down'; await O.act({ kind: 'task', path: '/tasks/api/postpone', body: { task_id: 3, minutes: 60 }, label: 'Después' });
  const before = h.did.length; O.list()[0].at -= 2 * HOUR; h.mode = 'ok'; await O.flush();
  check('and over by now, it is dropped', h.did.length === before && !O.list().length, h.did.at(-1));

  console.log('\na refusal is told');
  h.mode = 'down';
  const w = await O.act({ kind: 'task', path: '/tasks/api/complete', body: { task_id: 9 }, label: 'Hecha', about: 9 });
  check('a chore tapped with no signal says it waits', w.waiting === true && !!O.about('task', 9), w);
  h.mode = 'ok'; h.refuse = 'Esa tarea ya está hecha o justificada.'; await O.flush();
  check('the reason is on it, with a way to try again',
        O.mark().text.includes(h.refuse) && O.mark().buttons[0].textContent === ES['outbox.retry'], O.mark().text);
  check('it is not shown as pending any more', !O.about('task', 9));
  let told = ''; await O.act({ kind: 'task', path: '/tasks/api/complete', body: { task_id: 8 }, label: 'Hecha' }).catch(e => { told = e.message; });
  check('refused while looking: said at once, nothing kept', told === h.refuse && O.list().length === 1, told);
  h.refuse = null; O.mark().buttons[0].click({ stopPropagation() {} }); await tick(40);
  check('trying again works', h.did.at(-1).body.task_id === 9 && !O.list().length, h.did.at(-1));

  console.log('\na voice note is text by the time it is sent, and once');
  h.mode = 'down'; await O.say(null, { said: '', audio: new Blob(['xxxx']), audio_name: 'a.m4a', body: { content: '', images: [], documents: [] } });
  check('it waits with its sound', O.list()[0].audio instanceof Blob && O.label(O.list()[0]).includes(ES['outbox.voice']));
  h.mode = 'lost'; await O.flush(); h.mode = 'ok'; await O.flush();
  check('what was said, once', said(h).filter(x => x === 'compra pan').length === 1 && !O.list().length, said(h));

  console.log('\none person\'s things are not another\'s');
  h.mode = 'down'; await O.say('solo mío'); O.draft('chat|new', 'a medias'); h.mode = 'ok';
  const asked = h.asked.length;
  let M = page(dev, h, MORA); await M.flush();
  check('the next person sees nothing and sends nothing', !M.list().length && !M.draft('chat|new') && h.asked.length === asked, M.texts());
  O = page(dev, h, TOMI); h.mode = 'down'; await O.flush();
  check('and it is there when the first comes back', O.texts().join() === 'solo mío' && O.draft('chat|new').t === 'a medias', O.texts());
  dev.store['alfred.last'] = '{}'; dev.store['alfred.offline'] = '<html>';
  h.mode = 'down'; M = page(dev, h, MORA); await M.say('de Mora');
  await O.clear();
  check('signing out takes it all, and only theirs', [...dev.rows.values()].map(r => r.said).join() === 'de Mora' && !Object.keys(dev.store).length,
        [[...dev.rows.values()].map(r => r.said), dev.store]);

  console.log('\nthe private space keeps its promise');
  dev = device(); h = house(); O = page(dev, h, TOMI); h.mode = 'down';
  await O.say('algo privado', { space: 'private' });
  check('nothing of it is on the device', !dev.rows.size && !JSON.stringify(dev.store).includes('privado'), [...dev.rows.values()]);
  check('and it says so', O.mark().text.includes(ES['outbox.private_lost']), O.mark().text);
  h.mode = 'ok'; await O.flush();
  check('while the page is open it still goes out, once', said(h).join() === 'algo privado' && !O.list().length, said(h));
  const chat = fs.readFileSync(path.join(__dirname, 'templates', 'chat.html'), 'utf8');
  for (const fn of ['draftSave', 'draftArrive', 'draftReturn', 'lastSave']) {
    const body = chat.split(`function ${fn}() {`)[1].split('\n  }\n')[0];
    check(`${fn}() stops at PRIVATE`, /if \([^)]*PRIVATE/.test(body), body);
  }

  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();
