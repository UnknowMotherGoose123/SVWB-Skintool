// 打包一代主战者数据包时用：算每个（已转成 4.2 的）骨骼在待机首帧的头部框和全身框。
// node classic_frame.js <spine-core 4.2 的 iife 文件> <清单.json：[{id, json, atlas}]>  → 输出 JSON {id: {head:[x0,y0,x1,y1], body:[...]}}
const fs = require('fs'), vm = require('vm');
const ctx = { console, Math, Float32Array, Int16Array, Uint16Array, Uint8Array, Int8Array, DataView, ArrayBuffer, TextDecoder, Array, Object, Error, Map, Set, JSON, Number, String, parseInt, parseFloat, isNaN };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const S = ctx.spine;
const list = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const out = {};
function box(sk, test) {
  let b = [1e9, 1e9, -1e9, -1e9], n = 0;
  for (const s of sk.drawOrder) {
    if (!test(s)) continue;
    const at = s.getAttachment(); if (!at || s.color.a < 0.05) continue;
    let v;
    if (at instanceof S.RegionAttachment) { v = new Array(8); at.computeWorldVertices(s, v, 0, 2); }
    else if (at instanceof S.MeshAttachment) { v = new Array(at.worldVerticesLength); at.computeWorldVertices(s, 0, at.worldVerticesLength, v, 0, 2); }
    else continue;
    for (let i = 0; i < v.length; i += 2) { b[0] = Math.min(b[0], v[i]); b[1] = Math.min(b[1], v[i + 1]); b[2] = Math.max(b[2], v[i]); b[3] = Math.max(b[3], v[i + 1]); }
    n++;
  }
  return n ? b.map(x => Math.round(x * 10) / 10) : null;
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
    let head = box(sk, s => /^(head|face)(_|$)/i.test(s.data.name) && !effect(s));
    if (!head) head = box(sk, s => /(^|_)(head|face)/i.test(s.data.name) && !effect(s));
    if (!head) head = box(sk, s => /(^|_)(head|face)/i.test(s.bone.data.name) && !effect(s));
    const body = box(sk, s => !effect(s));
    out[it.id] = { head, body };
  } catch (e) { out[it.id] = { error: String(e && e.message || e) }; }
}
console.log(JSON.stringify(out));
