/* The canvas: what was made in this conversation, beside the conversation.
 *
 * It reads the conversation rather than being told: every page, drawing,
 * document, 3D part or picture an answer links to is a piece, the last one is on
 * the stage, and the arrows walk back through the earlier versions. Touching a
 * file's button in an answer opens it here; Save is a button of the canvas. In
 * the Designer's and the Architect's chats a new piece opens by itself. Nothing here talks to the
 * server but the download links the answers already carry, and the project's.
 *
 * A page is shown in a frame that may not run scripts (`sandbox` without
 * allow-scripts) and may not fetch anything (its own CSP): it was written by a
 * model, on this origin. `allow-same-origin` only lets *this* script measure it
 * and read what is under a mark; with scripts off, the page itself gains nothing.
 *
 * With the Architect and the Designer the conversation is a project: a second
 * bar lists its files and, for the one on the stage, the versions the house kept
 * of it. An older one is looked at in the same place, and put back with a button.
 *
 * "Mark" puts a numbered pin where you click and names the spot in the message
 * box, so "make this wider" says what "this" is. */
(function () {
  'use strict';
  var T = window.CANVAS_T, pane = document.getElementById('canvas-pane'), btn = document.getElementById('canvas-btn');
  var messages = document.getElementById('messages'), input = document.getElementById('msg-input');
  if (!T || !pane || !btn || !messages) return;
  var stage = pane.querySelector('.cv-stage'), nameEl = pane.querySelector('.cv-name'), countEl = pane.querySelector('.cv-count');
  function b(id) { return pane.querySelector('[data-cv="' + id + '"]'); }
  var wide = window.matchMedia('(min-width: 1100px)');
  var pieces = [], at = -1, zoom = 1, pins = 0, seq = 0, sheet = null, page = null;
  var CSP = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data: blob:; font-src data:">';
  var KINDS = { html: 'page', htm: 'page', svg: 'image', png: 'image', jpg: 'image', jpeg: 'image', webp: 'image', gif: 'image', avif: 'image', bmp: 'image',
    pdf: 'pdf', obj: 'model', '3mf': 'model', stl: 'model', step: 'cad', stp: 'cad', md: 'text', txt: 'text', csv: 'text', json: 'text' };
  var PAGES = 30;

  function pieceOf(raw) {
    var u;
    try { u = new URL(raw, location.href); } catch (e) { return null; }
    if (u.origin !== location.origin || !/^\/chat\/(download|project\/file)\//.test(u.pathname)) return null;
    var file = decodeURIComponent(u.pathname.split('/').pop()), m = /^(.*)\.([a-z0-9]+)$/i.exec(file);
    var kind = m && KINDS[m[2].toLowerCase()];
    return kind ? { url: u.pathname, stem: u.pathname.replace(/\.[^.]+$/, ''), name: file, ext: m[2].toLowerCase(), kind: kind } : null;
  }

  function collect() {
    var found = [];
    messages.querySelectorAll('.msg.bot:not(.streaming)').forEach(function (msg) {
      var here = [];
      msg.querySelectorAll('.msg-text a[href], .msg-text img[src]').forEach(function (el) {
        var p = pieceOf(el.getAttribute('href') || el.getAttribute('src'));
        if (!p) return;
        if (el.tagName === 'A' && !el.dataset.cv) {
          el.dataset.cv = '1'; el.title = T.open;
          el.textContent = el.textContent.replace(/^\u{1F4E5}\s*/u, '\u{1F441}\uFE0F ');
        }
        if (p.kind === 'text') return;          // opened when touched, never put on the stage
        // Elsewhere than a drawing chat a photo is already on the page.
        if (T.auto || p.kind !== 'image' || p.ext === 'svg') here.push(p);
      });
      // One thing saved in several formats is one piece: the page rather than
      // its PDF, the part that can be turned rather than its STEP.
      here.forEach(function (p) {
        p.step = p.kind === 'cad' ? p.url : (here.filter(function (o) { return o.kind === 'cad' && o.stem === p.stem; })[0] || {}).url
          || (p.ext === 'obj' ? p.stem + '.step' : null);
      });
      here = here.filter(function (p, i) {
        return !here.some(function (o, j) {
          return o !== p && o.stem === p.stem && (p.kind === 'pdf' && o.kind === 'page' || p.kind === 'cad' && (o.kind === 'model' || j < i && o.kind === 'cad')
            || p.kind === 'model' && o.kind === 'model' && j < i && o.url !== p.url);
        });
      });
      here.forEach(function (p) {
        // The same file again is the file as it is now: a new look at it.
        var was = found.filter(function (o) { return o.url === p.url; })[0];
        p.times = was ? was.times + 1 : 1;
        found = found.filter(function (o) { return o !== was; });
        found.push(p);
      });
    });
    return found;
  }

  function closedByHand() { try { return localStorage.getItem('alfred_canvas') === 'closed'; } catch (e) { return false; } }
  function setOpen(open, byHand) {
    pane.classList.toggle('open', open);
    if (byHand && wide.matches) { try { localStorage.setItem('alfred_canvas', open ? 'open' : 'closed'); } catch (e) {} }
    if (open) { btn.classList.remove('fresh'); show(at); }
  }
  // The phone's back button closes it by taking `.open` off, so the button follows the class.
  new MutationObserver(function () {
    var open = pane.classList.contains('open');
    document.body.classList.toggle('canvas-open', open);
    btn.setAttribute('aria-expanded', String(open));
  }).observe(pane, { attributes: true, attributeFilter: ['class'] });

  var first = true, seen = [];
  function refresh() {
    var now = collect(), last = now[now.length - 1], had = seen[seen.length - 1], shown = pieces[at];
    var same = now.length === seen.length && now.every(function (p, i) { return p.url === seen[i].url && p.times === seen[i].times; });
    var moved = T.space && window.chatConversation() !== project.conv;
    if (moved) { project = { conv: window.chatConversation(), files: [] }; listing = false; kept(null); }
    if (T.space && (moved || !same)) lookAtProject();
    if (same) return;
    seen = now; pieces = now.slice();
    btn.hidden = !pieces.length && !project.files.length;
    btn.querySelector('span').textContent = pieces.length || '';
    if (!pieces.length) { at = -1; pane.classList.remove('open'); return; }
    if (!had || last.url !== had.url || last.times !== had.times) {
      at = pieces.length - 1;
      if (pane.classList.contains('open')) show(at);
      else if (T.auto && wide.matches && !closedByHand()) setOpen(true);
      else if (!first) btn.classList.add('fresh');
    } else {
      // What is on the stage stays there, a file opened from the list too.
      at = pieces.findIndex(function (p) { return shown && p.url === shown.url; });
      if (at < 0 && shown) at = pieces.push(shown) - 1;
      bar();
    }
    first = false;
  }

  // --- the project ---
  var project = { conv: null, files: [] }, listing = false, old = null, looking = 0;
  var second = pane.querySelector('.cv-project'), said = pane.querySelector('.cv-said');
  function q(more) { return '?space=' + encodeURIComponent(T.space) + '&conv=' + (project.conv || 0) + (more || ''); }
  function day(ms) {
    return new Date(ms).toLocaleString(T.lang, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false });
  }

  /* Asking for the project also saves what changed in its folder, so what the
     list says is what there is. */
  async function lookAtProject() {
    var mine = ++looking, conv = project.conv;
    if (!conv) { second.hidden = true; return; }
    try {
      var r = await get('/chat/project' + q());
      if (!r.ok || mine !== looking || conv !== project.conv) return;
      var d = await r.json();
      if (mine !== looking || conv !== project.conv) return;
      project = { conv: conv, files: d.files || [], about: d.project };
    } catch (e) { return; }
    second.hidden = !project.about;
    second.querySelector('.cv-count').textContent = project.files.length || '';
    if (project.files.length) btn.hidden = false;
    if (listing) files();
    else if (pane.classList.contains('open') && !old) versions();
  }

  function files() {
    listing = true; old = null; seq++; kept(null);
    if (page && page.view) page.view.free();
    page = sheet = null; bar();
    b('files').setAttribute('aria-pressed', 'true');
    if (!project.files.length) { note(T.empty); return; }
    var box = document.createElement('div'); box.className = 'cv-files';
    project.files.forEach(function (f) {
      var p = pieceOf(f.url), row = document.createElement(p ? 'button' : 'a');
      var name = document.createElement('b'), when = document.createElement('small');
      name.textContent = f.path; when.textContent = day(f.when);
      if (p) { row.type = 'button'; row.addEventListener('click', function () { open(p); }); }
      else { row.href = f.url + '?dl=1'; row.setAttribute('download', ''); }
      row.appendChild(name); row.appendChild(when); box.appendChild(row);
    });
    var where = document.createElement('p'); where.textContent = T.folder.replace('{folder}', project.about.folder);
    box.appendChild(where);
    stage.replaceChildren(box);
  }

  function kept(list) {
    if (!second) return;
    var s = b('versions');
    s.replaceChildren(); s.hidden = !list || list.length < 2;
    b('back').hidden = true; said.textContent = '';
    (list || []).forEach(function (v, i) {
      var o = document.createElement('option');
      o.value = i; o.textContent = (i ? day(v.when) : T.now) + ': ' + v.what;
      s.appendChild(o);
    });
    s.list = list;
  }
  async function versions(say) {
    var p = pieces[at], mine = seq;
    if (!T.space || !p || !project.about || !project.about.kept) { if (T.space) kept(null); return; }
    try {
      var r = await get('/chat/project/versions' + q('&file=' + encodeURIComponent(p.url)));
      var d = await r.json();
      if (mine !== seq || listing) return;
      kept(r.ok ? d.versions : null);
      said.textContent = r.ok ? say || '' : T.down;
    } catch (e) { if (mine === seq) { kept(null); said.textContent = T.down; } }
  }
  if (second) {
    b('files').addEventListener('click', function () { if (listing) { listing = false; pieces.length ? show(at) : setOpen(false); } else files(); });
    b('versions').addEventListener('change', function () {
      var v = this.list[+this.value];
      old = +this.value ? Object.assign(pieceOf(v.url), { rev: v.rev }) : null;
      b('back').hidden = !old; said.textContent = '';
      draw(old || pieces[at]);
    });
    b('back').addEventListener('click', async function () {
      var was = old, me = this;
      me.disabled = true;
      try {
        var r = await fetch('/chat/project/restore', { method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': (document.querySelector('meta[name="csrf-token"]') || {}).content || '' },
          body: JSON.stringify({ space: T.space, conv: project.conv, file: pieces[at].url, rev: was.rev }) });
        if (!r.ok) throw new Error(r.status);
        if (was !== old) return;
        old = null; draw(pieces[at]); versions(T.back);
      } catch (e) { said.textContent = T.down; } finally { me.disabled = false; }
    });
  }

  function bar() {
    var p = listing ? null : old || pieces[at];
    nameEl.textContent = p ? p.name : ''; nameEl.title = p ? p.name : '';
    countEl.textContent = pieces.length > 1 ? (at + 1) + '/' + pieces.length : '';
    b('prev').disabled = at <= 0; b('next').disabled = at >= pieces.length - 1;
    b('save').href = p ? p.url + '?dl=1' : '#';
    // A mark is about the piece as it is now, not as it was.
    ['out', 'fit', 'in', 'mark'].forEach(function (k) { b(k).disabled = !page || (k === 'mark' && (!!page.view || !!old)); });
    b('save').hidden = !p;
    b('builds').hidden = !(p && p.step);
  }
  function note(text) {
    var n = document.createElement('p'); n.className = 'cv-note'; n.textContent = text;
    stage.replaceChildren(n);
  }

  /* The page's size is its own: laid out once as wide as a desk's, read, and
     then scaled as a whole -- never laid out again, or a page in vh units would
     grow with every look. */
  function lay() {
    if (page && page.view) { page.view.draw(zoom); return; }
    if (!page || !sheet) return;
    var room = stage.clientWidth - parseFloat(getComputedStyle(stage).paddingLeft) * 2;
    var k = Math.min(room / page.w, page.max || Infinity) * zoom;
    sheet.style.width = page.w * k + 'px';
    if (page.frame) { page.frame.style.transform = 'scale(' + k + ')'; sheet.style.height = page.h * k + 'px'; }
  }

  /* How big the piece is: what it asks for, or less when everything in it keeps
     to the left of a page wider than itself (a poster of a fixed size). */
  function extent(f) {
    var d = f.contentDocument, root = d.documentElement, w = Math.max(1100, root.scrollWidth);
    f.style.width = w + 'px';
    var right = 0, left = w;
    if (d.body) d.body.querySelectorAll('*').forEach(function (el) {
      var r = el.getBoundingClientRect();
      if (r.width && r.height) { right = Math.max(right, r.right); left = Math.min(left, r.left); }
    });
    var h = root.scrollHeight > 1000 || !d.body ? root.scrollHeight : Math.ceil(d.body.getBoundingClientRect().bottom);
    return { w: left < 40 && right > 200 && right < w * .97 ? Math.ceil(right + left) : w, h: Math.min(20000, Math.max(h, 120)) };
  }

  function ready(el, size) {
    page = size; sheet = document.createElement('div'); sheet.className = 'cv-sheet';
    var hit = document.createElement('div'); hit.className = 'cv-hit';
    hit.addEventListener('click', mark);
    sheet.appendChild(el); sheet.appendChild(hit);
    stage.replaceChildren(sheet);
  }

  function show(i) {
    if (!pane.classList.contains('open')) return;
    if (i < 0 || !pieces[i]) { if (project.files.length) files(); return; }
    at = i; old = null; listing = false;
    if (second) { b('files').setAttribute('aria-pressed', 'false'); kept(null); }
    draw(pieces[i]); versions();
  }
  function open(p) {
    var i = -1;
    pieces.forEach(function (o, n) { if (o.url === p.url) i = n; });
    if (i < 0) pieces.forEach(function (o, n) { if (o.stem === p.stem) i = n; });
    if (i < 0) { pieces = pieces.concat(Object.assign(p, { times: 1 })); i = pieces.length - 1; }
    at = i;
    if (pane.classList.contains('open')) show(i); else setOpen(true);
  }

  async function draw(p) {
    var mine = ++seq;
    if (page && page.view) page.view.free();          // a browser keeps only so many of these
    page = sheet = null; zoom = 1; pins = 0; marking(false); bar(); note(T.loading);
    try {
      // A document sent as PDF was printed from a page kept beside it, and a
      // STEP usually has a mesh of the same part: those are what can be shown.
      var ext = p.ext, r = null, beside = { pdf: ['html'], cad: ['3mf', 'stl', 'obj'] }[p.kind] || [];
      for (var k = 0; k < beside.length && !(r && r.ok); k++) r = await get(p.stem + '.' + (ext = beside[k]));
      if (p.kind === 'pdf' && !r.ok) { await paper(p, mine); return; }
      if (p.kind === 'cad' && !r.ok) { if (mine === seq) note(T.cad); return; }
      if (!r) r = await get(p.url);
      if (!r.ok) throw new Error(r.status);
      if (p.kind === 'model' || p.kind === 'cad') {
        var tri = await CanvasMesh.read(ext, await r.arrayBuffer());
        if (mine !== seq) return;
        var view = model(tri, ext === 'obj' ? [] : CanvasMesh.edges(tri));
        page = { view: view };
        stage.replaceChildren(view.el);
        bar(); lay();
        return;
      }
      var isPage = p.kind !== 'image';
      var body = isPage ? await r.text() : await r.blob();
      if (mine !== seq) return;
      if (p.kind === 'text') {
        var words = document.createElement('pre'); words.className = 'cv-text';
        words.textContent = body.slice(0, 400000);
        stage.replaceChildren(words);
        return;
      }
      if (isPage) {
        var f = document.createElement('iframe');
        f.setAttribute('sandbox', 'allow-same-origin'); f.title = p.name; f.tabIndex = -1;
        f.style.width = '1100px'; f.style.height = '1000px';
        f.addEventListener('load', function () {
          if (mine !== seq || page && page.frame === f && page.h) return;
          page = Object.assign({ frame: f, max: 1.4 }, extent(f));
          f.style.width = page.w + 'px'; f.style.height = page.h + 'px';
          bar(); lay();
        });
        f.srcdoc = CSP + body;
        ready(f, { frame: f, w: 1100, h: 0 });
      } else {
        var img = new Image(), src = URL.createObjectURL(body);
        img.alt = p.name; img.src = src;
        await img.decode().catch(function () { throw new Error('image'); });
        URL.revokeObjectURL(src);
        if (mine !== seq) return;
        ready(img, { w: img.naturalWidth || 1000, h: img.naturalHeight || 1000, max: p.ext === 'svg' ? 0 : 1.5 });
        bar(); lay();
      }
    } catch (e) { if (mine === seq) { page = sheet = null; bar(); note(T.failed); } }
  }

  // The file as it is now: one that kept its name is not the one seen before.
  function get(url) { return fetch(url, { credentials: 'same-origin', cache: url.indexOf('/chat/download/') === 0 ? 'no-store' : 'default' }); }

  /* A PDF nobody kept the page of -- a schematic, a scanned plan: the portal
     draws its pages, because a phone's browser view cannot. */
  async function paper(p, mine) {
    var box = document.createElement('div'), total = 1, first = null;
    box.className = 'cv-pages';
    for (var n = 1; n <= Math.min(total, PAGES); n++) {
      var r = await get(p.url.replace('/chat/download/', '/chat/pdf-page/').replace('/chat/project/file/', '/chat/project/pdf/') + '?page=' + n);
      if (mine !== seq) return;
      if (!r.ok) { if (n === 1) { note(T.pdf); return; } break; }
      total = +r.headers.get('X-Pages') || 1;
      var img = new Image(), src = URL.createObjectURL(await r.blob());
      img.alt = p.name + ' ' + n; img.src = src;
      await img.decode();
      URL.revokeObjectURL(src);
      if (mine !== seq) return;
      box.appendChild(img);
      if (n === 1) { first = img; ready(box, { w: first.naturalWidth, h: first.naturalHeight, max: 1 }); bar(); lay(); }
    }
    if (total > PAGES) {
      var more = document.createElement('p'); more.className = 'cv-more';
      more.textContent = T.pages.replace('{n}', PAGES).replace('{total}', total); box.appendChild(more);
    }
  }

  /* A model that turns: triangles with a colour on each corner, Z up
     (canvas-mesh.js), and the part's own edges drawn over them. */
  function model(tri, lines) {
    var lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9], data = new Float32Array(tri.length * 27 + lines.length * 18), n = 0;
    tri.forEach(function (t) {
      var u = [0, 1, 2].map(function (i) { return t[1][i] - t[0][i]; }), v = [0, 1, 2].map(function (i) { return t[2][i] - t[0][i]; });
      var q = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]], d = Math.hypot(q[0], q[1], q[2]) || 1;
      t.forEach(function (p) {
        for (var i = 0; i < 3; i++) { lo[i] = Math.min(lo[i], p[i]); hi[i] = Math.max(hi[i], p[i]); }
        data.set([p[0], p[1], p[2], q[0] / d, q[1] / d, q[2] / d, p[3], p[4], p[5]], n); n += 9;
      });
    });
    lines.forEach(function (l) { l.forEach(function (p) { data.set([p[0], p[1], p[2], 0, 0, 0, .2, .22, .26], n); n += 9; }); });
    var c = document.createElement('canvas'); c.className = 'cv-model'; c.tabIndex = 0;
    c.setAttribute('role', 'img'); c.setAttribute('aria-label', T.turn); c.title = T.turn;
    var gl = c.getContext('webgl', { antialias: true, alpha: true });
    if (!gl) throw new Error('webgl');
    var prog = gl.createProgram();
    [[gl.VERTEX_SHADER, 'attribute vec3 p,n,c;uniform mat4 m;varying vec3 k;void main(){gl_Position=m*vec4(p,1.);' +
      'k=c*(.62+.26*max(0.,dot(n,normalize(vec3(-.35,-.55,.76))))+.16*max(0.,dot(n,normalize(vec3(.7,.3,.5)))));}'],
     [gl.FRAGMENT_SHADER, 'precision mediump float;varying vec3 k;void main(){gl_FragColor=vec4(k,1.);}']].forEach(function (x) {
      var s = gl.createShader(x[0]); gl.shaderSource(s, x[1]); gl.compileShader(s); gl.attachShader(prog, s);
    });
    gl.linkProgram(prog); gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    ['p', 'n', 'c'].forEach(function (name, i) {
      var l = gl.getAttribLocation(prog, name); gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, 3, gl.FLOAT, false, 36, i * 12);
    });
    gl.enable(gl.DEPTH_TEST); gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1, 1);
    var mid = [0, 1, 2].map(function (i) { return (lo[i] + hi[i]) / 2; }), size = Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2;
    var yaw = -.5, tilt = .85, move = [0, 0], near = 1, fingers = {}, gap = 0;
    function draw(z) {
      near = z || near;
      var w = c.clientWidth, h = c.clientHeight, dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (!w || !h) return;
      if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
      gl.viewport(0, 0, c.width, c.height); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      // An axonometric view, as a drawing has: parallel walls stay parallel.
      var cy = Math.cos(yaw), sy = Math.sin(yaw), ct = Math.cos(tilt), st = Math.sin(tilt);
      var X = [cy, sy, 0], Y = [-sy * st, cy * st, ct], Z = [sy * ct, -cy * ct, st];
      var wide = 0, tall = 0;
      for (var i = 0; i < 8; i++) {
        var p = [0, 1, 2].map(function (a) { return ((i >> a) & 1 ? hi[a] : lo[a]) - mid[a]; });
        wide = Math.max(wide, Math.abs(X[0] * p[0] + X[1] * p[1])); tall = Math.max(tall, Math.abs(Y[0] * p[0] + Y[1] * p[1] + Y[2] * p[2]));
      }
      var k = .94 * near * Math.min(w / wide, h / tall) / 2, kx = 2 * k / w, ky = 2 * k / h, kz = -1 / (size * 1.05);
      function dot(a) { return a[0] * mid[0] + a[1] * mid[1] + a[2] * mid[2]; }
      gl.uniformMatrix4fv(gl.getUniformLocation(prog, 'm'), false, [X[0] * kx, Y[0] * ky, Z[0] * kz, 0, X[1] * kx, Y[1] * ky, Z[1] * kz, 0,
        X[2] * kx, Y[2] * ky, Z[2] * kz, 0, -dot(X) * kx + move[0] / w * 2, -dot(Y) * ky - move[1] / h * 2, -dot(Z) * kz, 1]);
      gl.drawArrays(gl.TRIANGLES, 0, tri.length * 3);
      if (lines.length) gl.drawArrays(gl.LINES, tri.length * 3, lines.length * 2);
    }
    function closer(f) { zoom = Math.min(8, Math.max(.25, near * f)); draw(zoom); }
    c.addEventListener('pointerdown', function (e) { fingers[e.pointerId] = [e.clientX, e.clientY]; gap = 0; c.setPointerCapture(e.pointerId); });
    ['pointerup', 'pointercancel'].forEach(function (n) { c.addEventListener(n, function (e) { delete fingers[e.pointerId]; gap = 0; }); });
    c.addEventListener('pointermove', function (e) {
      var was = fingers[e.pointerId]; if (!was) return;
      var dx = e.clientX - was[0], dy = e.clientY - was[1], ids = Object.keys(fingers);
      fingers[e.pointerId] = [e.clientX, e.clientY];
      if (ids.length > 1) {
        var a = fingers[ids[0]], o = fingers[ids[1]], g = Math.hypot(a[0] - o[0], a[1] - o[1]);
        if (gap) closer(g / gap);
        gap = g; move[0] += dx / 2; move[1] += dy / 2;
      } else if (e.shiftKey || e.buttons === 2) { move[0] += dx; move[1] += dy; }
      else { yaw -= dx * .008; tilt = Math.min(1.57, Math.max(.05, tilt + dy * .008)); }
      draw();
    });
    c.addEventListener('contextmenu', function (e) { e.preventDefault(); });
    c.addEventListener('wheel', function (e) { e.preventDefault(); closer(Math.exp(-e.deltaY * .0012)); }, { passive: false });
    c.addEventListener('keydown', function (e) {
      var k = { ArrowLeft: [-.15, 0], ArrowRight: [.15, 0], ArrowUp: [0, .1], ArrowDown: [0, -.1] }[e.key];
      if (!k) return;
      e.preventDefault(); yaw += k[0]; tilt = Math.min(1.57, Math.max(.05, tilt + k[1])); draw();
    });
    return { el: c, draw: function (z) { if (z === 1) move = [0, 0]; draw(z); }, free: function () { var x = gl.getExtension('WEBGL_lose_context'); if (x) x.loseContext(); } };
  }

  // --- marks ---
  function marking(on) {
    pane.classList.toggle('cv-marking', on);
    b('mark').setAttribute('aria-pressed', String(on));
  }
  /* The words nearest the spot: a drawing's labels are what a person and the
     model both call it by. */
  function nearest(x, y) {
    if (!page.frame) return '';
    var best = '', far = 260;
    page.frame.contentDocument.querySelectorAll('text, h1, h2, h3, h4, p, li, td, th, a, button, figcaption, span').forEach(function (el) {
      var words = (el.textContent || '').replace(/\s+/g, ' ').trim();
      // A name, not a number with its unit: "Kitchen" says where, "12.4 m²" does not.
      if (!words || words.length > 80 || !/\p{L}{2}/u.test(words.replace(/[\d.,]+\s*(m²|m2|mm|cm|m|%)?/g, ''))) return;
      var r = el.getBoundingClientRect();
      if (!r.width) return;
      var d = Math.hypot(Math.max(r.left - x, 0, x - r.right), Math.max(r.top - y, 0, y - r.bottom));
      if (d < far) { far = d; best = words; }
    });
    return best;
  }
  /* On a floor plan the spot is a place in the house: the sheet says where its
     metres start and how many millimetres each one takes. */
  function metres(x, y) {
    var d = page.frame && page.frame.contentDocument.querySelector('svg[data-plan]');
    if (!d) return null;
    var r = d.getBoundingClientRect(), v = d.getAttribute('data-plan').split(' ').map(Number), mm = r.width / d.viewBox.baseVal.width;
    if (!mm || v.length !== 5 || (y - r.top) / mm > v[1] + 14) return null;      // below the drawing is the title block
    return [((x - r.left) / mm - v[0]) / v[2] + v[3], (v[1] - (y - r.top) / mm) / v[2] + v[4]].map(function (n) { return n.toFixed(2); });
  }
  function mark(ev) {
    var r = sheet.getBoundingClientRect(), fx = (ev.clientX - r.left) / r.width, fy = (ev.clientY - r.top) / r.height;
    var pin = document.createElement('div'), n = document.createElement('b');
    pin.className = 'cv-pin'; n.textContent = ++pins; pin.appendChild(n);
    pin.style.left = fx * 100 + '%'; pin.style.top = fy * 100 + '%';
    sheet.appendChild(pin);
    var near = nearest(fx * page.w, fy * page.h), at_ = metres(fx * page.w, fy * page.h);
    var line = near && at_ ? T.spot_plan.replace('{n}', pins).replace('{file}', pieces[at].name)
      .replace('{x}', at_[0]).replace('{y}', at_[1]).replace('{near}', function () { return near; }) : (near ? T.spot_near : T.spot).replace('{n}', pins).replace('{file}', pieces[at].name)
      .replace('{x}', Math.round(fx * 100)).replace('{y}', Math.round(fy * 100)).replace('{near}', function () { return near; });
    input.value = (input.value.trim() ? input.value.replace(/\s+$/, '') + '\n' : '') + line + ' ';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    marking(false);
    if (!wide.matches) pane.classList.remove('open');
    input.focus(); input.setSelectionRange(input.value.length, input.value.length);
  }

  function step(k) { return function () { zoom = Math.min(8, Math.max(.25, k ? zoom * k : 1)); lay(); }; }
  btn.addEventListener('click', function () { setOpen(!pane.classList.contains('open'), true); });
  /* The file's button in an answer shows the file. Before the button's own
     handler, which would download it. */
  messages.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('.msg.bot .msg-text a[data-cv]'), p = a && pieceOf(a.getAttribute('href'));
    if (!p || e.ctrlKey || e.metaKey) return;
    e.preventDefault(); e.stopPropagation();
    refresh();
    open(p);
  }, true);
  b('close').addEventListener('click', function () { setOpen(false, true); btn.focus(); });
  b('prev').addEventListener('click', function () { show(at - 1); });
  b('next').addEventListener('click', function () { show(at + 1); });
  b('out').addEventListener('click', step(1 / 1.3));
  b('in').addEventListener('click', step(1.3));
  b('fit').addEventListener('click', step(0));
  b('mark').addEventListener('click', function () { marking(!pane.classList.contains('cv-marking')); });
  window.addEventListener('resize', lay);
  /* Claude's 3D Builds has no door from here: the file is saved and the page
     opened, and the person drops one on the other. */
  b('builds').addEventListener('click', function () {
    var a = document.createElement('a');
    a.href = pieces[at].step + '?dl=1'; a.download = ''; a.click();
  });

  var timer = null;
  new MutationObserver(function () { clearTimeout(timer); timer = setTimeout(refresh, 250); })
    .observe(messages, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
  refresh();
})();
