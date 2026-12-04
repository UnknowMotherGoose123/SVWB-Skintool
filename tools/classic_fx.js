// 烘焙二代战斗模型（class_*）进化动作里的特效层（背景光、风、光环、魔法阵、烟雾……），给一代主战者用。
// 一代骨骼换掉二代骨骼后，二代进化时的这些特效就跟着没了；游戏里没法跑 Spine，所以打包时用官方 spine-core 4.2
// 逐帧算出每个特效插槽的骨骼矩阵 / 顶点、颜色、显示哪张图，替换时再拼进一代骨骼（classic.graft_fx）。
// node classic_fx.js <spine-core 4.2 iife> <清单.json：[{id, skel, atlas}]> <输出.json>
const fs = require('fs'), vm = require('vm');
const ctx = { console, Math, Float32Array, Int16Array, Uint16Array, Uint8Array, Int8Array, DataView, ArrayBuffer, TextDecoder, Array, Object, Error, Map, Set, JSON, Number, String, parseInt, parseFloat, isNaN };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const S = ctx.spine;
const list = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const FPS = 15;
// 特效插槽：名字像特效、而且待机时看不到（只在进化里出现）；人物自己的部件（进化后换的头发、武器、翅膀）不要
const FX = /(^|[_\-/ ])(ef|eff|effe|effect|fx|bg)([_\-/ \d]|$)|^ef|^eff|effect|light|aura|oura|particle|smoke|wind|magic|circle|glow|flash|impact|spark|fire|beam|shine|kira|wave|dust|flare|star|ring|sonic|zan|slash/i;
const CHAR = /hair|leg|arm|hand|body|face|head|eye|mouth|brow|cloth|skirt|weapon|spear|sword|wing|tail|foot|neck|chest|bust|ear/i;
// 名字明确是特效的（ef_ / Eff- / fx 开头、含 effect）一律算，哪怕带 body、hand（Eff_Gun_BodyAura、ef_light_hand）
const STRONG = /^_?(ef|eff|effe|fx)([_\-/ \d]|$)|effect|(^|[_\-/ ])(ef|eff|fx)[_\-/ ]/i;
const isFx = n => STRONG.test(n) || (FX.test(n) && !CHAR.test(n));
const r4 = x => Math.round(x * 1e4) / 1e4, r1 = x => Math.round(x * 10) / 10, r3 = x => Math.round(x * 1000) / 1000;
const out = {};
for (const it of list) {
  try {
    const at = new S.TextureAtlas(fs.readFileSync(it.atlas, 'utf8'));
    const sd = new S.SkeletonBinary(new S.AtlasAttachmentLoader(at)).readSkeletonData(new Uint8Array(fs.readFileSync(it.skel)));
    const page = at.pages[0];
    const sk = new S.Skeleton(sd);
    if (sd.findSkin('JP')) sk.setSkinByName('JP');
    const pose = (an, t0, t) => {
      sk.setToSetupPose();
      sd.findAnimation(an).apply(sk, t0, t, false, [], 1, S.MixBlend.setup, S.MixDirection.mixIn);
      sk.updateWorldTransform(S.Physics.update);
    };
    const visible = s => { const A = s.getAttachment(); return A && (A instanceof S.RegionAttachment || A instanceof S.MeshAttachment) && s.color.a * (A.color ? A.color.a : 1) > 0.01 && s.bone.active; };
    pose('00_idle', 0, 0);
    const idleVis = new Set(sk.drawOrder.filter(visible).map(s => s.data.name));
    const setupOrder = sk.slots.map(s => s.data.name);           // sk.slots 是数据里的顺序 = 初始绘制顺序
    const charIdx = setupOrder.map((n, i) => idleVis.has(n) ? i : -1).filter(i => i >= 0);
    const firstChar = charIdx.length ? charIdx[0] : 0;
    const extras = sd.animations.map(a => a.name).filter(n => /^10_extra_/.test(n));
    const fxSlots = new Map();                                   // 插槽名 → 序号
    const slotsOut = [], atts = [], attKey = new Map(), anims = {}, rejected = new Set();
    for (const an of extras) {
      const anim = sd.findAnimation(an), dur = anim.duration;
      const n = Math.max(2, Math.ceil(dur * FPS) + 1);
      const tracks = {};                                         // 插槽序号 → {att[], col[], m[], dv{}}
      let prev = 0;
      for (let f = 0; f < n; f++) {
        const t = Math.min(dur, f / FPS);
        pose(an, prev, t); prev = t;
        sk.drawOrder.forEach((s, di) => {
          const name = s.data.name;
          if (idleVis.has(name)) return;
          if (!isFx(name)) { if (process.env.FXDEBUG && visible(s)) rejected.add(name); return; }
          if (!visible(s)) { if (fxSlots.has(name)) { const tr = tracks[fxSlots.get(name)]; if (tr) tr.att[f] = -1; } return; }
          if (!fxSlots.has(name)) {
            fxSlots.set(name, slotsOut.length);
            const bm = s.data.blendMode;
            slotsOut.push({ name, blend: ['normal', 'additive', 'multiply', 'screen'][bm] || 'normal', behind: setupOrder.indexOf(name) < firstChar });
          }
          const si = fxSlots.get(name);
          const tr = tracks[si] = tracks[si] || { att: [], col: [], m: [], dv: {} };
          const A = s.getAttachment(), B = s.bone;
          let wv, local = null, tri, uvs;
          if (A instanceof S.RegionAttachment) {
            wv = new Array(8); A.computeWorldVertices(s, wv, 0, 2);
            local = Array.from(A.offset); tri = [0, 1, 2, 2, 3, 0]; uvs = Array.from(A.uvs);
          } else {
            wv = new Array(A.worldVerticesLength); A.computeWorldVertices(s, 0, A.worldVerticesLength, wv, 0, 2);
            if (!A.bones && !(s.deform && s.deform.length)) local = Array.from(A.vertices);
            tri = Array.from(A.triangles); uvs = Array.from(A.uvs);
          }
          const key = name + '|' + A.name + '|' + uvs.map(r4).join(',');
          if (!attKey.has(key)) {
            attKey.set(key, atts.length);
            // 刚性的（顶点 = 骨骼矩阵 × 本地顶点）存本地顶点，逐帧只记骨骼矩阵；其余逐帧记世界顶点
            atts.push({ uv: uvs.map(r4), tri, v: local ? local.map(r3) : null, n: wv.length / 2 });
          }
          const ai = attKey.get(key);
          tr.att[f] = ai;
          // 颜色 = 骨架颜色 × 插槽颜色 × 图自己的颜色（很多光效图本身就带半透明）
          const c = s.color, ac = A.color || { r: 1, g: 1, b: 1, a: 1 }, kc = sk.color;
          tr.col[f] = [r3(c.r * ac.r * kc.r), r3(c.g * ac.g * kc.g), r3(c.b * ac.b * kc.b), r3(c.a * ac.a * kc.a)];
          tr.m[f] = [r4(B.a), r4(B.b), r4(B.c), r4(B.d), r1(B.worldX), r1(B.worldY)];
          if (!atts[ai].v) (tr.dv[ai] = tr.dv[ai] || [])[f] = wv.map(r1);
        });
      }
      anims[an] = { fps: FPS, n, dur: r3(dur), tracks };
    }
    out[it.id] = { page: [page.width, page.height], slots: slotsOut, atts, anims };
    if (process.env.FXDEBUG) out[it.id].rejected = [...rejected];
  } catch (e) { out[it.id] = { error: String(e && e.stack || e) }; }
}
fs.writeFileSync(process.argv[4], JSON.stringify(out));
