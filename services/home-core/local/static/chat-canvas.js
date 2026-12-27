/* The canvas: what the Designer or the Architect made, beside the conversation.
 *
 * It reads the conversation rather than being told: every page, drawing or
 * picture an answer links to is a piece, the last one is on the stage, and the
 * arrows walk back through the earlier versions. Nothing here talks to the
 * server but the download links the answers already carry.
 *
 * A page is shown in a frame that may not run scripts (`sandbox` without
 * allow-scripts) and may not fetch anything (its own CSP): it was written by a
 * model, on this origin. `allow-same-origin` only lets *this* script measure it
 * and read what is under a mark; with scripts off, the page itself gains nothing.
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
  var KINDS = { html: 'page', htm: 'page', svg: 'image', png: 'image', jpg: 'image', jpeg: 'image', webp: 'image', gif: 'image', pdf: 'pdf', obj: 'model' };

  function pieceOf(raw) {
    var u;
    try { u = new URL(raw, location.href); } catch (e) { return null; }
    if (u.origin !== location.origin || u.pathname.indexOf('/chat/download/') !== 0) return null;
    var file = decodeURIComponent(u.pathname.split('/').pop()), m = /^(.*)\.([a-z0-9]+)$/i.exec(file);
    var kind = m && KINDS[m[2].toLowerCase()];
    return kind ? { url: u.pathname, stem: u.pathname.replace(/\.[^.]+$/, ''), name: file, kind: kind } : null;
  }

  function collect() {
    var found = [];
    messages.querySelectorAll('.msg.bot:not(.streaming)').forEach(function (msg) {
      var here = [];
      msg.querySelectorAll('.msg-text a[href], .msg-text img[src]').forEach(function (el) {
        var p = pieceOf(el.getAttribute('href') || el.getAttribute('src'));
        if (p) here.push(p);
      });
      // A page and its own PDF are one piece, and the page is the one to show.
      here = here.filter(function (p) {
        return p.kind !== 'pdf' || !here.some(function (o) { return o.kind === 'page' && o.stem === p.stem; });
      });
      here.forEach(function (p) {
        found = found.filter(function (o) { return o.url !== p.url; });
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

  var first = true;
  function refresh() {
    var now = collect(), last = now[now.length - 1], had = pieces[pieces.length - 1];
    var same = now.length === pieces.length && now.every(function (p, i) { return p.url === pieces[i].url; });
    if (same) return;
    pieces = now;
    btn.hidden = !pieces.length;
    btn.querySelector('span').textContent = pieces.length || '';
    if (!pieces.length) { at = -1; pane.classList.remove('open'); return; }
    if (!had || last.url !== had.url) {
      at = pieces.length - 1;
      if (pane.classList.contains('open')) show(at);
      else if (wide.matches && !closedByHand()) setOpen(true);
      else if (!first) btn.classList.add('fresh');
    } else { at = Math.min(at, pieces.length - 1); bar(); }
    first = false;
  }

  function bar() {
    var p = pieces[at];
    nameEl.textContent = p ? p.name : ''; nameEl.title = p ? p.name : '';
    countEl.textContent = pieces.length > 1 ? (at + 1) + '/' + pieces.length : '';
    b('prev').disabled = at <= 0; b('next').disabled = at >= pieces.length - 1;
    b('save').href = p ? p.url + '?dl=1' : '#';
    ['out', 'fit', 'in', 'mark'].forEach(function (k) { b(k).disabled = !page || (k === 'mark' && !!page.view); });
    b('builds').hidden = !(p && p.kind === 'model');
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

  async function show(i) {
    if (i < 0 || !pieces[i] || !pane.classList.contains('open')) return;
    var p = pieces[at = i], mine = ++seq;
    if (page && page.view) page.view.free();          // a browser keeps only so many of these
    page = sheet = null; zoom = 1; pins = 0; marking(false); bar(); note(T.loading);
    try {
      // A document sent as PDF was printed from a page kept beside it.
      var r = await fetch(p.kind === 'pdf' ? p.stem + '.html' : p.url, { credentials: 'same-origin' });
      if (p.kind === 'pdf' && !r.ok) { if (mine === seq) note(T.pdf); return; }
      if (!r.ok) throw new Error(r.status);
      if (p.kind === 'model') {
        var words = await r.text();
        if (mine !== seq) return;
        var view = model(words);
        page = { view: view };
        stage.replaceChildren(view.el);
        bar(); lay();
        return;
      }
      var isPage = p.kind !== 'image';
      var body = isPage ? await r.text() : await r.blob();
      if (mine !== seq) return;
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
        ready(img, { w: img.naturalWidth || 1000, h: img.naturalHeight || 1000, max: 1.5 });
        bar(); lay();
      }
    } catch (e) { if (mine === seq) { page = sheet = null; bar(); note(T.failed); } }
  }

  /* A model that turns: the plan's walls and floors, from the .obj its program
     wrote -- triangles with a colour on each corner, Z up. */
  function model(text) {
    var at = [], tri = [];
    text.split('\n').forEach(function (line) {
      var w = line.trim().split(/\s+/);
      if (w[0] === 'v') at.push([+w[1], +w[2], +w[3], w[4] ? +w[4] : .8, w[5] ? +w[5] : .8, w[6] ? +w[6] : .8]);
      else if (w[0] === 'f') for (var i = 2; i < w.length - 1; i++) tri.push([w[1], w[i], w[i + 1]].map(function (n) { return at[parseInt(n, 10) - 1]; }));
    });
    tri = tri.filter(function (t) { return t[0] && t[1] && t[2]; });
    if (!tri.length) throw new Error('model');
    var lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9], data = new Float32Array(tri.length * 27), n = 0;
    tri.forEach(function (t) {
      var u = [0, 1, 2].map(function (i) { return t[1][i] - t[0][i]; }), v = [0, 1, 2].map(function (i) { return t[2][i] - t[0][i]; });
      var q = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]], d = Math.hypot(q[0], q[1], q[2]) || 1;
      t.forEach(function (p) {
        for (var i = 0; i < 3; i++) { lo[i] = Math.min(lo[i], p[i]); hi[i] = Math.max(hi[i], p[i]); }
        data.set([p[0], p[1], p[2], q[0] / d, q[1] / d, q[2] / d, p[3], p[4], p[5]], n); n += 9;
      });
    });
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
    gl.enable(gl.DEPTH_TEST);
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
    a.href = pieces[at].stem + '.step?dl=1'; a.download = ''; a.click();
  });

  var timer = null;
  new MutationObserver(function () { clearTimeout(timer); timer = setTimeout(refresh, 250); })
    .observe(messages, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
  refresh();
})();
