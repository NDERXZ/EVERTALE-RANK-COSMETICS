// Static check of the Evertale pack per pack format, with overlay resolution like the client does.
// usage: node validate.js <repo or extracted zip dir>
const fs = require('fs'), path = require('path');
const repo = process.argv[2];
const meta = JSON.parse(fs.readFileSync(path.join(repo, 'pack.mcmeta'), 'utf8'));
const overlays = (meta.overlays?.entries || []).map(e => {
  const f = e.formats;
  const [lo, hi] = Array.isArray(f) ? f : typeof f === 'object' ? [f.min_inclusive, f.max_inclusive] : [f, f];
  return { dir: e.directory, lo: e.min_format ?? lo, hi: e.max_format ?? hi };
});
const files = new Map(); // dir -> Set(logical paths)
function walk(base, d, set) { for (const n of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, n.name); n.isDirectory() ? walk(base, p, set) : set.add(path.relative(base, p).split(path.sep).join('/')); } }
const baseSet = new Set(); walk(repo, path.join(repo, 'assets'), baseSet); files.set('', baseSet);
for (const o of overlays) { const s = new Set(); const d = path.join(repo, o.dir); if (fs.existsSync(d)) walk(d, d, s); files.set(o.dir, s); }

const PNG = {};
function pngSize(abs) {
  if (PNG[abs]) return PNG[abs];
  const b = fs.readFileSync(abs);
  return (PNG[abs] = { w: b.readUInt32BE(16), h: b.readUInt32BE(20) });
}
const FORMATS = { '1.20.1': 15, '1.20.4': 22, '1.21.1': 34, '1.21.3': 42, '1.21.4': 46, '1.21.5': 55, '1.21.8': 64, '1.21.10': 69, '1.21.11': 75, '26.1': 84, '26.3': 97 };
const results = {};
for (const [ver, F] of Object.entries(FORMATS)) {
  const active = overlays.filter(o => F >= o.lo && F <= o.hi);
  const eff = new Map(); // logical -> abs
  for (const p of baseSet) eff.set(p, path.join(repo, p));
  for (const o of active) for (const p of files.get(o.dir)) eff.set(p, path.join(repo, o.dir, p));
  const probs = [];
  const P = (k, msg) => probs.push(k + ': ' + msg);
  const id2 = (s, kind, ext) => { const m = /^(?:([a-z0-9_.-]+):)?([a-z0-9_./-]+)$/.exec(s); if (!m) return null; return { ns: m[1] || 'minecraft', p: `assets/${m[1] || 'minecraft'}/${kind}/${m[2]}${ext}` }; };
  const json = {};
  for (const [p, abs] of eff) if (/\.(json|mcmeta)$/.test(p)) { try { json[p] = JSON.parse(fs.readFileSync(abs, 'utf8')); } catch (e) { P('json', p + ' ' + e.message); } }
  const atlasSprites = new Set();
  for (const [p, j] of Object.entries(json)) if (/^assets\/[^/]+\/atlases\//.test(p)) for (const s of j.sources || []) if (/single$/.test(s.type)) atlasSprites.add(s.sprite || s.resource);
  for (const [p, j] of Object.entries(json)) {
    if (/^assets\/[^/]+\/models\//.test(p)) {
      for (const [k, t] of Object.entries(j.textures || {})) {
        if (typeof t !== 'string' || t.startsWith('#')) continue;
        const r = id2(t, 'textures', '.png');
        if (!r) { P('texref-syntax', `${p} ${k}=${t}`); continue; }
        if (r.ns !== 'minecraft' && !eff.has(r.p) && !atlasSprites.has(t)) P('texref-missing', `${p} ${k}=${t}`);
      }
      if (j.parent && !j.parent.startsWith('builtin/')) { const r = id2(j.parent, 'models', '.json'); if (r && r.ns !== 'minecraft' && !eff.has(r.p)) P('parent-missing', `${p} -> ${j.parent}`); }
      for (const e of j.elements || []) {
        for (const v of [...e.from, ...e.to]) if (v < -16 || v > 32) { P('coord', `${p} ${v}`); break; }
        if (e.rotation) {
          const a = e.rotation.angle;
          if (a !== undefined && ![-45, -22.5, 0, 22.5, 45].includes(a)) P('angle', `${p} ${a}`);
          if (e.rotation.axis && !['x', 'y', 'z'].includes(e.rotation.axis)) P('axis', `${p} ${e.rotation.axis}`);
        }
        for (const [fn, fc] of Object.entries(e.faces || {})) {
          if (fc.uv) for (const u of fc.uv) if (u < 0 || u > 16) { P('uv', `${p} ${fn} ${u}`); break; }
          if (fc.rotation !== undefined && ![0, 90, 180, 270].includes(fc.rotation)) P('facerot', `${p} ${fc.rotation}`);
        }
      }
    }
    if (F >= 46 && /^assets\/[^/]+\/items\//.test(p)) {
      const walkM = v => { if (Array.isArray(v)) v.forEach(walkM); else if (v && typeof v === 'object') { if (typeof v.model === 'string' && /model$/.test(v.type || '')) { const r = id2(v.model, 'models', '.json'); if (r && r.ns !== 'minecraft' && !eff.has(r.p)) P('itemdef-model', `${p} -> ${v.model}`); } Object.values(v).forEach(walkM); } };
      walkM(j);
    }
    if (/^assets\/[^/]+\/font\/[^/]+\.json$/.test(p)) for (const pr of j.providers || []) {
      if (!/bitmap$/.test(pr.type)) continue;
      const r = id2(pr.file.replace(/\.png$/, ''), 'textures', '.png');
      const abs = r && eff.get(r.p);
      if (!abs) { if (r?.ns !== 'minecraft' || !/font\/(ascii|accented|nonlatin|unicode)/.test(r.p)) P('font-file', `${p} ${pr.file}`); continue; }
      const h = pr.height ?? 8; if (pr.ascent > h) P('font-ascent', `${p} ${pr.file} ascent ${pr.ascent} > height ${h}`);
      const { w, h: ih } = pngSize(abs); const rows = pr.chars.length, cols = [...pr.chars[0]].length;
      if (ih % rows || w % cols) P('font-grid', `${p} ${pr.file} ${w}x${ih} for ${cols}x${rows}`);
    }
    if (p.endsWith('.png.mcmeta') && j.animation) {
      const abs = eff.get(p.slice(0, -7)); if (!abs) { P('anim-orphan', p); continue; }
      const { w, h } = pngSize(abs); const fw = j.animation.width ?? Math.min(w, h), fh = j.animation.height ?? fw;
      if (w % fw || h % fh) P('anim-size', `${p} ${w}x${h} frame ${fw}x${fh}`);
    }
  }
  results[ver] = probs;
}
for (const [ver, probs] of Object.entries(results)) {
  const byKind = {}; for (const s of probs) { const k = s.split(':')[0]; (byKind[k] = byKind[k] || []).push(s); }
  console.log(`== ${ver} (format ${FORMATS[ver]}): ${probs.length} problems` + Object.entries(byKind).map(([k, v]) => ` ${k}=${v.length}`).join(''));
  for (const v of Object.values(byKind)) v.slice(0, 4).forEach(s => console.log('   ' + s));
}
