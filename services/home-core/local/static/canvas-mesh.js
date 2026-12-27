/* Reads a 3D file into triangles for the canvas (static/chat-canvas.js).
 *
 * The house's floor-plan program writes .obj; a CAD program writes .3mf (a zip
 * with XML in it) and .stl. Each becomes the same list: a triangle is three
 * points, a point is [x, y, z, r, g, b], Z up, in the file's own units. The
 * file came off the share: it is read as numbers, never put on the page. */
(function (root) {
  'use strict';
  var MOST = 1200000;                       // triangles; past this a phone gives up
  // One colour per part, so an assembly reads as parts.
  var PARTS = [[.70, .75, .81], [.91, .62, .33], [.45, .67, .63], [.80, .56, .66], [.62, .63, .87], [.80, .77, .48]];

  function enough(tri) {
    if (!tri.length) throw new Error('no triangles');
    if (tri.length > MOST) throw new Error('too many triangles');
    return tri;
  }

  function obj(text) {
    var at = [], tri = [];
    text.split('\n').forEach(function (line) {
      var w = line.trim().split(/\s+/);
      if (w[0] === 'v') at.push([+w[1], +w[2], +w[3], w[4] ? +w[4] : .8, w[5] ? +w[5] : .8, w[6] ? +w[6] : .8]);
      else if (w[0] === 'f') for (var i = 2; i < w.length - 1; i++) tri.push([w[1], w[i], w[i + 1]].map(function (n) {
        n = parseInt(n, 10); return at[n < 0 ? at.length + n : n - 1];
      }));
    });
    return tri.filter(function (t) { return t[0] && t[1] && t[2]; });
  }

  function stl(buf) {
    var view = new DataView(buf), n = buf.byteLength >= 84 ? view.getUint32(80, true) : -1, c = PARTS[0], tri = [];
    if (n >= 0 && buf.byteLength === 84 + n * 50) {
      if (n > MOST) throw new Error('too many triangles');
      for (var i = 0, o = 96; i < n; i++, o += 50) {
        tri.push([0, 12, 24].map(function (k) {
          return [view.getFloat32(o + k, true), view.getFloat32(o + k + 4, true), view.getFloat32(o + k + 8, true), c[0], c[1], c[2]];
        }));
      }
      return tri;
    }
    var re = /vertex\s+(\S+)\s+(\S+)\s+(\S+)/g, text = new TextDecoder().decode(buf), m, some = [];
    while ((m = re.exec(text))) {
      some.push([+m[1], +m[2], +m[3], c[0], c[1], c[2]]);
      if (some.length === 3) { tri.push(some); some = []; }
    }
    return tri;
  }

  /* The files in a zip whose name passes `want`, read from its directory. */
  async function unzip(buf, want) {
    var view = new DataView(buf), out = {}, end = buf.byteLength - 22, room = 200e6;
    while (end >= 0 && view.getUint32(end, true) !== 0x06054b50) end--;
    if (end < 0) throw new Error('not a zip');
    var n = view.getUint16(end + 10, true), at = view.getUint32(end + 16, true);
    for (var i = 0; i < n && view.getUint32(at, true) === 0x02014b50; i++) {
      var how = view.getUint16(at + 10, true), packed = view.getUint32(at + 20, true), full = view.getUint32(at + 24, true);
      var nl = view.getUint16(at + 28, true), more = view.getUint16(at + 30, true) + view.getUint16(at + 32, true), local = view.getUint32(at + 42, true);
      var name = new TextDecoder().decode(new Uint8Array(buf, at + 46, nl));
      if (want(name)) {
        room -= full;
        if (room < 0) throw new Error('too big');
        var from = local + 30 + view.getUint16(local + 26, true) + view.getUint16(local + 28, true);
        var bytes = new Uint8Array(buf, from, packed);
        if (how === 8) out['/' + name] = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).text();
        else if (how === 0) out['/' + name] = new TextDecoder().decode(bytes);
        else throw new Error('zip method ' + how);
      }
      at += 46 + nl + more;
    }
    return out;
  }

  function attrs(s) {
    var a = {}, re = /([\w:]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g, m;
    while ((m = re.exec(s))) a[m[1].replace(/^.*:/, '')] = m[2] === undefined ? m[3] : m[2];
    return a;
  }
  // A 3MF transform is a 4x3 matrix, row by row, for a row vector: p' = p * M.
  function matrix(s) {
    var m = (s || '').trim().split(/\s+/).map(Number);
    return m.length === 12 && m.every(isFinite) ? m : [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0];
  }
  function moved(p, m) {
    return [p[0] * m[0] + p[1] * m[3] + p[2] * m[6] + m[9], p[0] * m[1] + p[1] * m[4] + p[2] * m[7] + m[10], p[0] * m[2] + p[1] * m[5] + p[2] * m[8] + m[11]];
  }
  function colour(hex) {
    var m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(hex || '');
    return m && [1, 2, 3].map(function (i) { return parseInt(m[i], 16) / 255; });
  }

  async function threemf(buf) {
    var files = await unzip(buf, function (n) { return /\.model$/i.test(n); });
    var things = {}, colours = {}, build = [];
    Object.keys(files).forEach(function (file) {
      var re = /<(\/?)(?:\w+:)?(object|vertex|triangle|component|item|basematerials|base|colorgroup|color)\b([^>]*)>/g, text = files[file], m, thing = null, group = null;
      while ((m = re.exec(text))) {
        if (m[1]) { if (m[2] === 'object') thing = null; continue; }
        var a = attrs(m[3]);
        switch (m[2]) {
          case 'basematerials': case 'colorgroup': group = colours[file + '#' + a.id] = []; break;
          case 'base': case 'color': if (group) group.push(colour(a.displaycolor || a.color)); break;
          case 'object': thing = things[file + '#' + a.id] = { at: [], tri: [], parts: [], own: a.pid ? file + '#' + a.pid : null, index: +a.pindex || 0 }; break;
          case 'vertex': if (thing) thing.at.push([+a.x, +a.y, +a.z]); break;
          case 'triangle': if (thing) thing.tri.push([+a.v1, +a.v2, +a.v3]); break;
          case 'component': if (thing) thing.parts.push([(a.path || file) + '#' + a.objectid, matrix(a.transform)]); break;
          case 'item': build.push([(a.path || file) + '#' + a.objectid, matrix(a.transform)]); break;
        }
      }
    });
    if (!build.length) build = Object.keys(things).map(function (k) { return [k, matrix('')]; });
    var tri = [], count = 0;
    function put(key, moves, deep) {
      var t = things[key];
      if (!t || deep > 8) return;
      if (t.tri.length) {
        var c = (t.own && (colours[t.own] || [])[t.index]) || PARTS[count++ % PARTS.length];
        var at = t.at.map(function (p) { return moves.reduce(moved, p).concat(c); });
        t.tri.forEach(function (v) { if (at[v[0]] && at[v[1]] && at[v[2]]) tri.push([at[v[0]], at[v[1]], at[v[2]]]); });
        if (tri.length > MOST) throw new Error('too many triangles');
      }
      t.parts.forEach(function (p) { put(p[0], [p[1]].concat(moves), deep + 1); });
    }
    build.forEach(function (b) { put(b[0], [b[1]], 0); });
    return tri;
  }

  /* The lines a drawing of the part would have: where two faces meet at an
     angle, and where a face has no neighbour. */
  function edges(tri) {
    if (tri.length > 250000) return [];
    var seen = new Map(), out = [];
    function key(p) { return p[0].toFixed(3) + ',' + p[1].toFixed(3) + ',' + p[2].toFixed(3); }
    tri.forEach(function (t) {
      var u = [0, 1, 2].map(function (i) { return t[1][i] - t[0][i]; }), v = [0, 1, 2].map(function (i) { return t[2][i] - t[0][i]; });
      var q = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]], d = Math.hypot(q[0], q[1], q[2]);
      if (!d) return;
      q = q.map(function (x) { return x / d; });
      var ks = t.map(key);
      [[0, 1], [1, 2], [2, 0]].forEach(function (e) {
        var a = ks[e[0]], b = ks[e[1]], k = a < b ? a + '|' + b : b + '|' + a, had = seen.get(k);
        if (!had) seen.set(k, { p: [t[e[0]], t[e[1]]], n: q, times: 1, sharp: false });
        else { had.times++; if (had.n[0] * q[0] + had.n[1] * q[1] + had.n[2] * q[2] < .87) had.sharp = true; }
      });
    });
    seen.forEach(function (e) { if (e.sharp || e.times === 1) out.push(e.p); });
    return out;
  }

  async function read(ext, buf) {
    return enough(ext === '3mf' ? await threemf(buf) : ext === 'stl' ? stl(buf) : obj(new TextDecoder().decode(buf)));
  }

  root.CanvasMesh = { read: read, edges: edges };
  if (typeof module !== 'undefined') module.exports = root.CanvasMesh;
})(typeof window !== 'undefined' ? window : globalThis);
