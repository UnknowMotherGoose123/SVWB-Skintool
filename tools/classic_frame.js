// 打包一代主战者数据包时用：算每个（已转成 4.2 的）骨骼在待机首帧的头部框和全身框。
// node classic_frame.js <spine-core 4.2 的 iife 文件> <清单.json：[{id, json, atlas}]>  → 输出 JSON {id: {head:[x0,y0,x1,y1], body:[...]}}
const fs = require('fs'), vm = require('vm');
const ctx = { console, Math, Float32Array, Int16Array, Uint16Array, Uint8Array, Int8Array, DataView, ArrayBuffer, TextDecoder, Array, Object, Error, Map, Set, JSON, Number, String, parseInt, parseFloat, isNaN };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const S = ctx.spine;
const list = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const out = {};
function box(sk, test, dropFar) {
  const boxes = [];
  for (const s of sk.drawOrder) {
    if (!test(s)) continue;
    const at = s.getAttachment(); if (!at || s.color.a < 0.05) continue;
    let v;
    if (at instanceof S.RegionAttachment) { v = new Array(8); at.computeWorldVertices(s, v, 0, 2); }
    else if (at instanceof S.MeshAttachment) { v = new Array(at.worldVerticesLength); at.computeWorldVertices(s, 0, at.worldVerticesLength, v, 0, 2); }
    else continue;
    const b = [1e9, 1e9, -1e9, -1e9];
    for (let i = 0; i < v.length; i += 2) { b[0] = Math.min(b[0], v[i]); b[1] = Math.min(b[1], v[i + 1]); b[2] = Math.max(b[2], v[i]); b[3] = Math.max(b[3], v[i + 1]); }
    boxes.push(b);
  }
  let use = boxes;
  // 头部：有的骨骼在画面外停着备用的脸（进化用的 EX 脸、拷贝，如 2003 停在 x≈1700～2050，插槽数比真的头还多）。
  // 按位置把头部插槽分组（中心相距不超过 4 个插槽大小算一组），用离骨骼原点（人物站的位置）最近的那组
  if (dropFar && boxes.length >= 2) {
    const med = a => { const s = [...a].sort((p, q) => p - q); return s[s.length >> 1]; };
    const sz = Math.max(1, med(boxes.map(b => Math.max(b[2] - b[0], b[3] - b[1]))));
    const c = boxes.map(b => [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]);
    const group = boxes.map((_, i) => i);
    const root = i => { while (group[i] !== i) i = group[i] = group[group[i]]; return i; };
    for (let i = 0; i < boxes.length; i++)
      for (let j = i + 1; j < boxes.length; j++)
        if (Math.hypot(c[i][0] - c[j][0], c[i][1] - c[j][1]) <= 4 * sz) group[root(i)] = root(j);
    const groups = {};
    boxes.forEach((b, i) => (groups[root(i)] = groups[root(i)] || []).push(i));
    const dist = g => Math.abs(g.reduce((s, i) => s + c[i][0], 0) / g.length);
    const best = Object.values(groups).sort((p, q) => dist(p) - dist(q))[0];
    use = best.map(i => boxes[i]);
  }
  if (!use.length) return null;
  const b = [1e9, 1e9, -1e9, -1e9];
  for (const x of use) { b[0] = Math.min(b[0], x[0]); b[1] = Math.min(b[1], x[1]); b[2] = Math.max(b[2], x[2]); b[3] = Math.max(b[3], x[3]); }
  return b.map(x => Math.round(x * 10) / 10);
}
for (const it of list) {
  try {
    const sd = new S.SkeletonJson(new S.AtlasAttachmentLoader(new S.TextureAtlas(fs.readFileSync(it.atlas, 'utf8')))).readSkeletonData(fs.readFileSync(it.json, 'utf8'));
    // 用二代游戏实际用的 JP 皮肤：初代主战者的脸放在表情皮肤 skin_01 里（转换时复制进了 JP），默认皮肤里没有脸
    const sk = new S.Skeleton(sd); if (sd.findSkin('JP')) sk.setSkinByName('JP');
    sk.setToSetupPose(); sk.updateWorldTransform(S.Physics.update);
    const a = sd.findAnimation('idle') || sd.animations[0];
    if (a) { a.apply(sk, 0, 0, false, [], 1, S.MixBlend.setup, S.MixDirection.mixIn); sk.updateWorldTransform(S.Physics.update); }
    const effect = s => /effect|plane|^ef_|_ef_|glow|light|shadow_all|^bg/i.test(s.data.name) || /effect/i.test(s.bone.data.name);
    let head = box(sk, s => /^(head|face)(_|$)/i.test(s.data.name) && !effect(s), true);
    if (!head) head = box(sk, s => /(^|_)(head|face)/i.test(s.data.name) && !effect(s), true);
    if (!head) head = box(sk, s => /(^|_)(head|face)/i.test(s.bone.data.name) && !effect(s), true);
    // 网易做的骨骼用拼音命名：tou = 头、lian = 脸（YB_tou、MA68_tou、ganxie_lian…）
    if (!head) head = box(sk, s => /(^|_)(tou|lian)\d*$/i.test(s.data.name) && !effect(s), true);
    if (!head) head = box(sk, s => /(^|_)(tou|lian)\d*$/i.test(s.bone.data.name) && !effect(s), true);
    // 还没有：用眼睛、眉毛、嘴的范围往外推出头部（五官大约占头高的 45%，偏下）
    if (!head) {
      const f = box(sk, s => /(eye|brow|mouth|yanzhu|yanbai|yankuang|meimao|zui)/i.test(s.data.name) && !effect(s));
      if (f) {
        const fw = f[2] - f[0], fh = f[3] - f[1], hh = Math.max(fh / 0.45, fw * 1.1), cx = (f[0] + f[2]) / 2;
        head = [cx - hh * 0.45, f[1] - hh * 0.2, cx + hh * 0.45, f[1] + hh * 0.8].map(x => Math.round(x * 10) / 10);
      }
    }
    const body = box(sk, s => !effect(s));
    out[it.id] = { head, body };
  } catch (e) { out[it.id] = { error: String(e && e.message || e) }; }
}
console.log(JSON.stringify(out));
