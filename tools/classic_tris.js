// 打包一代主战者数据包时用：导出骨骼在某个动作首帧的可见三角形（带裁剪），给 classic_face.py 画图找脸。
// node classic_tris.js <spine-core 4.2 的 iife 文件> <清单.json：[{id, skel, atlas, anim}]> <输出.json>
// 输出 {id: {pages, anim, nclip, tris:[[页, x0,y0,u0,v0, x1,y1,u1,v1, x2,y2,u2,v2, 透明度, 混合方式]...]}}
// 输出每个骨骼在动作首帧的可见三角形：{id: {pages:[...], tris:[[page, x0,y0,u0,v0, x1,y1,u1,v1, x2,y2,u2,v2, a, blend]...]}}
const fs = require('fs'), vm = require('vm');
const ctx = { console, Math, Float32Array, Int16Array, Uint16Array, Uint8Array, Int8Array, Int32Array, DataView, ArrayBuffer, TextDecoder, Array, Object, Error, Map, Set, JSON, Number, String, parseInt, parseFloat, isNaN };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const S = ctx.spine;
const list = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const out = {};
for (const it of list) {
  try {
    const at = new S.TextureAtlas(fs.readFileSync(it.atlas, 'utf8'));
    const loader = new S.AtlasAttachmentLoader(at);
    const sd = it.skel.endsWith('.skel') ? new S.SkeletonBinary(loader).readSkeletonData(new Uint8Array(fs.readFileSync(it.skel)))
      : new S.SkeletonJson(loader).readSkeletonData(fs.readFileSync(it.skel, 'utf8'));
    const sk = new S.Skeleton(sd);
    const skin = it.skin || (sd.findSkin('JP') ? 'JP' : null);
    if (skin && sd.findSkin(skin)) sk.setSkinByName(skin);
    sk.setToSetupPose(); sk.updateWorldTransform(S.Physics.update);
    let a = it.anim ? sd.findAnimation(it.anim) : sd.animations.find(x => /idle/i.test(x.name));
    if (a) { a.apply(sk, 0, it.t || 0, false, [], 1, S.MixBlend.setup, S.MixDirection.mixIn); sk.updateWorldTransform(S.Physics.update); }
    const pages = at.pages.map(p => p.name);
    const tris = []; const clipper = new S.SkeletonClipping(); let nclip = 0;
    for (const s of sk.drawOrder) {
      const att = s.getAttachment(); if (!att || !s.bone.active) { clipper.clipEndWithSlot(s); continue; }
      if (att instanceof S.ClippingAttachment) { clipper.clipStart(s, att); nclip++; continue; }
      let alpha = s.color.a * sk.color.a * (att.color ? att.color.a : 1);
      if (alpha < 0.01) { clipper.clipEndWithSlot(s); continue; }
      let v, uvs, idx;
      if (att instanceof S.RegionAttachment) { v = new Array(8); att.computeWorldVertices(s, v, 0, 2); uvs = att.uvs; idx = [0, 1, 2, 2, 3, 0]; }
      else if (att instanceof S.MeshAttachment) { v = new Array(att.worldVerticesLength); att.computeWorldVertices(s, 0, att.worldVerticesLength, v, 0, 2); uvs = att.uvs; idx = att.triangles; }
      else { clipper.clipEndWithSlot(s); continue; }
      if (clipper.isClipping()) { clipper.clipTrianglesUnpacked(v, idx, idx.length, uvs); v = clipper.clippedVertices.slice(); uvs = clipper.clippedUVs.slice(); idx = clipper.clippedTriangles.slice(); }
      const reg = att.region; const pg = reg && reg.page ? pages.indexOf(reg.page.name) : (reg && reg.texture ? 0 : 0);
      const pgi = reg && reg.page ? pages.indexOf(reg.page.name) : 0;
      for (let i = 0; i < idx.length; i += 3) {
        const t = [pgi];
        for (let k = 0; k < 3; k++) { const j = idx[i + k]; t.push(+v[j * 2].toFixed(2), +v[j * 2 + 1].toFixed(2), +uvs[j * 2].toFixed(5), +uvs[j * 2 + 1].toFixed(5)); }
        t.push(+alpha.toFixed(3), s.data.blendMode);
        tris.push(t);
      }
      clipper.clipEndWithSlot(s);
    }
    clipper.clipEnd();
    out[it.id] = { pages, anim: a ? a.name : null, nclip, tris };
  } catch (e) { out[it.id] = { error: String(e && e.stack || e) }; }
}
fs.writeFileSync(process.argv[4], JSON.stringify(out));
console.log('ok', Object.keys(out).length);
