/* The canvas reads the 3D files a CAD program writes (static/canvas-mesh.js).
   Run: node local/test_canvas_mesh.js

   2026-12-27: a part was delivered as .step and .3mf and the canvas showed
   nothing at all, because .obj was the only model it knew. */
'use strict';
const zlib = require('zlib');
const M = require('./static/canvas-mesh.js');
let bad = 0;
function check(what, ok, got) { console.log((ok ? '  ok    ' : '  FAIL  ') + what + (ok ? '' : '  ' + JSON.stringify(got))); if (!ok) bad++; }

const P = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => [i & 1 ? 10 : 0, i & 2 ? 20 : 0, i & 4 ? 30 : 0]);
const F = [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4], [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]];
const mesh = '<mesh><vertices>' + P.map((p) => `<vertex x="${p[0]}" y="${p[1]}" z="${p[2]}"/>`).join('') + '</vertices><triangles>'
  + F.map((f) => `<triangle v1="${f[0]}" v2="${f[1]}" v3="${f[2]}"/>`).join('') + '</triangles></mesh>';

function zip(files, how) {
  const parts = [], dir = []; let at = 0;
  for (const [name, text] of Object.entries(files)) {
    const raw = Buffer.from(text), data = how === 8 ? zlib.deflateRawSync(raw) : raw, n = Buffer.from(name);
    const h = Buffer.alloc(30); h.writeUInt32LE(0x04034b50, 0); h.writeUInt16LE(how, 8); h.writeUInt32LE(data.length, 18); h.writeUInt32LE(raw.length, 22); h.writeUInt16LE(n.length, 26);
    const d = Buffer.alloc(46); d.writeUInt32LE(0x02014b50, 0); d.writeUInt16LE(how, 10); d.writeUInt32LE(data.length, 20); d.writeUInt32LE(raw.length, 24); d.writeUInt16LE(n.length, 28); d.writeUInt32LE(at, 42);
    parts.push(h, n, data); dir.push(d, n); at += 30 + n.length + data.length;
  }
  const cd = Buffer.concat(dir), e = Buffer.alloc(22);
  e.writeUInt32LE(0x06054b50, 0); e.writeUInt16LE(dir.length / 2, 10); e.writeUInt32LE(cd.length, 12); e.writeUInt32LE(at, 16);
  const b = Buffer.concat([...parts, cd, e]);
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.length);
}
const bounds = (tri) => [0, 1, 2].map((i) => { const v = tri.flat().map((p) => p[i]); return [Math.min(...v), Math.max(...v)]; });
const buf = (s) => { const b = Buffer.from(s); return b.buffer.slice(b.byteOffset, b.byteOffset + b.length); };

(async () => {
  for (const how of [8, 0]) {
    const tri = await M.read('3mf', zip({ '[Content_Types].xml': '<x/>', '3D/3dmodel.model': `<model><resources><object id="2">${mesh}</object></resources><build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 100 0 5"/></build></model>` }, how));
    check(`a 3MF ${how ? 'packed' : 'stored'}, put where its build says`, tri.length === 12 && JSON.stringify(bounds(tri)) === '[[100,110],[0,20],[5,35]]', bounds(tri));
    check('  and it has the twelve edges of a box', M.edges(tri).length === 12, M.edges(tri).length);
  }
  const many = await M.read('3mf', zip({
    '3D/Objects/a.model': `<model><resources><basematerials id="9"><base name="r" displaycolor="#FF0000FF"/></basematerials><object id="1" pid="9" pindex="0">${mesh}</object></resources></model>`,
    '3D/3dmodel.model': '<m:model><m:resources><m:object id="5"><m:components><m:component p:path="/3D/Objects/a.model" objectid="1" transform="0 1 0 -1 0 0 0 0 1 0 0 0"/><m:component p:path="/3D/Objects/a.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 50 0 0"/></m:components></m:object></m:resources><m:build><m:item objectid="5" transform="1 0 0 0 1 0 0 0 1 0 0 7"/></m:build></m:model>',
  }, 8));
  check('parts kept in other files, turned and moved, in their colour', many.length === 24 && JSON.stringify(bounds(many)) === '[[-20,60],[0,20],[7,37]]' && many[0][0].slice(3).join() === '1,0,0', [bounds(many), many[0][0]]);

  const stl = Buffer.alloc(84 + 50 * F.length); stl.writeUInt32LE(F.length, 80);
  F.forEach((f, i) => f.forEach((v, j) => P[v].forEach((x, k) => stl.writeFloatLE(x, 84 + i * 50 + 12 + j * 12 + k * 4))));
  const s = await M.read('stl', stl.buffer.slice(stl.byteOffset, stl.byteOffset + stl.length));
  check('an STL as bytes', s.length === 12 && JSON.stringify(bounds(s)) === '[[0,10],[0,20],[0,30]]', bounds(s));
  const ascii = 'solid x\n' + F.map((f) => 'facet normal 0 0 0\nouter loop\n' + f.map((v) => 'vertex ' + P[v].join(' ')).join('\n') + '\nendloop\nendfacet').join('\n') + '\nendsolid';
  check('an STL as text', (await M.read('stl', buf(ascii))).length === 12);
  const o = await M.read('obj', buf(P.map((p) => 'v ' + p.join(' ') + ' 1 0.5 0').join('\n') + '\nf 1 2 4 3\nf 5/1/1 6/1/1 8/1/1\n'));
  check("the floor plan's OBJ, with its colours", o.length === 3 && o[0][0][4] === .5, o.length);
  for (const [ext, b] of [['3mf', buf('not a zip')], ['3mf', zip({ '3D/3dmodel.model': '<model/>' }, 8)], ['stl', buf('')], ['obj', buf('# nothing')]]) {
    let said = null; try { await M.read(ext, b); } catch (e) { said = e.message; }
    check(`a broken .${ext} is an error, not a blank stage`, !!said, said);
  }
  console.log(bad ? `\n${bad} failed` : '\nall passed'); process.exit(bad ? 1 : 0);
})();
