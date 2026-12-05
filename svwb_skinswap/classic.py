"""初代影之诗（怀旧服）主战者 → 二代。

一代主战者是 Spine 3.8 的 JSON 骨骼，二代用 Spine 4.2 运行库。二代游戏按骨骼文本资源的名字判断格式
（名字里带 ".skel" 按二进制读，否则按 JSON 读，见 il2cpp 的 SkeletonDataAsset.GetSkeletonData），
所以这里把 3.8 的 JSON 转成 4.2 的 JSON，换进目标皮肤的模型包即可。
"""
import copy
import json
import re

SPINE_VERSION = '4.2.38'
ALGO_VER = 'classic-2026.12.04-9'     # 生成算法有变化时改这里，让结果缓存失效


# ------------------------------------------------------------------ Spine 3.8 JSON → 4.2 JSON
def _wrap180(d):
    """把角度差折到 [-180, 180]（3.8 的旋转时间轴按最短路径插值，4.x 直接线性插值）。"""
    return d - (16384 - int(16384.499999999996 - d / 360)) * 360


def _bezier(key, t1, t2, v1s, v2s):
    """3.8 的归一化贝塞尔 (c1,c2,c3,c4) → 4.x 每个通道的 [cx1, cy1, cx2, cy2]（时间/数值的绝对坐标）。"""
    c = key.get('curve')
    if isinstance(c, list):
        c1, c2, c3, c4 = (list(c) + [0, 0, 1, 1])[:4]
    else:
        c1, c2, c3, c4 = c, key.get('c2', 0), key.get('c3', 1), key.get('c4', 1)
    dt = t2 - t1
    out = []
    for v1, v2 in zip(v1s, v2s):
        dv = v2 - v1
        out += [round(t1 + c1 * dt, 5), round(v1 + c2 * dv, 5), round(t1 + c3 * dt, 5), round(v1 + c4 * dv, 5)]
    return out


def _curve_timeline(keys, getter, setter):
    """通用：逐帧取各通道数值（getter），写出 4.x 关键帧（setter），并换算曲线。"""
    out = []
    vals = [getter(k) for k in keys]
    for i, k in enumerate(keys):
        nk = {}
        t = k.get('time', 0)
        if t:
            nk['time'] = t
        setter(nk, vals[i])
        c = k.get('curve')
        if c is not None and i + 1 < len(keys):
            if c == 'stepped':
                nk['curve'] = 'stepped'
            else:
                nk['curve'] = _bezier(k, t, keys[i + 1].get('time', 0), vals[i], vals[i + 1])
        out.append(nk)
    return out


def _color4(hexs):
    hexs = (hexs or 'ffffffff').ljust(8, 'f')
    return [int(hexs[i:i + 2], 16) / 255 for i in range(0, 8, 2)]


def _color3(hexs):
    hexs = (hexs or 'ffffff')[:6].ljust(6, 'f')
    return [int(hexs[i:i + 2], 16) / 255 for i in range(0, 6, 2)]


def _rotate(keys):
    vals, prev = [], None
    for k in keys:
        a = k.get('angle', 0)
        if prev is not None:
            a = prev + _wrap180(a - prev)
        vals.append(a)
        prev = a
    ks = [dict(k, _v=v) for k, v in zip(keys, vals)]
    return _curve_timeline(ks, lambda k: [k['_v']], lambda nk, v: nk.__setitem__('value', round(v[0], 4)))


def _xy(keys, default):
    def setter(nk, v):
        nk['x'], nk['y'] = v
    return _curve_timeline(keys, lambda k: [k.get('x', default), k.get('y', default)], setter)


def _convert_animation(a):
    out = {}
    if 'slots' in a:
        slots = {}
        for sn, tls in a['slots'].items():
            s = {}
            for tn, keys in tls.items():
                if tn == 'attachment':
                    s['attachment'] = [{k2: v for k2, v in k.items() if k2 in ('time', 'name')} for k in keys]
                elif tn == 'color':
                    s['rgba'] = _curve_timeline(keys, lambda k: _color4(k.get('color')),
                                                lambda nk, v, keys=keys: None)
                    for nk, k in zip(s['rgba'], keys):
                        nk['color'] = k.get('color', 'ffffffff')
                elif tn == 'twoColor':
                    s['rgba2'] = _curve_timeline(keys, lambda k: _color4(k.get('light')) + _color3(k.get('dark')),
                                                 lambda nk, v: None)
                    for nk, k in zip(s['rgba2'], keys):
                        nk['light'] = k.get('light', 'ffffffff')
                        nk['dark'] = k.get('dark', 'ffffff')
            slots[sn] = s
        out['slots'] = slots
    if 'bones' in a:
        bones = {}
        for bn, tls in a['bones'].items():
            b = {}
            for tn, keys in tls.items():
                if tn == 'rotate':
                    b['rotate'] = _rotate(keys)
                elif tn in ('translate', 'shear'):
                    b[tn] = _xy(keys, 0)
                elif tn == 'scale':
                    b[tn] = _xy(keys, 1)
            bones[bn] = b
        out['bones'] = bones
    if 'ik' in a:
        ik = {}
        for n, keys in a['ik'].items():
            def setter(nk, v, src=None):
                nk['mix'], nk['softness'] = v
            tl = _curve_timeline(keys, lambda k: [k.get('mix', 1), k.get('softness', 0)], setter)
            for nk, k in zip(tl, keys):
                for f in ('bendPositive', 'compress', 'stretch'):
                    if f in k:
                        nk[f] = k[f]
            ik[n] = tl
        out['ik'] = ik
    if 'transform' in a:
        tr = {}
        for n, keys in a['transform'].items():
            def setter(nk, v):
                nk['mixRotate'], nk['mixX'], nk['mixY'], nk['mixScaleX'], nk['mixScaleY'], nk['mixShearY'] = v
            tr[n] = _curve_timeline(keys, lambda k: [k.get('rotateMix', 1), k.get('translateMix', 1), k.get('translateMix', 1),
                                                     k.get('scaleMix', 1), k.get('scaleMix', 1), k.get('shearMix', 1)], setter)
        out['transform'] = tr
    if 'path' in a:
        pa = {}
        for n, tls in a['path'].items():
            p = {}
            for tn, keys in tls.items():
                if tn in ('position', 'spacing'):
                    p[tn] = _curve_timeline(keys, lambda k, tn=tn: [k.get(tn, 0)],
                                            lambda nk, v: nk.__setitem__('value', v[0]))
                elif tn == 'mix':
                    def setter(nk, v):
                        nk['mixRotate'], nk['mixX'], nk['mixY'] = v
                    p['mix'] = _curve_timeline(keys, lambda k: [k.get('rotateMix', 1), k.get('translateMix', 1),
                                                                k.get('translateMix', 1)], setter)
            pa[n] = p
        out['path'] = pa
    deform = a.get('deform') or a.get('ffd')
    if deform:
        att = {}
        for skin, slots in deform.items():
            for sn, atts in slots.items():
                for an, keys in atts.items():
                    tl = []
                    for i, k in enumerate(keys):       # 形变只有一个通道：每段从 0 走到 1
                        nk = {}
                        t = k.get('time', 0)
                        if t:
                            nk['time'] = t
                        for f in ('offset', 'vertices'):
                            if f in k:
                                nk[f] = k[f]
                        c = k.get('curve')
                        if c is not None and i + 1 < len(keys):
                            nk['curve'] = 'stepped' if c == 'stepped' else _bezier(k, t, keys[i + 1].get('time', 0), [0], [1])
                        tl.append(nk)
                    att.setdefault(skin, {}).setdefault(sn, {})[an] = {'deform': tl}
        out['attachments'] = att
    do = a.get('drawOrder') or a.get('draworder')
    if do:
        out['drawOrder'] = do
    if 'umaFront' in a:                          # 赛马娘手臂提到最前的标记，写出骨骼前由 uma_front 转成 drawOrder
        out['umaFront'] = a['umaFront']
    if 'events' in a:
        out['events'] = a['events']
    return out


def convert_skeleton(d, extra_skins=('JP', 'US')):
    """Spine 3.8 的骨骼 JSON（dict）→ 4.2 的 JSON（dict）。extra_skins：额外补的空皮肤（二代按 ID 调 SetSkin）。"""
    d = copy.deepcopy(d)
    sk = d.get('skeleton', {})
    out = {'skeleton': {k: sk[k] for k in ('hash', 'x', 'y', 'width', 'height') if k in sk}}
    out['skeleton']['spine'] = SPINE_VERSION
    bones = []
    for b in d.get('bones', []):
        b = dict(b)
        if 'transform' in b:
            b['inherit'] = b.pop('transform')
        bones.append(b)
    out['bones'] = bones
    out['slots'] = d.get('slots', [])
    if d.get('ik'):
        out['ik'] = d['ik']
    if d.get('transform'):
        trs = []
        for t in d['transform']:
            t = dict(t)
            rm, tm, sm, hm = (t.pop(k, 1) for k in ('rotateMix', 'translateMix', 'scaleMix', 'shearMix'))
            t.update(mixRotate=rm, mixX=tm, mixY=tm, mixScaleX=sm, mixScaleY=sm, mixShearY=hm)
            trs.append(t)
        out['transform'] = trs
    if d.get('path'):
        ps = []
        for p in d['path']:
            p = dict(p)
            rm, tm = p.pop('rotateMix', 1), p.pop('translateMix', 1)
            p.update(mixRotate=rm, mixX=tm, mixY=tm)
            ps.append(p)
        out['path'] = ps
    skins = d.get('skins', [])
    if isinstance(skins, dict):                       # 3.7 及以前：{皮肤名: {槽: {附件}}}
        skins = [{'name': n, 'attachments': a} for n, a in skins.items()]
    for s in skins:
        for sl in s.get('attachments', {}).values():
            for att in sl.values():
                if att.get('type') == 'linkedmesh' and 'deform' in att:
                    att['timelines'] = att.pop('deform')
    have = {s['name'] for s in skins}
    # 一代有的主战者把表情脸（眼睛、嘴）放在 skin_01、skin_02…（按台词的 face_id 切换），default 里只有身体。
    # 二代只会 SetSkin("JP"/"US")，补的皮肤里放第一套表情（待机用的 face 1），不然脸是空的
    face = next((s for s in skins if s['name'] == 'skin_01'), None)
    for n in extra_skins:
        if n not in have:
            skins.append({'name': n, 'attachments': copy.deepcopy(face.get('attachments', {})) if face else {}})
    out['skins'] = skins
    if d.get('events'):
        out['events'] = d['events']
    out['animations'] = {n: _convert_animation(a) for n, a in d.get('animations', {}).items()}
    if face:
        for a in out['animations'].values():      # 形变动作按皮肤名找附件：skin_01 的也给补的皮肤一份
            att = a.get('attachments')
            if att and 'skin_01' in att:
                for n in extra_skins:
                    if n not in have:
                        att[n] = copy.deepcopy(att['skin_01'])
    return out


def rename_atlas_page(atlas_text, new_page, size=None):
    """把 atlas 里唯一一页的图片名换成 new_page（二代按材质贴图名对页）。
    size=(w, h)：同时把 size: 行改成实际贴图尺寸——经典包里有声明 8192 但贴图只有 4096 的旧包，
    声明与实际不一致时运行时按声明算 UV/绑定，会出紫块或错位（2026-12-03 用户反馈「放大变成一片紫色」）。"""
    lines = atlas_text.replace('\r\n', '\n').split('\n')
    for i, ln in enumerate(lines):
        if ln.strip():
            if ln.strip().endswith('.png'):
                lines[i] = new_page
            break
    if size and size[0] > 0 and size[1] > 0:
        for i, ln in enumerate(lines):
            if ln.strip().lower().startswith('size:'):
                lines[i] = 'size: %d,%d' % (int(size[0]), int(size[1]))
                break
    return '\n'.join(lines)


def dumps(d):
    return json.dumps(d, ensure_ascii=False, separators=(',', ':'))


# ------------------------------------------------------------------ 数据包（.svpack）
import io  # noqa: E402
import os  # noqa: E402
import threading  # noqa: E402
import zipfile  # noqa: E402

PACK_KIND = 'shadowverse-classic-leaders'
CLASS_ZH = {0: '中立', 1: '精灵', 2: '皇家护卫', 3: '巫师', 4: '龙族', 5: '死灵法师', 6: '吸血鬼', 7: '主教', 8: '复仇者', 99: '其他'}


class Pack:
    """一代主战者数据包（zip）。读文件加锁：zipfile 对象不能多线程同时读。"""

    def __init__(self, path):
        self.path = path
        self._zf = zipfile.ZipFile(path)
        self._lock = threading.Lock()
        self.meta = json.loads(self._zf.read('pack.json').decode('utf-8'))
        if self.meta.get('kind') != PACK_KIND:
            raise ValueError('不是一代主战者数据包')
        self.leaders = {str(L['id']): L for L in self.meta.get('leaders', [])}
        st = os.stat(path)
        self.ident = f'{st.st_size}-{int(st.st_mtime)}-{self.meta.get("made", "")}'

    def read(self, name):
        with self._lock:
            return self._zf.read(name)

    def has(self, name):
        try:
            self._zf.getinfo(name)
            return True
        except KeyError:
            return False

    def image(self, name):
        from PIL import Image
        im = Image.open(io.BytesIO(self.read(name)))
        im.load()
        return im.convert('RGBA')

    def close(self):
        self._zf.close()


def leader_name(L):
    n = L.get('name') or {}
    return n.get('chs') or n.get('cht') or n.get('jpn') or str(L['id'])


# ------------------------------------------------------------------ 骨骼：摆放 + 动作改成二代的名字
# 二代普通皮肤的头部（待机首帧）位置很统一：战斗模型 class_* 头部中心约 (0, 220)、头高约 135；
# 对战立绘 vs_* 头部中心约 (100, 750)、头高约 280（骨骼单位，见开发记录）。一代骨骼整体缩放平移到这里。
FRAMES = {'class': ((0.0, 220.0), 135.0), 'vs': ((90.0, 705.0), 215.0)}


# 一代台词表（master_emote_chara）里的动作编号 → 一代骨骼的动画名（一代客户端写死的对应，2026-12-01 用数据包
# 272 个主战者的台词表和骨骼逐个核对过，全部对得上）。豪华皮肤（3301 起）进化是 extra_1_a/b/c 三段、投降是 negative_2_a
MOTION_NAMES = {1: 'idle', 2: 'positive', 3: 'negative', 4: 'extra', 5: 'damage', 6: 'think', 7: 'greet', 8: 'shock',
                9: 'positive_2', 10: 'negative_2', 11: 'extra_2', 12: 'extra_3', 13: 'negative_2_a',
                15: 'extra_1_a', 16: 'extra_1_b', 17: 'extra_1_c'}


def _wb_voice_key(n):
    """二代动作名 → 它播放的语音事件编号（如 10_extra_a2 → 10_2、02_lose_2 → 02_2、03_hello → 03_1）。
    只管台词表里有对应项的：投降/失败（02）、表情（03～09）、进化（10）。"""
    import re
    m = re.match(r'^(0[2-9]|10)_[a-z_]*?([0-9]?)$', n)
    if not m:
        return None
    return f'{m.group(1)}_{m.group(2) or 1}'


def anim_source(wb_name, have, emote=None):
    """二代动作名 → 用一代的哪个动作。emote：这位一代主战者的台词表（有的话按它的动作编号找，最准）。"""
    n = wb_name.lower()
    if n == 'none':
        return None                         # 二代的空动作（静止在初始姿势）
    key = _wb_voice_key(n) if emote else None
    if key:
        motion = {str(e.get('emotion_id')): e.get('motion_id') for e in emote}
        for eid in VOICE_MAP.get(key) or []:
            m = motion.get(str(eid))
            name = MOTION_NAMES.get(int(m)) if m and str(m).isdigit() else None
            if name and name in have:
                return name
    rules = [('idle_1p', 'idle'), ('idle_2p', 'idle'), ('00_idle', 'idle'), ('01_damage', 'damage'),
             ('02_lose_1', 'negative_2'), ('02_lose', 'negative'), ('03_hello', 'greet'), ('04_thanks', 'positive'),
             ('05_good', 'positive_2'), ('06_sorry', 'negative'), ('07_shock', 'shock'), ('08_think', 'think'),
             ('09_excite', 'extra_2'), ('10_extra', 'extra'), ('11_result_win_loop', 'idle'), ('11_result_win', 'positive_2'),
             ('12_result_lose', 'negative_2')]
    for pre, src in rules:
        if n.startswith(pre):
            for cand in (src, src.split('_')[0], 'idle'):
                if cand in have:
                    return cand
    return 'idle' if 'idle' in have else (next(iter(have), None))


def build_skeleton(sv1_json, head, kind, wb_anims, skins=('JP', 'US'), body=None, max_top=None, emote=None, bg=None):
    """一代 3.8 骨骼 → 摆放到二代位置、动作按二代名字准备好的 4.2 骨骼（dict）。
    head：一代待机首帧的头部框 [x0, y0, x1, y1]（打包时算好的）；kind：'class' 或 'vs'；wb_anims：目标骨骼的全部动作名。
    body + max_top：全身框的顶（耳朵、头发）摆放后不能高过 max_top，高了整体往下挪（Q 版在匹配界面用）。"""
    d = convert_skeleton(sv1_json if isinstance(sv1_json, dict) else json.loads(sv1_json), skins)
    hide_background(d, keep_bg=kind == 'class')
    (cx, cy), hh = FRAMES[kind]
    s, ox, oy = 1.0, 0.0, 0.0
    if head and head[3] > head[1]:
        s = hh / (head[3] - head[1])
        ox = cx - s * (head[0] + head[2]) / 2
        oy = cy - s * (head[1] + head[3]) / 2
        if body and max_top is not None and s * body[3] + oy > max_top:
            oy -= s * body[3] + oy - max_top
    # 缩放直接乘进数值（和 Spine 运行库读 JSON 时的 scale 一样）：不能靠外层骨骼的缩放，
    # 设了「不继承缩放」的骨骼（比如乌萨奇的脸）会无视它，脸就比身体大一倍、把身体挡住。
    scale_skeleton(d, s)
    # 平移加在根骨骼上：位移动作是在初始位置上叠加的，根骨骼有动作也不影响
    root = d['bones'][0]
    root['x'] = round(root.get('x', 0) + ox, 3)
    root['y'] = round(root.get('y', 0) + oy, 3)
    if kind == 'vs':
        add_vs_clip(d)
    src = d['animations']
    have = set(src)
    out, src_of = {}, {}
    for n in wb_anims:
        a = anim_source(n, have, emote)
        src_of[n] = a
        out[n] = src[a] if a else {}
        if a and a != 'idle' and n.lower().endswith('_loop'):
            # 结算的 12_result_lose_loop 二代是循环播放的；一代的失败动作是一段完整的表演，循环起来就是一遍遍重做
            # （2026-12-01 用户反馈「结算会循环播放战败动画」）→ 播一遍后停在最后一帧
            out[n] = hold_end(copy.deepcopy(src[a]), d['bones'][0]['name'])
    d['animations'] = out
    d['_place'] = (s, ox, oy)
    if bg is not None and kind == 'class':
        # 一代背景骨骼（神殿等）：只在二代进化动作里显示（bg = 3.8 骨骼 dict）
        d['_bg_slots'] = merge_bg(d, bg, s, ox, oy, src_of)
    return d


HOLD_SECONDS = 3600.0


def hold_end(anim, root_bone, total=HOLD_SECONDS):
    """把动作拉长到 total 秒：正常播完后各时间轴停在最后一个关键帧（Spine 过了最后一帧就保持它），
    循环播放时也要 total 秒后才会重来。做法是给根骨骼的旋转时间轴在 total 处补一个和最后一帧相同的关键帧。"""
    if _anim_duration(anim) >= total:
        return anim
    bt = anim.setdefault('bones', {}).setdefault(root_bone, {})
    rot = bt.get('rotate')
    if rot:
        last = rot[-1]
        last.pop('curve', None)                 # 最后一帧到补的那一帧之间数值不变，用直线
        rot.append({k: v for k, v in last.items() if k != 'time'} | {'time': total})
    else:
        bt['rotate'] = [{'time': 0, 'value': 0}, {'time': total, 'value': 0}]
    return anim


def _scale_vertices(att, s):
    """网格/路径/包围盒/裁剪的顶点坐标乘 s（加权顶点只乘 x、y，骨骼序号和权重不动）。"""
    t = att.get('type', 'region')
    v = att.get('vertices')
    if not v:
        return
    n = len(att.get('uvs', [])) // 2 if t == 'mesh' else att.get('vertexCount', 0)
    if len(v) == n * 2:
        att['vertices'] = [x * s for x in v]
        return
    out, i = [], 0
    while i < len(v):
        c = int(v[i])
        out.append(c)
        for j in range(c):
            b, x, y, w = v[i + 1 + j * 4: i + 5 + j * 4]
            out += [b, x * s, y * s, w]
        i += 1 + c * 4
    att['vertices'] = out


def _scale_curve(nk, s, channels, nch):
    """4.x 贝塞尔 [cx1, cy1, cx2, cy2]×通道：channels 里这些通道的数值（cy）乘 s。"""
    c = nk.get('curve')
    if not isinstance(c, list):
        return
    for ch in channels:
        if ch < nch and len(c) >= ch * 4 + 4:
            c[ch * 4 + 1] *= s
            c[ch * 4 + 3] *= s


def scale_skeleton(d, s):
    """4.2 骨骼 JSON 里所有长度类数值乘 s，等同 Spine 运行库读 JSON 时设 scale（SkeletonJson.scale）。"""
    if abs(s - 1) < 1e-9:
        return
    sk = d.get('skeleton', {})
    for k in ('x', 'y', 'width', 'height'):
        if k in sk:
            sk[k] *= s
    for b in d.get('bones', []):
        for k in ('x', 'y', 'length'):
            if k in b:
                b[k] *= s
    for c in d.get('ik', []):
        if 'softness' in c:
            c['softness'] *= s
    for c in d.get('transform', []):
        for k in ('x', 'y'):
            if k in c:
                c[k] *= s
    path_modes = {}
    for c in d.get('path', []):
        pm, sm = c.get('positionMode', 'percent'), c.get('spacingMode', 'length')
        path_modes[c['name']] = (pm == 'fixed', sm in ('length', 'fixed'))
        if pm == 'fixed' and 'position' in c:
            c['position'] *= s
        if sm in ('length', 'fixed') and 'spacing' in c:
            c['spacing'] *= s
    for skin in d.get('skins', []):
        for slot in skin.get('attachments', {}).values():
            for att in slot.values():
                t = att.get('type', 'region')
                if t in ('region', 'point'):
                    for k in ('x', 'y'):
                        if k in att:
                            att[k] *= s
                if t in ('region', 'mesh', 'linkedmesh'):
                    for k in ('width', 'height'):
                        if k in att:
                            att[k] *= s
                if t in ('mesh', 'path', 'boundingbox', 'clipping'):
                    _scale_vertices(att, s)
                if t == 'path' and 'lengths' in att:
                    att['lengths'] = [x * s for x in att['lengths']]
    for a in d.get('animations', {}).values():
        for b in a.get('bones', {}).values():
            for nk in b.get('translate', []):
                for k in ('x', 'y'):
                    if k in nk:
                        nk[k] *= s
                _scale_curve(nk, s, (0, 1), 2)
        for keys in a.get('ik', {}).values():
            for nk in keys:
                if 'softness' in nk:
                    nk['softness'] *= s
                _scale_curve(nk, s, (1,), 2)
        for pn, tls in a.get('path', {}).items():
            fixed_pos, len_spacing = path_modes.get(pn, (False, True))
            for tn, on in (('position', fixed_pos), ('spacing', len_spacing)):
                if not on:
                    continue
                for nk in tls.get(tn, []):
                    if 'value' in nk:
                        nk['value'] *= s
                    _scale_curve(nk, s, (0,), 1)
        for slots in a.get('attachments', {}).values():
            for atts in slots.values():
                for tl in atts.values():
                    for nk in tl.get('deform', []):
                        if 'vertices' in nk:
                            nk['vertices'] = [x * s for x in nk['vertices']]


# 背景、编辑参考线：一代有些主战者（尤其联动的）骨骼里自带整片背景（草地、天空、船……）。
# 战斗模型保留背景：二代的战斗头像框会按框的形状裁掉模型，背景正好铺满框内，和一代一样（用户要的效果）；
# 匹配界面的立绘没有框，背景会盖住整个画面，要隐藏。编辑用的参考线（_guide）两边都隐藏。
_BG_RE = re.compile(r'(^|[/_\s-])(bg|back_?ground|haikei|ground|field)(?=$|[/_\s\d-])', re.I)
_GUIDE_RE = re.compile(r'(^|/)_?guide', re.I)
_HEAD_RE = re.compile(r'^(head|face)(_|\d|$)', re.I)


def hide_background(d, keep_bg=False):
    """隐藏背景类插槽：去掉它们的图片附件（区域/网格），删掉对应的形变动作。返回隐藏了几个插槽。
    keep_bg：只隐藏编辑参考线，背景留着。头部所在骨骼链上的骨骼不算背景（防止整个人被当成背景）。"""
    pat = _GUIDE_RE if keep_bg else re.compile(f'{_BG_RE.pattern}|{_GUIDE_RE.pattern}', re.I)
    parent = {b['name']: b.get('parent') for b in d.get('bones', [])}

    def chain(b):
        seen = set()
        while b and b not in seen:
            seen.add(b)
            yield b
            b = parent.get(b)
    protect = set()
    for s in d.get('slots', []):
        if _HEAD_RE.search(s['name']) or _HEAD_RE.search(s.get('bone', '')):
            protect.update(chain(s.get('bone')))
    hidden = set()
    for s in d.get('slots', []):
        if _HEAD_RE.search(s['name']):
            continue
        if pat.search(s['name']) or any(pat.search(b) for b in chain(s.get('bone')) if b not in protect):
            hidden.add(s['name'])
    if not hidden:
        return 0
    removed = {}                                   # 插槽 → 删掉的附件名
    for skin in d.get('skins', []):
        atts = skin.get('attachments', {})
        for sn in hidden & set(atts):
            for an in list(atts[sn]):
                if atts[sn][an].get('type', 'region') in ('region', 'mesh', 'linkedmesh'):
                    del atts[sn][an]
                    removed.setdefault(sn, set()).add(an)
            if not atts[sn]:
                del atts[sn]
    for s in d.get('slots', []):
        if s['name'] in hidden:
            s.pop('attachment', None)
    for a in d.get('animations', {}).values():
        for slots in a.get('attachments', {}).values():
            for sn in list(slots):
                if sn in removed:
                    for an in list(slots[sn]):
                        if an in removed[sn]:
                            del slots[sn][an]
                    if not slots[sn]:
                        del slots[sn]
    return len(hidden)


# 骨骼待机首帧里的脸框（classic_face.py 画出来用 thumb 找的）→ 等效的头部框。按 246 位头部框正常的主战者统计：
# 头部框中心 ≈ 脸框中心往上 0.25 个脸框高，头部框高 ≈ 脸框高。这样摆放参数（FRAMES）不用重新标定，
# 头部框算错的（1302 拉姆只框到眼睛、1530/1906 只框到一小块、2003 被画面外的备用脸撑宽）按脸摆就对了。
FACE_HEAD = (0.0, 0.25, 0.98)
FACE_MIN_SCORE = 0.7      # 相关度低于这个不信（多半框到了别处）
FACE_MAX_RATIO = 2.5      # 原头部框比脸框大这么多倍以上：多半是脸框框小了（2005 只框到嘴、3204 的龙框到胸口）


def face_head(face, head=None):
    """骨骼脸框 [x0, y0, x1, y1, 相关度]（y 向上）→ 等效头部框；脸框不可信返回 None。"""
    if not face or len(face) < 5 or face[4] < FACE_MIN_SCORE or face[3] <= face[1]:
        return None
    h = face[3] - face[1]
    if head and head[3] > head[1] and (head[3] - head[1]) / h > FACE_MAX_RATIO:
        return None
    dx, dy, k = FACE_HEAD
    cx, cy, hh = (face[0] + face[2]) / 2 + dx * h, (face[1] + face[3]) / 2 + dy * h, k * h
    w = (face[2] - face[0]) * k
    return [round(cx - w / 2, 1), round(cy - hh / 2, 1), round(cx + w / 2, 1), round(cy + hh / 2, 1)]


def placement_head(leader, pack):
    """摆放用的头部框。打包时算的头部框可能把帽子、头饰、长发也算进去，人会被缩得太小：
    立绘里人物有正常身高的（不是 Q 版、小动物），头高最多按全身的 0.2 算。"""
    f = leader.get('frame') or {}
    head, body = f.get('head'), f.get('body')
    fh = face_head(f.get('face'), head)
    if fh and not is_chibi(leader, pack):
        return fh
    if not head or head[3] <= head[1] or not body or body[3] <= body[1]:
        return head
    cap = 0.2 * (body[3] - body[1])
    if not is_chibi(leader, pack) and head[3] - head[1] > cap:
        cy = (head[1] + head[3]) / 2
        return [head[0], cy - cap / 2, head[2], cy + cap / 2]
    return head


FULL_FIGURE = 680     # 一代立绘（1024×1024）里人物高过这个就算正常身高；Q 版、小动物明显更矮
VS_TOP = 950          # 匹配界面立绘（vs_*）：Q 版的头顶（耳朵）不高过这里，否则顶出画面（画面上沿约 1030）


def figure_height(leader, pack):
    """一代全身立绘（1024×1024）里人物的高度（像素），读不了返回 0。"""
    key = ('figure', leader['id'])
    cache = getattr(pack, '_figure', None)
    if cache is None:
        cache = pack._figure = {}
    if key not in cache:
        try:
            im = pack.image(leader['files']['base'])
            x0, y0, x1, y1 = _alpha_box(im)
            cache[key] = (y1 - y0) * 1024 / im.height        # 按 1024 高换算（高清数据包的立绘超分到了 2048）
        except Exception:
            cache[key] = 0
    return cache[key]


def is_chibi(leader, pack):
    """Q 版、小动物：立绘里人物明显比正常人矮（乌萨奇 478、大耳狗 338，正常人 820～900）。"""
    return 0 < figure_height(leader, pack) < FULL_FIGURE


# ------------------------------------------------------------------ 立绘里脸的位置
# 一代每位主战者都有一张脸部特写小图（thumb，128×128，带金框），是从全身立绘里截的。用它在全身立绘（base）里反查，
# 就知道脸在哪、多大。以前按「透明区域最高点」当头顶来裁，头顶飘着长发、翅膀、武器的（亡冥狩魂者、璐米欧儿等）
# 会把脸挤出画面。2026-12-01 对数据包 279 位全部核对过，都框在脸上。
FACE_WORK = 256          # 在缩到这么宽的立绘上找
FACE_INNER = (0.2, 0.2, 0.8, 0.8)   # 只用特写图中间这块（去掉金框和背景）


def _ncc_map(F, T):
    """零均值归一化互相关（FFT）：F 图 H×W，T 模板 h×w，返回每个左上角位置的相关度。"""
    import numpy as np
    H, W = F.shape
    h, w = T.shape
    sz = (H + h, W + w)
    t = T - T.mean()
    tn = np.sqrt((t ** 2).sum()) + 1e-9
    fF = np.fft.rfft2(F, sz)
    fo = np.conj(np.fft.rfft2(np.ones((h, w)), sz))
    corr = np.fft.irfft2(fF * np.conj(np.fft.rfft2(t, sz)), sz)[:H - h + 1, :W - w + 1]
    s1 = np.fft.irfft2(fF * fo, sz)[:H - h + 1, :W - w + 1]
    s2 = np.fft.irfft2(np.fft.rfft2(F ** 2, sz) * fo, sz)[:H - h + 1, :W - w + 1]
    var = np.maximum(s2 - s1 ** 2 / (h * w), 1e-6)
    return corr / (np.sqrt(var) * tn)


def face_box(base, thumb):
    """脸部特写 thumb 在全身立绘 base 里的位置 [x0, y0, x1, y1, 相关度]（base 像素），找不到返回 None。"""
    import numpy as np
    from PIL import Image

    def gray(im):
        c = Image.new('RGBA', im.size, (128, 128, 128, 255))
        c.alpha_composite(im.convert('RGBA'))
        return np.asarray(c.convert('L'), np.float64)
    k = FACE_WORK / base.width
    F = gray(base.resize((FACE_WORK, max(1, round(base.height * k))), Image.BILINEAR))
    tw, th = thumb.size
    tin = thumb.crop((int(FACE_INNER[0] * tw), int(FACE_INNER[1] * th), int(FACE_INNER[2] * tw), int(FACE_INNER[3] * th)))
    best = None
    # 脸框边长约是立绘宽的 9%～50%（太小的会框到手、武器上的花纹）
    for n in sorted({int(round(v)) for v in np.geomspace(22, 130, 32)}):
        if n >= min(F.shape):
            continue
        m = _ncc_map(F, gray(tin.resize((n, n), Image.BILINEAR)))
        iy, ix = np.unravel_index(np.argmax(m), m.shape)
        sc = float(m[iy, ix])
        if best is None or sc > best[4]:
            best = [ix / k, iy / k, (ix + n) / k, (iy + n) / k, sc]
    if best is None or best[4] < 0.5:
        return None
    return [round(float(v), 1) for v in best[:4]] + [round(best[4], 3)]


def leader_face(leader, pack):
    """主战者全身立绘里的脸框 [x0, y0, x1, y1]：数据包里算好的（face），旧数据包现算（有缓存），算不出返回 None。"""
    f = leader.get('face')
    if f:
        # 脸框是在原立绘（1024）上算的；高清数据包按 base_scale（v2 为 4、旧高清包为 2）等比缩放
        k = float(leader.get('base_scale') or (2 if 'base' in (leader.get('upscaled_img') or []) else 1))
        return [v * k for v in f[:4]]
    cache = getattr(pack, '_face', None)
    if cache is None:
        cache = pack._face = {}
    key = leader['id']
    if key not in cache:
        try:
            files = leader['files']
            r = face_box(pack.image(files['base']), pack.image(files['thumb'])) if 'base' in files and 'thumb' in files else None
            cache[key] = r[:4] if r else None
        except Exception:
            cache[key] = None
    return cache[key]


# 各处静态立绘里脸框摆在哪：(中心 x, 中心 y, 脸框高) 都按输出图的宽/高算比例。
#   low / vs / pict：按以前（按人物高度裁）全部主战者的中位数，正常主战者看起来和以前一样，只是不再被长发、翅膀带偏；
#   deck（卡组横幅人物层）/ emblem（自走棋头像）：照二代原版的构图量的（以前的裁法脸常落在横幅底部被牌组名挡住，
#   亡冥狩魂者只剩一团紫色火焰露在框里）。
FACE_LAYOUT = {
    'low': (0.49, 0.435, 0.344),
    'vs': (0.49, 0.43, 0.32),
    'pict': (0.49, 0.305, 0.253),
    'deck': (0.42, 0.46, 0.33),
    'emblem': (0.5, 0.5, 0.55),
}
# 卡组横幅：人物层在游戏里比横幅边框高出 18.4%（顶上这截露在框外，原版只有头顶伸出去）。
# 这截里只留脸上方那一列（头顶、头饰），两边的长发、翅膀、武器淡掉，不然会戳到横幅外面。
DECK_OVER_TOP = 0.184


def face_crop(base, face, out_wh, layout):
    """按脸框裁全身立绘：脸框中心放到 layout 的 (cx, cy)，脸框高 = layout 的比例 × 输出高。"""
    cx, cy, fh = layout
    ow, oh = out_wh
    x0, y0, x1, y1 = face[:4]
    h = (y1 - y0) / fh
    w = h * ow / oh
    left = (x0 + x1) / 2 - cx * w
    top = (y0 + y1) / 2 - cy * h
    return _crop(base, (left, top, left + w, top + h), out_wh)


def _deck_top_fade(img, face_cx, face_w):
    """卡组横幅人物层：露在框外的顶上一截只留脸上方那一列。face_cx / face_w：输出图里脸框中心 x、宽（像素）。"""
    import numpy as np
    from PIL import Image
    a = np.asarray(img.convert('RGBA'), np.float32).copy()
    H, W = a.shape[:2]
    band = DECK_OVER_TOP * H
    ys = (np.arange(H) + 0.5)[:, None]
    xs = (np.arange(W) + 0.5)[None, :]
    keep_x = np.clip((1.5 * face_w - np.abs(xs - face_cx)) / (0.6 * face_w), 0, 1)       # 脸中心两侧 0.9 个脸宽内全留
    keep_y = np.clip((ys - (band - 0.06 * H)) / (0.06 * H), 0, 1)                        # 框线上方很窄一条渐变
    a[..., 3] *= np.maximum(keep_x, keep_y)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), 'RGBA')


def deck_char(base, face, out_wh):
    """卡组横幅里的人物层（原版构图：脸在左中，右边三分之一会被卡牌挡住，底部被牌组名挡住）。"""
    cx, cy, fh = FACE_LAYOUT['deck']
    img = face_crop(base, face, out_wh, FACE_LAYOUT['deck'])
    ow, oh = out_wh
    fw = (face[2] - face[0]) / (face[3] - face[1]) * fh * oh
    return _deck_top_fade(img, cx * ow, fw)


# 对战开场（vs_* 骨骼）：屏幕中线约在 x=420，原版立绘最右大多画到 x=400～700，右边是硬切的竖边。
# 一代立绘横向铺得开的（璐米欧儿的翅膀到 1380、塞尔文到 1790）会越过中线把对面盖住，对面也是镜像的自己，
# 整屏看着像放大错位。在骨骼里加一个裁剪区，x 超过这里的部分不画（2026-12-01 用截图标定、原版 80 个骨骼核对）。
VS_CLIP_X = 600.0


def add_vs_clip(d, x_max=VS_CLIP_X):
    """给 4.2 JSON 骨骼加一个从最底层到最顶层的裁剪区：只画 x ≤ x_max（世界坐标，按根骨骼的初始变换换算）。"""
    import math
    bones = d.get('bones') or []
    if not bones:
        return False
    root = bones[0]
    rx, ry = root.get('x', 0.0), root.get('y', 0.0)
    r = math.radians(root.get('rotation', 0.0))
    shx, shy = math.radians(root.get('shearX', 0.0)), math.radians(root.get('shearY', 0.0))
    sx, sy = root.get('scaleX', 1.0), root.get('scaleY', 1.0)
    a, b = math.cos(r + shx) * sx, math.cos(r + math.pi / 2 + shy) * sy
    c, dd = math.sin(r + shx) * sx, math.sin(r + math.pi / 2 + shy) * sy
    det = a * dd - b * c
    if abs(det) < 1e-9:
        return False
    big = 100000.0
    verts = []
    for wx, wy in ((-big, -big), (x_max, -big), (x_max, big), (-big, big)):   # 世界坐标 → 根骨骼局部坐标
        px, py = wx - rx, wy - ry
        verts += [(dd * px - b * py) / det, (-c * px + a * py) / det]
    slots = d.setdefault('slots', [])
    if not slots or any(s['name'] == 'vs_clip' for s in slots):
        return False
    ui = next((i for i, s_ in enumerate(slots) if s_.get('bone') == 'uma'), None)
    slots.insert(0, {'name': 'vs_clip', 'bone': root['name'], 'attachment': 'vs_clip'})
    if ui is None:
        slots.append({'name': 'vs_clip_end', 'bone': root['name']})
    else:
        # 赛马娘的骨骼动画（两万多个三角形）不进裁剪区：裁剪会把每个三角形切开重建顶点，超过界面网格 65535 个顶点的上限，
        # 编号绕回去画成满屏碎片（2026-12-02 用户截图：对战准备界面的立绘全乱了）
        slots.insert(ui + 1, {'name': 'vs_clip_end', 'bone': root['name']})
    skins = d.setdefault('skins', [])
    default = next((s for s in skins if s.get('name') == 'default'), None)
    if default is None:
        default = {'name': 'default', 'attachments': {}}
        skins.insert(0, default)
    default.setdefault('attachments', {})['vs_clip'] = {
        'vs_clip': {'type': 'clipping', 'end': 'vs_clip_end', 'vertexCount': 4, 'vertices': [round(v, 3) for v in verts]}}
    return True


def skeleton_names_of(skel_bytes):
    """二代模型里原骨骼（二进制 .skel，个别是 JSON）的动作名，读不了返回 []。"""
    try:
        from . import spine as _spine
        js = _spine._json_skel(skel_bytes)
        if js is not None:
            return list(js.get('animations') or {})
        return _spine.Skel(skel_bytes).animation_names()
    except Exception:
        return []


# ------------------------------------------------------------------ 写进二代的资源包
def _premultiply(img):
    from PIL import Image, ImageChops
    r, g, b, a = img.split()
    return Image.merge('RGBA', (ImageChops.multiply(r, a), ImageChops.multiply(g, a), ImageChops.multiply(b, a), a))


def _set_textures(env, todo):
    """todo: [(Texture2D 对象(已 read), PIL 图, pma[, 要改的属性])]。图的尺寸就是新纹理尺寸（可以和原来不同）。"""
    import math
    from . import texfit
    bufs = texfit._resS_bufs(env)
    texs = [o.read() for o in env.objects if o.type.name == 'Texture2D']
    by_id = {t.object_reader.path_id: t for t in texs}
    resized = False
    for item in todo:
        t0, img, pma = item[:3]
        t = by_id[t0.object_reader.path_id]
        # 第 4 项（可选）：顺带改的属性 {m_Name, m_TextureFormat, wrap: (U, V)}——要在这里改：先改好存一次再交进来，
        # 这里重新读出来的对象不带那些改动（2026-12-02 一代动态卡背的载体贴图格式没改成带透明的，出了黑斑）
        for k, v in (item[3] if len(item) > 3 else {}).items():
            if k == 'wrap':
                st = t.m_TextureSettings
                st.m_WrapU, st.m_WrapV, st.m_WrapW = int(v[0]), int(v[1]), int(v[0])
            elif k.startswith('m_TextureSettings.'):
                setattr(t.m_TextureSettings, k.split('.', 1)[1], v)
            else:
                setattr(t, k, v)
        w, h = img.size
        mips = t.m_MipCount or 1
        if mips > 1:
            mips = min(mips, int(math.log2(max(w, h))) + 1)
        new = texfit._encode(img, t.m_TextureFormat, w, h, mips, pma)
        sd = t.m_StreamData
        if (w, h) != (t.m_Width, t.m_Height) or (sd and sd.path and sd.size and len(new) != sd.size):
            resized = True
            t.m_Width, t.m_Height = w, h
            if t.m_MipCount is not None:
                t.m_MipCount = mips
            t.m_CompleteImageSize = len(new)
            if sd and sd.path and sd.size:
                node = texfit._node_name(sd.path)
                bufs[node] += b'\x00' * (-len(bufs[node]) % 16)
                sd.offset, sd.size = len(bufs[node]), len(new)
                bufs[node] += new
            else:
                t.image_data = new
        elif sd and sd.path and sd.size:
            node = texfit._node_name(sd.path)
            bufs[node][sd.offset:sd.offset + sd.size] = new
        else:
            t.image_data = new
        # 尺寸没变但格式变了（DXT1→DXT5 数据翻倍）时也要更新：记录的大小和实际数据对不上，游戏一加载就崩溃
        # （2026-12-02 用户：「一点更换卡背游戏会直接崩溃」）
        t.m_CompleteImageSize = len(new)
        t.save()
    if resized:
        bufs = texfit._compact_resS(env, bufs, texs)
    texfit._put_resS(env, bufs)


def _script_bytes(d):
    s = d.m_Script
    return s.encode('utf-8', 'surrogateescape') if isinstance(s, str) else bytes(s)


def _bleed_rgb(img, radii=(1, 2, 4, 8)):
    """将透明边缘的颜色按多级模糊从不透明区外延填色，防止放大采样在轮廓边缘混出黑边。"""
    import numpy as np
    from PIL import Image, ImageFilter
    a = np.asarray(img.convert('RGBA'), np.float32)
    al = a[..., 3:4] / 255.0
    out = a[..., :3].copy()
    known = al[..., 0] > 0.02
    if known.all() or not known.any():
        return img.convert('RGB')
    pm = a[..., :3] * al
    for r in radii:
        if known.all():
            break
        blur = lambda x: np.asarray(Image.fromarray(x).filter(ImageFilter.GaussianBlur(r)), np.float32)  # noqa: E731
        num = np.stack([blur(np.uint8(np.clip(pm[..., c], 0, 255))) for c in range(3)], -1)
        den = blur(np.uint8(np.clip(al[..., 0] * 255, 0, 255)))[..., None] / 255.0
        ok = (den[..., 0] > 0.01) & ~known
        out[ok] = num[ok] / den[ok]
        known |= ok
    return Image.fromarray(np.uint8(np.clip(out, 0, 255)), 'RGB')


def _upscale_nonstatic_img(img, target_wh):
    """一代非静态主战者高清保锐超分：透明外延填色 + Lanczos 放大 + 温和两段保锐。"""
    from PIL import Image, ImageFilter
    if img.size == target_wh:
        return img
    rgba = img.convert('RGBA')
    rgb = _bleed_rgb(rgba).resize(target_wh, Image.LANCZOS)
    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.1, percent=65, threshold=2))
    alpha = rgba.getchannel('A').resize(target_wh, Image.LANCZOS)
    alpha = alpha.filter(ImageFilter.UnsharpMask(radius=0.8, percent=35, threshold=3))
    r, g, b = rgb.split()
    return Image.merge('RGBA', (r, g, b, alpha))


def _nonstatic_target_wh(img, kind, has_bg, tex_fmt, budget):
    """估算非静态贴图在不超出 budget 与 8192 单页上限下的安全超分尺寸；不适合放大则返回 None。"""
    import math
    w0, h0 = img.size
    if max(w0, h0) > 4096 or min(w0, h0) < 512:
        return None
    h_reserve = 1792 if has_bg else (768 if kind == 'class' else 0)
    s_dim = min(2.0, 8192 / w0, (8192 - h_reserve) / h0)
    if budget:
        bpp = 0.24 if tex_fmt == 25 else 0.19
        overhead = 1.25 if has_bg else (1.12 if kind == 'class' else 1.0)
        max_px = (budget * 0.84) / (bpp * overhead)
        s_budget = math.sqrt(max(1.0, max_px / max(1, w0 * h0)))
    else:
        s_budget = 1.5
    scale = int(min(s_dim, s_budget) * 8) / 8.0
    if scale < 1.25:
        return None
    nw = min(8192, max(4, int(round(w0 * scale / 4)) * 4))
    nh = min(8192 - h_reserve, max(4, int(round(h0 * scale / 4)) * 4))
    return (nw, nh) if (nw > w0 or nh > h0) else None


def rewrite_spine_bundle(data_a, kind, leader, pack, head=None, budget=None):
    """二代 Spine 预制体包（class_* 战斗模型 / vs_* 对战立绘）：骨骼换成一代的（转 4.2 JSON），图集、贴图跟着换。
    包里的对象、名字、引用关系都不动，只改这三样的内容（骨骼文本资源的名字去掉 .skel，游戏就按 JSON 读）。"""
    import UnityPy
    env = UnityPy.load(data_a)
    tas = [o for o in env.objects if o.type.name == 'TextAsset']
    skels = [(o, o.read()) for o in tas]
    # 骨骼一般是二进制 .skel；阿尼亚（1406）的模型、对战立绘存成 .json（2026-12-04 全量测试发现，原来直接报「包里没有 Spine 骨骼」）
    skels = [(o, d) for o, d in skels if d.m_Name.endswith(('.skel', '.json'))]
    if not skels:
        raise ValueError('包里没有 Spine 骨骼')
    # 主骨骼：最大的那个（有的包另带背景骨骼 *_bg）
    o_sk, d_sk = max(skels, key=lambda x: len(_script_bytes(x[1])))
    sk_name = d_sk.m_Name
    base = sk_name[:-len('.skel')] if sk_name.endswith('.skel') else sk_name[:-len('.json')]
    names = skeleton_names_of(_script_bytes(d_sk)) or ['00_idle']
    d_at = next((o.read() for o in tas if o.read().m_Name == base + '.atlas'), None)
    tex = next((o.read() for o in env.objects if o.type.name == 'Texture2D' and o.read().m_Name == base), None)
    if d_at is None or tex is None:
        raise ValueError(f'找不到 {base} 的图集或贴图')
    sv1 = json.loads(pack.read(leader['files']['skel']).decode('utf-8-sig'))
    chibi = kind == 'vs' and is_chibi(leader, pack)
    page_text = pack.read(leader['files']['atlas']).decode('utf-8-sig')
    img = pack.image(leader['files']['tex'])
    if leader.get('static'):
        idle = static_idle(sv1, leader, img, page_text, kind, budget, pack=pack)
        if idle:
            img, page_text = idle
    wide_bg = bool(sv1.pop('_wide_cutin', False))
    bgd = classic_bg(leader) if kind == 'class' else None
    skel = build_skeleton(sv1, placement_head(leader, pack), kind, names,
                          body=(leader.get('frame') or {}).get('body') if chibi else None, max_top=VS_TOP if chibi else None,
                          emote=leader.get('emote'), bg=bgd[0] if bgd else None)
    bg_n = skel.pop('_bg_slots', 0)
    place = skel.pop('_place', (1.0, 0.0, 0.0))
    wb_bytes = _script_bytes(d_sk)
    inject_wb_events(skel, wb_bytes, zero_evo=kind == 'class' and bool((leader.get('files') or {}).get('evo_se')))
    if kind == 'vs' and VS_TRIM and not leader.get('static'):
        # 入场立绘只播待机、还被立绘框裁掉下半身，却装着整张战斗模型贴图（进化部件、特效都在）：
        # 要放进二代原文件大小，只能整张缩小（2026-12-05 全量测试：83 位缩到 63%～95%，用户反馈入场立绘糊）。
        # 去掉用不到的附件、剩下的图块排紧，省出来的空间让纹理保持原尺寸甚至放大
        try:
            tr = trim_vs_atlas(skel, img, page_text)
            if tr:
                img, page_text = tr
        except Exception as ex:
            print(f'[一代主战者] 入场立绘贴图精简失败，用整张贴图：{ex!r}', flush=True)
    img_orig = img
    upscaled_wh = None if leader.get('static') else _nonstatic_target_wh(
        img_orig, kind, bool(bg_n), tex.m_TextureFormat, budget)
    if upscaled_wh:
        img = _upscale_nonstatic_img(img_orig, upscaled_wh)
    skel_pre = copy.deepcopy(skel) if upscaled_wh else None

    def _pack_variant(cur_env, cur_sk_obj, cur_at_obj, cur_tx_obj, cur_img, cur_skel, fmt_override=None):
        if kind == 'class' and not leader.get('static'):
            from PIL import Image as _Image
            if bg_n and cur_img.height > 6400:
                sc_h = 6144 / cur_img.height
                cur_img = cur_img.resize((max(4, round(cur_img.width * sc_h / 4) * 4), 6144), _Image.LANCZOS)
            elif not bg_n and cur_img.height > 7168:
                sc_h = 7168 / cur_img.height
                cur_img = cur_img.resize((max(4, round(cur_img.width * sc_h / 4) * 4), 7168), _Image.LANCZOS)
        if bg_n:
            cur_img, cur_page = merge_bg_page(cur_img, page_text, bgd[2], bgd[1], max_h=7808)
        else:
            cur_page = page_text
        cutin = kind == 'class' and leader.get('static') and static_cutin(cur_skel, cur_img, cur_page, wide_bg=wide_bg)
        cutin_box = cur_skel.pop('_cutin_box', None)
        if cutin:
            cur_img = cutin
        if kind == 'class' and not bg_n and not cutin:
            # 一代自己有进化背景（神殿等）时不再叠二代那个皮肤的进化特效（别人的火焰、光效和一代的背景不搭）
            fx = wb_fx_for(wb_bytes)
            if fx:
                try:
                    cur_img, cur_page, _n = graft_fx(cur_skel, fx, cur_tx_obj.image, cur_img, cur_page)
                except Exception as ex:          # 特效拼不上不影响主体
                    print(f'[一代主战者] 二代进化特效移植失败：{ex!r}', flush=True)
        if kind == 'class':
            pf = classic_pfx(leader, place, list(cur_skel.get('animations', {})), cutin_box=cutin_box)
            if pf:
                try:
                    cur_img, cur_page, _n = graft_fx(cur_skel, pf[0], pf[1], cur_img, cur_page, prefix='p1fx')
                except Exception as ex:
                    print(f'[一代主战者] 一代粒子特效移植失败：{ex!r}', flush=True)
        cur_sk_obj.m_Name = base + '.json'
        uma_reshow(cur_skel)
        uma_front(cur_skel)
        sk_bytes = dumps(cur_skel)
        cur_sk_obj.m_Script = sk_bytes
        cur_sk_obj.save()
        at_str = rename_atlas_page(cur_page, base + '.png')
        cur_at_obj.m_Script = at_str
        cur_at_obj.save()
        pma = _premultiply(cur_img)
        extra = ({'m_TextureFormat': fmt_override},) if fmt_override else ()
        _set_textures(cur_env, [(cur_tx_obj, pma, True, *extra)])
        return cur_env.file.save(packer=texfit_flags(cur_env)), sk_bytes, at_str, pma

    out, skel_bytes, atlas_str, pma_img = _pack_variant(env, d_sk, d_at, tex, img, skel)
    if upscaled_wh and budget and len(out) > budget:
        import math
        cur_scale = upscaled_wh[0] / img_orig.width
        fit_scale = cur_scale * math.sqrt((budget * 0.94) / len(out))
        retry_img = img_orig
        if fit_scale >= 1.15:
            rw = min(8192, max(4, int(round(img_orig.width * fit_scale / 4)) * 4))
            rh = min(8192, max(4, int(round(img_orig.height * fit_scale / 4)) * 4))
            if rw > img_orig.width or rh > img_orig.height:
                retry_img = _upscale_nonstatic_img(img_orig, (rw, rh))
        print(f'[一代主战者] 超分后 {len(out)} > 预算 {budget}，改用 {retry_img.size} 重试', flush=True)
        env2 = UnityPy.load(data_a)
        tas2 = [o.read() for o in env2.objects if o.type.name == 'TextAsset']
        sk2 = max((d for d in tas2 if d.m_Name == sk_name), key=lambda d: len(_script_bytes(d)))
        at2 = next(d for d in tas2 if d.m_Name == base + '.atlas')
        tx2 = next(o.read() for o in env2.objects if o.type.name == 'Texture2D' and o.read().m_Name == base)
        skel_retry = copy.deepcopy(skel_pre) if retry_img is not img_orig else skel_pre
        out, skel_bytes, atlas_str, pma_img = _pack_variant(env2, sk2, at2, tx2, retry_img, skel_retry)
        if retry_img is not img_orig and len(out) > budget:
            env3 = UnityPy.load(data_a)
            tas3 = [o.read() for o in env3.objects if o.type.name == 'TextAsset']
            sk3 = max((d for d in tas3 if d.m_Name == sk_name), key=lambda d: len(_script_bytes(d)))
            at3 = next(d for d in tas3 if d.m_Name == base + '.atlas')
            tx3 = next(o.read() for o in env3.objects if o.type.name == 'Texture2D' and o.read().m_Name == base)
            out, skel_bytes, atlas_str, pma_img = _pack_variant(env3, sk3, at3, tx3, img_orig, skel_pre)
    if leader.get('static') and tex.m_TextureFormat == 25 and budget and len(out) > budget:
        env2 = UnityPy.load(data_a)
        tas2 = [o.read() for o in env2.objects if o.type.name == 'TextAsset']
        sk2 = max((d for d in tas2 if d.m_Name == sk_name), key=lambda d: len(_script_bytes(d)))
        at2 = next(d for d in tas2 if d.m_Name == base + '.atlas')
        tx2 = next(o.read() for o in env2.objects if o.type.name == 'Texture2D' and o.read().m_Name == base)
        sk2.m_Name = base + '.json'
        sk2.m_Script = skel_bytes
        sk2.save()
        at2.m_Script = atlas_str
        at2.save()
        _set_textures(env2, [(tx2, pma_img, True, {'m_TextureFormat': 12})])
        out = env2.file.save(packer=texfit_flags(env2))
    return out


# ------------------------------------------------------------------ 赛马娘（一代 3D 主战者）待机动起来
# 一代赛马娘在战斗里是实时 3D 模型（待机时呼吸、眨眼、晃尾巴），数据包里只有三张静止立绘。
# 打包时用 3D 模型渲染待机动作一整圈（tools/build_classic_idle.py → data/classic_idle.zip，数据包不用重下），
# 战斗模型（class）里待机和表情动作改成逐帧切换渲染帧，对战入场立绘（vs）的待机也是。
# 2026-12-01 用户：「表情不要是静态画面，还有对战入场动画」。
# 2026-12-01 用户：「想办法让赛马娘主战者头像动起来」。
IDLE_SLOT = 'idle3d'
_CLASSIC_IDLE = None
_IDLE_ZIP_LOCK = threading.Lock()


IDLE_DATA_NAME = '影之诗赛马娘动画数据.zip'
EVOHI_SLOT = 'evohi'       # 进化过场的高清人物层（叠在低清整帧 evolve 上面）
EVOHI_MAX = 1.8            # 高清人物层最多用到的分辨率（像素/1024 立绘坐标；全屏显示时约这么大）
HI_PRIORITY = 1.2          # 进化人物层的画质系数比待机/表情高这么多倍


def _classic_idle_zip():
    global _CLASSIC_IDLE
    if _CLASSIC_IDLE is None:
        import sys
        # 数据文件（几十 MB）放在工具 exe 旁边：影之诗赛马娘动画数据.zip（tools/build_classic_idle.py 生成）
        here = os.path.dirname(os.path.abspath(__file__))
        cands = [os.path.join(os.path.dirname(os.path.abspath(sys.executable)), IDLE_DATA_NAME),
                 os.path.join(here, '..', IDLE_DATA_NAME),
                 os.path.join(here, 'data', 'classic_idle.zip')]
        if getattr(sys, '_MEIPASS', None):
            cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'data', 'classic_idle.zip'))
        _CLASSIC_IDLE = False
        for c in cands:
            if os.path.isfile(c):
                try:
                    _CLASSIC_IDLE = zipfile.ZipFile(c)
                    break
                except Exception:
                    pass
    return _CLASSIC_IDLE or None


# ---------------------------------------------------------------- 骨骼待机动作的「拟合退化帧」清理
# 赛马娘的 3D 模型转 Spine（开发辅助/赛马娘3D/spine_export.py）时，每根骨骼每帧要拿受它影响的顶点做一次
# 最小二乘 2D 仿射拟合；骨骼转到画面外（面外旋转）时这些点在投影上接近共线，拟合会解出 shear≈±180°、
# translate 几百像素的退化矩阵。离骨骼原点远的顶点（比如权重 100% 绑在肩骨上、局部坐标还差 500 多单位的
# 接缝顶点）会被放大成几百单位的位移，游戏里就是「主战者头像每隔一两秒闪一下棕色/红色尖刺」
# （2026-12-02 用户录屏确认：入场立绘和对局头像都会闪）。
# 处理：把待机动作里病态时间点上的关键帧删掉，让前后正常关键帧之间线性插值过去；只动待机，表情动作保持原样
# （表情动作的尖刺是同一原因，全局删键会让部件脱节，后续改导出器根治）。
SPINE_SHEAR_MAX = 30.0       # 剪切角超过这个基本就是拟合翻转（度）
SPINE_SCALE_MIN = 0.2
SPINE_SCALE_MAX = 3.5
SPINE_SCALE_RATIO = 5.0      # 两个方向缩放差得太多也是退化
SPINE_SANITIZE_ITER = 6


def _sp_keys(tl):
    """时间轴 → [(时间, 关键帧)]。3.8/4.2 的第一帧都允许不写 time（等于 0）。"""
    return [(0.0 if i == 0 else float(k.get('time', 0.0)), k) for i, k in enumerate(tl or [])]


def _sp_val(kind, k):
    if kind == 'rotate':
        return k.get('angle', k.get('value', 0.0))
    return (k.get('x', 0.0), k.get('y', 0.0))


def _sp_sample(tl, t, kind):
    ks = _sp_keys(tl)
    if not ks:
        return None
    if t <= ks[0][0]:
        return _sp_val(kind, ks[0][1])
    for (t0, k0), (t1, k1) in zip(ks, ks[1:]):
        if t0 <= t <= t1:
            f = (t - t0) / max(1e-9, t1 - t0)
            a, b = _sp_val(kind, k0), _sp_val(kind, k1)
            if kind == 'rotate':
                return a + (b - a) * f
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
    return _sp_val(kind, ks[-1][1])


def _sp_bad_at(tracks, t):
    sh = _sp_sample(tracks.get('shear'), t, 'shear')
    if sh and abs(sh[1]) > SPINE_SHEAR_MAX:
        return True
    sc = _sp_sample(tracks.get('scale'), t, 'scale')
    if sc:
        lo, hi = min(sc), max(sc)
        if lo < SPINE_SCALE_MIN or hi > SPINE_SCALE_MAX or (lo > 1e-9 and hi / lo > SPINE_SCALE_RATIO):
            return True
    return False


def _sp_unwrap_rotate(tl):
    """旋转时间轴按最短路径展开，避免删了关键帧之后插值绕一大圈。"""
    ks = _sp_keys(tl)
    if len(ks) < 2:
        return
    prev = _sp_val('rotate', ks[0][1])
    for _t, k in ks[1:]:
        cur = _sp_val('rotate', k)
        while cur - prev > 180.0:
            cur -= 360.0
        while cur - prev < -180.0:
            cur += 360.0
        prev = cur
        if 'angle' in k:
            k['angle'] = round(cur, 3)
        else:
            k['value'] = round(cur, 3)


def sanitize_spine_anims(skel, names=('idle',)):
    """清掉指定动作里「2D 仿射拟合退化」的病态关键帧（原地修改），返回删掉的关键帧数。"""
    dropped = 0
    anims = skel.get('animations') or {}
    for an in names:
        a = anims.get(an)
        if not a:
            continue
        for bn, tr in (a.get('bones') or {}).items():
            # 只清理原导出的骨骼（b0、b1…）。数据包后加的细分骨骼（2026-12-04 黄金船手臂修正）每根只管几个顶点，
            # 手指透视缩短时缩放本来就会小于 0.2、切变也大，按这个标准删关键帧反而把形状弄坏
            if not re.fullmatch(r'b\d+', bn):
                continue
            for _ in range(SPINE_SANITIZE_ITER):
                times = sorted({round(t, 4) for kind in ('rotate', 'translate', 'scale', 'shear')
                                for t, _k in _sp_keys(tr.get(kind))})
                bad = {t for t in times if _sp_bad_at(tr, t)}
                if not bad:
                    break
                for kind in ('rotate', 'translate', 'scale', 'shear'):
                    tl = tr.get(kind)
                    if not tl:
                        continue
                    keep, first = [], True
                    for i, k in enumerate(tl):
                        if first:                       # 首帧不能删（等于 0 时刻的绑定姿态）
                            first = False
                            keep.append(k)
                        elif round(_sp_keys(tl)[i][0], 4) not in bad:
                            keep.append(k)
                        else:
                            dropped += 1
                    if len(keep) != len(tl):
                        tr[kind] = keep
            _sp_unwrap_rotate(tr.get('rotate'))
    return dropped


def _mat_mul(m, n):
    """2x3 仿射矩阵相乘（Spine 的 a b c d x y 顺序）。"""
    a, b, c, d, x, y = m
    A, B, C, D, X, Y = n
    return (a * A + b * C, a * B + b * D,
            c * A + d * C, c * B + d * D,
            a * X + b * Y + x, c * X + d * Y + y)


SPINE_HEAD_CAP = 0.227      # 头/脸皮肤网格顶端这一截（占头部包围盒高度）在 3D 里被头发挡住


def trim_head_cap(skel, parts=('up30', 'up30_o'), frac=SPINE_HEAD_CAP):
    """把头部皮肤网格最上面一截三角形削掉（原地修改 4.2 骨骼 JSON），返回删掉的三角形数。

    赛马娘 3D 模型的头顶皮肤在 3D 里被头发按深度挡住；导成 2D 分层后头发是按整块绘制顺序盖的，
    发丝之间的缝里会露出一块块头顶皮肤（2026-12-02 用户：「额头这里有两块粉色的奇怪东西」）。
    这块皮肤下面本来就垫着深色头发，削掉不会留洞。切线按头部网格自身包围盒的比例算，class/vs 两种缩放都适用。"""
    bones = skel.get('bones') or []
    bidx = {b.get('name'): i for i, b in enumerate(bones)}
    cache = {}

    def wmat(name):
        if name in cache:
            return cache[name]
        b = bones[bidx[name]]
        m = _bone_mat(b)
        par = b.get('parent')
        if par in bidx:
            m = _mat_mul(wmat(par), m)
        cache[name] = m
        return m

    dropped = 0
    for sk in skel.get('skins') or []:
        atts = sk.get('attachments') or {}
        for slot in parts:
            for _an, att in (atts.get(slot) or {}).items():
                v, tris = att.get('vertices'), att.get('triangles')
                uvs = att.get('uvs') or []
                if not v or not tris:
                    continue
                pos, i = [], 0
                while i < len(v):
                    c = int(v[i])
                    wx = wy = 0.0
                    for k in range(c):
                        bi = int(v[i + 1 + 4 * k])
                        m = wmat(bones[bi].get('name')) if 0 <= bi < len(bones) else (1, 0, 0, 1, 0, 0)
                        lx, ly, w = v[i + 2 + 4 * k], v[i + 3 + 4 * k], v[i + 4 + 4 * k]
                        wx += w * (m[0] * lx + m[1] * ly + m[4])
                        wy += w * (m[2] * lx + m[3] * ly + m[5])
                    pos.append((wx, wy))
                    i += 1 + 4 * c
                ys = [q[1] for q in pos]
                cut = max(ys) - frac * (max(ys) - min(ys))
                keep = [t for t in range(len(tris) // 3)
                        if min(pos[tris[3 * t]][1], pos[tris[3 * t + 1]][1], pos[tris[3 * t + 2]][1]) <= cut]
                if len(keep) == len(tris) // 3:
                    continue
                used = sorted({q for t in keep for q in (tris[3 * t], tris[3 * t + 1], tris[3 * t + 2])})
                remap = {o: n for n, o in enumerate(used)}
                parsed, i = [], 0
                while i < len(v):
                    c = int(v[i])
                    parsed.append(list(v[i:i + 1 + 4 * c]))
                    i += 1 + 4 * c
                att['vertices'] = [x for o in used for x in parsed[o]]
                if len(uvs) == 2 * len(pos):
                    att['uvs'] = [uvs[2 * o + j] for o in used for j in (0, 1)]
                att['triangles'] = [remap[tris[3 * t + k]] for t in keep for k in range(3)]
                dropped += len(tris) // 3 - len(keep)
    return dropped


def _compact_mesh_att(att, keep_tris):
    """按保留的三角形元组列表 [(i0,i1,i2), …] 重建紧凑顶点/UV/索引，同时移除失效 edges。"""
    v = att.get('vertices') or []
    uvs = att.get('uvs') or []
    if not v or not keep_tris:
        return 0
    orig_nt = len(att.get('triangles') or []) // 3
    if len(keep_tris) == orig_nt and len(keep_tris) > 0:
        flat = [k for tri in keep_tris for k in tri]
        if flat == att.get('triangles'):
            return 0
    parsed, i = [], 0
    while i < len(v):
        c = int(v[i])
        parsed.append(list(v[i:i + 1 + 4 * c]))
        i += 1 + 4 * c
    used = sorted({q for tri in keep_tris for q in tri})
    remap = {o: n for n, o in enumerate(used)}
    att['vertices'] = [x for o in used for x in parsed[o]]
    if len(uvs) == 2 * len(parsed):
        att['uvs'] = [uvs[2 * o + j] for o in used for j in (0, 1)]
    att['triangles'] = [remap[q] for tri in keep_tris for q in tri]
    att.pop('edges', None)
    att.pop('hull', None)
    return orig_nt - len(keep_tris)


def _split_mesh_components(tris):
    """把三角形列表按共享顶点索引拆成连通分量。"""
    par = {}

    def find(x):
        while par.get(x, x) != x:
            par[x] = par.get(par[x], par[x])
            x = par[x]
        return x

    for i0, i1, i2 in tris:
        r0, r1, r2 = find(i0), find(i1), find(i2)
        if r1 != r0:
            par[r1] = r0
        if r2 != r0:
            par[r2] = r0
    comps = {}
    for tri in tris:
        comps.setdefault(find(tri[0]), []).append(tri)
    return list(comps.values())


def _eval_idle_world_pos(sk, atts, anim='idle', t=None):
    """按 setup + 动作 anim 的骨骼姿态计算每个启用槽的顶点世界坐标 (wx, wy)。
    t 为 None 时取每条时间轴的首个关键帧（原来的 idle 首帧行为）；否则取 time ≤ t 的最后一个关键帧（不插值，够判断正反面）。"""
    import math
    bones = [dict(b) for b in (sk.get('bones') or [])]
    bidx = {b.get('name'): i for i, b in enumerate(bones)}
    ab = ((sk.get('animations') or {}).get(anim) or {}).get('bones') or {}

    def key(tl):
        if t is None:
            return tl[0]
        k = tl[0]
        for x in tl:
            if x.get('time', 0.0) <= t + 1e-6:
                k = x
            else:
                break
        return k
    for bn, tl in ab.items():
        if bn not in bidx:
            continue
        b = bones[bidx[bn]]
        if tl.get('rotate'):
            k = key(tl['rotate'])
            b['rotation'] = b.get('rotation', 0.0) + k.get('angle', k.get('value', 0.0))
        if tl.get('translate'):
            k = key(tl['translate'])
            b['x'] = b.get('x', 0.0) + k.get('x', 0.0)
            b['y'] = b.get('y', 0.0) + k.get('y', 0.0)
        if tl.get('scale'):
            k = key(tl['scale'])
            b['scaleX'] = b.get('scaleX', 1.0) * k.get('x', 1.0)
            b['scaleY'] = b.get('scaleY', 1.0) * k.get('y', 1.0)
        if t is not None and tl.get('shear'):
            k = key(tl['shear'])
            b['shearX'] = b.get('shearX', 0.0) + k.get('x', 0.0)
            b['shearY'] = b.get('shearY', 0.0) + k.get('y', 0.0)

    def bmat(b):
        rot = math.radians(b.get('rotation', 0.0))
        sx, sy = b.get('scaleX', 1.0), b.get('scaleY', 1.0)
        shx, shy = math.radians(b.get('shearX', 0.0)), math.radians(b.get('shearY', 0.0))
        return (math.cos(rot + shx) * sx, -math.sin(rot + shy) * sy,
                math.sin(rot + shx) * sx, math.cos(rot + shy) * sy,
                b.get('x', 0.0), b.get('y', 0.0))

    wc = {}

    def wmat(name):
        if name not in wc:
            b = bones[bidx[name]]
            m = bmat(b)
            par = b.get('parent')
            if par in bidx:
                m = _mat_mul(wmat(par), m)
            wc[name] = m
        return wc[name]

    slot_pos, ymax_all = {}, 800.0
    for s in (sk.get('slots') or []):
        sn = s.get('name')
        an = s.get('attachment') or ''
        att = (atts.get(sn) or {}).get(an)
        if not att or not att.get('vertices') or not att.get('triangles'):
            continue
        v, pos, i = att['vertices'], [], 0
        while i < len(v):
            c = int(v[i])
            wx = wy = 0.0
            for k in range(c):
                bi = int(v[i + 1 + 4 * k])
                m = wmat(bones[bi].get('name')) if 0 <= bi < len(bones) else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                lx, ly, w = v[i + 2 + 4 * k], v[i + 3 + 4 * k], v[i + 4 + 4 * k]
                wx += w * (m[0] * lx + m[1] * ly + m[4])
                wy += w * (m[2] * lx + m[3] * ly + m[5])
            pos.append((wx, wy))
            i += 1 + 4 * c
        if pos:
            slot_pos[sn] = pos
            ymax_all = max(ymax_all, max(q[1] for q in pos))
    return slot_pos, ymax_all


# 「内衬后置」（把纯脸插槽之后、看起来盖在眼颊上的小块挪到脸后面）关掉：2026-12-04 用户反馈无声铃鹿等用表情时眼睛没了、
# 待机刘海缺一块——被挪到脸后面的正是眼睛附近的部件。曼城茶座（用户确认效果正常）从来不走这一步，
# 用户要求「复刻曼城茶座的做法到所有赛马娘」：只做背面剔除 + 前刘海挪到脸前。
UMA_BACK_LINING = True
# 大块刘海挪到脸前时，原来会把其中「看着像穿帮内衬」的一部分三角形留在脸后面 → 被脸挡住，待机时刘海缺一块
# （2026-12-04 用户：「待机状态下的刘海也没了一部分」）。关掉：整块刘海一起挪到脸前。
# 2026-12-04 撤回：下面三项（整块挪刘海、表情里固定眼部骨骼、脸插槽多留三角形）离线对照 3D 原版后发现让无声铃鹿变差
# （思考表情原版是闭眼，固定眼部后变成睁眼斜视；打招呼/称赞眼睛被压低），用户：「最开始都修好了，现在又修烂了」。
# 恢复成原来的处理，只留真正的 bug 修复。开关留着，环境变量可以临时打开做离线对比。
UMA_BANG_SPLIT = os.environ.get('UMA_BANG_SPLIT', '1') == '1'
UMA_FREEZE_EYES = os.environ.get('UMA_FREEZE_EYES', '0') == '1'
UMA_FACE_EVER_FRONT = os.environ.get('UMA_FACE_EVER_FRONT', '0') == '1'
# 刘海和后脑勺连成一大块时逐个三角形挑出刘海挪到脸前（2026-12-04 特别周额头一条皮肤色带子）
UMA_BANG_TRI = False     # 试过，特别周的刘海部件剔除后已碎成小块、颜色也对不上，没效果，先关掉


def _tl_at(tl, t, fields, angle=False):
    """3.8/4.2 JSON 时间轴在 t 的值（线性插值；只有一个关键帧或越界时取端点）。"""
    if not tl:
        return None
    ks = [(k.get('time', 0.0), k) for k in tl]
    if t <= ks[0][0]:
        k = ks[0][1]
        return [k.get(f, 0.0 if f in ('angle', 'value', 'x', 'y') else 1.0) for f in fields]
    for (t0, k0), (t1, k1) in zip(ks, ks[1:]):
        if t0 <= t <= t1:
            u = 0.0 if t1 <= t0 or k0.get('curve') == 'stepped' else (t - t0) / (t1 - t0)
            return [k0.get(f, 0.0) + (k1.get(f, 0.0) - k0.get(f, 0.0)) * u for f in fields]
    k = ks[-1][1]
    return [k.get(f, 0.0) for f in fields]


def _flat_bone_mat(b, a, t):
    """扁平骨骼（都挂在根上）在动作 a 的 t 时刻的 2×3 变换（setup 叠加时间轴）。"""
    import math
    tl = (a.get('bones') or {}).get(b['name']) or {}
    rot = b.get('rotation', 0.0)
    if tl.get('rotate'):
        k = tl['rotate'][0]
        rot += _tl_at(tl['rotate'], t, ['angle' if 'angle' in k else 'value'])[0]
    x, y = b.get('x', 0.0), b.get('y', 0.0)
    if tl.get('translate'):
        dx, dy = _tl_at(tl['translate'], t, ['x', 'y'])
        x, y = x + dx, y + dy
    sx, sy = b.get('scaleX', 1.0), b.get('scaleY', 1.0)
    if tl.get('scale'):
        ks = tl['scale']
        mx, my = _tl_at([dict(k, x=k.get('x', 1.0), y=k.get('y', 1.0)) for k in ks], t, ['x', 'y'])
        sx, sy = sx * mx, sy * my
    shx, shy = b.get('shearX', 0.0), b.get('shearY', 0.0)
    if tl.get('shear'):
        dx, dy = _tl_at(tl['shear'], t, ['x', 'y'])
        shx, shy = shx + dx, shy + dy
    r1, r2 = math.radians(rot + shx), math.radians(rot + shy)
    return (math.cos(r1) * sx, -math.sin(r2) * sy, math.sin(r1) * sx, math.cos(r2) * sy, x, y)


def _mat_inv(m):
    a, b, c, d, x, y = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(ia * x + ib * y), -(ic * x + id_ * y))


def freeze_uma_eyes(sk, fps=15.0):
    """赛马娘 3D 模型闭眼靠表情变形（眼皮盖下来 + 眼线贴图），骨骼动画表达不了：表情里眼睛被盖住、眼线又画不出来，
    脸上就只剩一块皮肤（2026-12-04 用户：无声铃鹿等用表情时眼睛没了；曼城茶座的表情本来就不闭眼，所以正常）。
    做法：找出只带动眼睛那一带的骨骼（脸插槽里主要影响脸框 45%～80% 高度的骨骼 + 整个落在这一带的小插槽的骨骼，
    不含头骨），在除待机以外的动作里改成「头骨当前变换 × 待机首帧时它相对头骨的变换」——眼睛跟着头动，保持睁眼。
    骨骼都直接挂在根上（每根每帧单独拟合），所以要按头骨换算，不能直接抄待机的数值。返回改了几根骨骼。"""
    import math
    skins = sk.get('skins') or []
    default = next((x for x in skins if x.get('name') == 'default'), None) if isinstance(skins, list) else None
    anims = sk.get('animations') or {}
    if not default or 'idle' not in anims:
        return 0
    atts = default.get('attachments') or {}
    bones = sk.get('bones') or []
    if any(b.get('parent') not in (None, bones[0].get('name')) for b in bones[1:]):
        return 0                                    # 不是扁平骨骼（不是这套导出的数据），不动

    def verts(att):
        v, i, out = att.get('vertices') or [], 0, []
        while i < len(v):
            c = int(v[i])
            out.append([(int(v[i + 1 + 4 * k]), v[i + 4 + 4 * k]) for k in range(c)])
            i += 1 + 4 * c
        return out
    slots = [x for x in sk.get('slots') or [] if x.get('attachment') and not x['name'].endswith('_o')
             and (atts.get(x['name']) or {}).get(x['attachment'])]
    if not slots:
        return 0

    def att_of(x):
        return atts[x['name']][x['attachment']]
    face = max(slots, key=lambda x: (min(att_of(x).get('uvs', [1])[0::2] or [1]) < 0.15) * len(att_of(x).get('triangles') or []))
    fatt = att_of(face)
    if len(fatt.get('triangles') or []) < 900 * 3:
        return 0
    wp = _eval_idle_world_pos(sk, atts)[0]
    fpos = wp.get(face['name'])
    fv = verts(fatt)
    if not fpos or len(fpos) != len(fv):
        return 0
    tot, inband = {}, {}
    for vw in fv:
        for b, x in vw:
            tot[b] = tot.get(b, 0.0) + x
    head = max(tot, key=tot.get)
    ys = [p[1] for p in fpos]
    xs = [p[0] for p in fpos]
    y0, y1 = min(ys) + 0.45 * (max(ys) - min(ys)), min(ys) + 0.80 * (max(ys) - min(ys))
    for vw, p in zip(fv, fpos):
        if y0 <= p[1] <= y1:
            for b, x in vw:
                inband[b] = inband.get(b, 0.0) + x
    chosen = {b for b, x in inband.items() if b != head and x > 0.8 * tot[b] and tot[b] > 0.5}
    for x in slots:
        if x is face or len(att_of(x).get('triangles') or []) > 1800:
            continue
        ps = wp.get(x['name'])
        if not ps:
            continue
        inside = sum(1 for p in ps if y0 - 5 <= p[1] <= y1 + 5 and min(xs) <= p[0] <= max(xs)) / len(ps)
        if inside > 0.95:
            for vw in verts(att_of(x)):
                for b, _w in vw:
                    if b != head:
                        chosen.add(b)
    if not chosen:
        return 0
    hb = bones[head]
    idle = anims['idle']
    mh0_inv = _mat_inv(_flat_bone_mat(hb, idle, 0.0))
    if mh0_inv is None:
        return 0
    rel = {b: _mat_mul(mh0_inv, _flat_bone_mat(bones[b], idle, 0.0)) for b in chosen}
    for an, a in anims.items():
        if an == 'idle':
            continue
        dur = max([k.get('time', 0.0) for tl in (a.get('bones') or {}).values() for kk in tl.values() for k in kk] or [0.0])
        n = max(1, int(round(dur * fps)))
        times = [round(dur * j / n, 4) for j in range(n + 1)]
        mh = [_flat_bone_mat(hb, a, t) for t in times]
        abones = a.setdefault('bones', {})
        for b in chosen:
            bd = bones[b]
            rk, tk, sk_, shk = [], [], [], []
            prev = None
            for t, m in zip(times, mh):
                aa, bb, cc, dd, x, y = _mat_mul(m, rel[b])
                sx, sy = math.hypot(aa, cc), math.hypot(bb, dd)
                r = math.degrees(math.atan2(cc, aa))
                shy = (math.degrees(math.atan2(-bb, dd)) - r + 180.0) % 360.0 - 180.0
                ang = r - bd.get('rotation', 0.0)
                if prev is not None:
                    ang = prev + ((ang - prev + 180.0) % 360.0 - 180.0)
                prev = ang
                rk.append({'time': t, 'angle': round(ang, 3)})
                tk.append({'time': t, 'x': round(x - bd.get('x', 0.0), 3), 'y': round(y - bd.get('y', 0.0), 3)})
                sk_.append({'time': t, 'x': round(sx / (bd.get('scaleX', 1.0) or 1.0), 5), 'y': round(sy / (bd.get('scaleY', 1.0) or 1.0), 5)})
                shk.append({'time': t, 'x': round(-bd.get('shearX', 0.0), 3), 'y': round(shy - bd.get('shearY', 0.0), 3)})
            abones[bd['name']] = {'rotate': rk, 'translate': tk, 'scale': sk_, 'shear': shk}
    return len(chosen)


def clean_uma_spine(sk, page_img, ref_img, meta):
    """修正赛马娘 3D→2D Spine 网格的双面背面穿帮、前发被脸遮挡以及纯脸槽后方遮眼内衬。

    1. 背面剔除：同时导出正背面的网格仅保留前向三角（wa < 0），小单面高光片 (<=40) 保留。
    2. 前发前置：把本应在脸槽前显示、却错排在 face_idx 之前的前发组件与大型刘海组件移至 face_idx 之后
       （大组件下端若有严重穿帮且位于眉眼区内的内衬三角仍留在原层）。
    3. 内衬后置：对纯脸分槽（max(u) < 0.55，如 3601 p37）之后错盖在眼颊上的小块内衬组件移至 face_idx 之前。"""
    import numpy as np
    skins = sk.get('skins') or []
    default_skin = next((x for x in skins if x.get('name') == 'default'), None) if isinstance(skins, list) else None
    if not default_skin or not page_img or not ref_img or not meta or 'rect' not in meta:
        return 0
    atts = default_skin.get('attachments') or {}
    slots = sk.get('slots') or []
    # 数据包里已按 3D 深度分好层的（脸前的刘海拆成 *_zf、眉毛拆成 *_zm，见开发辅助 face_fix.py）：
    # 不再按参考帧颜色猜刘海、挪内衬（2、3 步），那两步会把侧面头发误挪到脸前（特别周左眼旁的深色楔形）
    layered = any(re.search(r'_z[fm](_o)?$', s.get('name') or '') for s in slots)
    slot_pos, ymax_all = _eval_idle_world_pos(sk, atts)

    head_cutoff = ymax_all - 300.0
    face_idx, face_box, face_is_pure, best_nt = None, None, False, 0
    for idx, s in enumerate(slots):
        sn = s.get('name') or ''
        pos = slot_pos.get(sn)
        att = (atts.get(sn) or {}).get(s.get('attachment') or '')
        if not pos or not att or sn.endswith('_o'):
            continue
        uvs = att.get('uvs') or []
        if not uvs:
            continue
        us, vs = uvs[0::2], uvs[1::2]
        ys = [q[1] for q in pos]
        xs = [q[0] for q in pos]
        nt = len(att.get('triangles') or []) // 3
        if nt >= 900 and max(ys) > head_cutoff and min(us) < 0.15 and max(vs) > 0.70 and nt > best_nt:
            best_nt = nt
            face_idx = idx
            face_box = (min(xs), max(xs), min(ys), max(ys))
            face_is_pure = max(us) < 0.55

    rx0, ry0, rx1, ry1 = meta['rect']
    rw, rh = ref_img.size
    ref = np.array(ref_img.convert('RGBA'), dtype=np.float32)
    pw, ph = page_img.size
    page_np = np.array(page_img.convert('RGBA'), dtype=np.uint8)

    def ref_match_dist(cx, cy, samp, cr, cg, cb):
        fx = int(round((512.0 + cx - rx0) / max(rx1 - rx0, 1e-6) * (rw - 1)))
        fy = int(round((1024.0 - cy - ry0) / max(ry1 - ry0, 1e-6) * (rh - 1)))
        if not (0 <= fx < rw and 0 <= fy < rh):
            return 0.0
        nb = ref[max(0, fy - 3):min(rh, fy + 4), max(0, fx - 3):min(rw, fx + 4)]
        if np.max(nb[..., 3]) < 20:
            return 999.0
        sc = np.array([samp[0] * cr, samp[1] * cg, samp[2] * cb], dtype=np.float32)
        return float(np.min(np.sum(np.abs(nb[..., :3] - sc[None, None, :]), axis=-1)))

    fx0, fx1, fy0, fy1 = face_box if face_box else (0.0, 0.0, 0.0, 0.0)
    forehead_y = fy0 + 0.55 * (fy1 - fy0)
    # 脸只有一层（不是双面网格），闭眼时上眼皮翻到正面、待机时是折起来的背面：只看待机首帧会把闭眼的眼皮和眼线剔掉
    # （2026-12-04 用户：无声铃鹿用「思考」等表情时眼睛没了）。脸插槽在任何动作的任何采样帧里朝正面过的三角形都保留。
    face_ever_front = {}
    if face_idx is not None and UMA_FACE_EVER_FRONT:
        fsn = slots[face_idx].get('name')
        fatt = (atts.get(fsn) or {}).get(slots[face_idx].get('attachment') or '')
        if fatt:
            ft = fatt['triangles']
            ever = set()
            for an_, a_ in (sk.get('animations') or {}).items():
                dur = max([k.get('time', 0.0) for tl in (a_.get('bones') or {}).values() for kk in tl.values() for k in kk] or [0.0])
                for j in range(12):
                    ps = _eval_idle_world_pos(sk, atts, an_, dur * j / 11)[0].get(fsn)
                    if not ps:
                        continue
                    for q in range(len(ft) // 3):
                        a0, a1, a2 = ps[ft[3 * q]], ps[ft[3 * q + 1]], ps[ft[3 * q + 2]]
                        if (a1[0] - a0[0]) * (a2[1] - a0[1]) - (a1[1] - a0[1]) * (a2[0] - a0[0]) < -0.5:
                            ever.add(q)
            face_ever_front[fsn] = ever
    culled = 0
    reordered = 0
    existing_names = {s.get('name') for s in slots}
    face_slot_name = slots[face_idx].get('name') if face_idx is not None else None
    new_slots, back_slots, front_slots = [], [], []

    for idx, s in enumerate(slots):
        sn = s.get('name') or ''
        an = s.get('attachment') or ''
        pos = slot_pos.get(sn)
        att = (atts.get(sn) or {}).get(an)
        if not pos or not att or s.get('umaDyn'):
            # umaDyn：数据包里已按 3D 逐帧算好「哪些三角形朝前、按什么顺序画」的插槽（动作里切换附件），
            # 不能再按待机首帧静态剔除（2026-12-04 黄金船：表情里手翻转后一半的面被剔错，手碎成一片片）
            new_slots.append(s)
            continue
        tris = att['triangles']
        uvs = att['uvs']
        col_hex = (s.get('color') or 'ffffffff').ljust(8, 'f')
        cr, cg, cb = [int(col_hex[j:j + 2], 16) / 255.0 for j in (0, 2, 4)]

        neg_tris, pos_cnt = [], 0
        ever = face_ever_front.get(sn, set()) if idx == face_idx else set()
        for t in range(len(tris) // 3):
            i0, i1, i2 = tris[3 * t], tris[3 * t + 1], tris[3 * t + 2]
            wa = (pos[i1][0] - pos[i0][0]) * (pos[i2][1] - pos[i0][1]) - (pos[i1][1] - pos[i0][1]) * (pos[i2][0] - pos[i0][0])
            if wa < 0 or t in ever:
                neg_tris.append((i0, i1, i2))
            else:
                pos_cnt += 1
        if neg_tris:
            kept = neg_tris
        elif pos_cnt <= 40:
            kept = [(tris[3 * t], tris[3 * t + 1], tris[3 * t + 2]) for t in range(len(tris) // 3)]
        else:
            culled += len(tris) // 3
            atts[sn].pop(an, None)
            continue

        stay_tris = kept
        # A) idx < face_idx：提升本应在脸上方的前发与大型刘海组件至 face_idx 之后
        if face_idx is not None and idx < face_idx and not sn.endswith('_o') and not layered:
            stay_tris, lift_tris = [], []
            for c_tris in _split_mesh_components(kept):
                cxs = [pos[tri[k]][0] for tri in c_tris for k in range(3)]
                cys = [pos[tri[k]][1] for tri in c_tris for k in range(3)]
                overlap_face = (min(cxs) < fx1 - 2 and max(cxs) > fx0 + 2
                                and max(cys) > fy0 + 0.35 * (fy1 - fy0) and min(cys) < fy1 + 20)
                if overlap_face:
                    match = tot = fh_match = fh_tot = 0
                    tri_dists = []
                    for i0, i1, i2 in c_tris:
                        cx = (pos[i0][0] + pos[i1][0] + pos[i2][0]) / 3.0
                        cy = (pos[i0][1] + pos[i1][1] + pos[i2][1]) / 3.0
                        if not (fx0 - 5 <= cx <= fx1 + 5 and fy0 <= cy <= fy1 + 30):
                            tri_dists.append((cy, 0.0, False))
                            continue
                        cu = (uvs[2 * i0] + uvs[2 * i1] + uvs[2 * i2]) / 3.0
                        cv = (uvs[2 * i0 + 1] + uvs[2 * i1 + 1] + uvs[2 * i2 + 1]) / 3.0
                        samp = page_np[min(ph - 1, max(0, int(cv * (ph - 1)))), min(pw - 1, max(0, int(cu * (pw - 1))))]
                        if samp[3] < 40:
                            tri_dists.append((cy, 0.0, False))
                            continue
                        d = ref_match_dist(cx, cy, samp, cr, cg, cb)
                        tri_dists.append((cy, d, True))
                        if fx0 <= cx <= fx1 and fy0 <= cy <= fy1:
                            tot += 1
                            if d <= 45.0:
                                match += 1
                        if fx0 - 5 <= cx <= fx1 + 5 and forehead_y <= cy <= fy1 + 30:
                            fh_tot += 1
                            if d <= 55.0:
                                fh_match += 1
                    is_v10 = tot >= 5 and match / tot >= 0.72
                    is_big = len(c_tris) >= 120 and fh_tot >= 15 and fh_match / fh_tot >= 0.62
                    if is_v10 or is_big:
                        for tri, (cy, d, valid_s) in zip(c_tris, tri_dists):
                            if UMA_BANG_SPLIT and is_big and not is_v10 and valid_s and cy < fy0 + 0.56 * (fy1 - fy0) and d > 80.0:
                                stay_tris.append(tri)
                            else:
                                lift_tris.append(tri)
                        continue
                    if UMA_BANG_TRI and len(c_tris) >= 120:
                        # 刘海和后脑勺头发连成一大块（特别周：都挂在头骨上，整块按平均深度排在脸后面，额头皮肤盖住刘海）：
                        # 整块不能挪（后脑勺会盖住脸），逐个三角形看——在脸框眼睛以上的部分，颜色和 3D 原版画面同位置一致
                        # （说明原版这里看得到头发，就是刘海）的挪到脸前，其余留在后面
                        for tri, (cy, d, valid_s) in zip(c_tris, tri_dists):
                            if valid_s and cy >= fy0 + 0.45 * (fy1 - fy0) and d <= 35.0:
                                lift_tris.append(tri)
                            else:
                                stay_tris.append(tri)
                        continue
                stay_tris.extend(c_tris)
            if lift_tris:
                reordered += 1
                new_sn = f'{sn}__f'
                while new_sn in existing_names:
                    new_sn += '_'
                existing_names.add(new_sn)
                new_att = copy.deepcopy(att)
                _compact_mesh_att(new_att, lift_tris)
                atts[new_sn] = {new_sn: new_att}
                front_slots.append(dict(s, name=new_sn, attachment=new_sn))

        # B) idx > face_idx：仅在分离纯脸槽（face_is_pure）中把误排眼颊前的内衬小块退到 face 之前
        elif UMA_BACK_LINING and face_idx is not None and face_is_pure and idx > face_idx and face_box and not layered:
            stay_tris, hidden_tris = [], []
            for c_tris in _split_mesh_components(kept):
                cxs = [pos[tri[k]][0] for tri in c_tris for k in range(3)]
                cys = [pos[tri[k]][1] for tri in c_tris for k in range(3)]
                in_face_overlap = (len(c_tris) <= 65 and min(cxs) < fx1 - 5 and max(cxs) > fx0 + 5
                                   and min(cys) < fy0 + 0.72 * (fy1 - fy0) and max(cys) > fy0)
                if in_face_overlap:
                    mism = tot = 0
                    for i0, i1, i2 in c_tris:
                        cx = (pos[i0][0] + pos[i1][0] + pos[i2][0]) / 3.0
                        cy = (pos[i0][1] + pos[i1][1] + pos[i2][1]) / 3.0
                        cu = (uvs[2 * i0] + uvs[2 * i1] + uvs[2 * i2]) / 3.0
                        cv = (uvs[2 * i0 + 1] + uvs[2 * i1 + 1] + uvs[2 * i2 + 1]) / 3.0
                        samp = page_np[min(ph - 1, max(0, int(cv * (ph - 1)))), min(pw - 1, max(0, int(cu * (pw - 1))))]
                        if samp[3] < 40:
                            continue
                        tot += 1
                        if ref_match_dist(cx, cy, samp, cr, cg, cb) > 75.0:
                            mism += 1
                    if tot >= 1 and mism / tot >= 0.45:
                        hidden_tris.extend(c_tris)
                        continue
                stay_tris.extend(c_tris)
            if hidden_tris and not sn.endswith('_o'):
                reordered += 1
                new_sn = f'{sn}__b'
                while new_sn in existing_names:
                    new_sn += '_'
                existing_names.add(new_sn)
                new_att = copy.deepcopy(att)
                _compact_mesh_att(new_att, hidden_tris)
                atts[new_sn] = {new_sn: new_att}
                back_slots.append(dict(s, name=new_sn, attachment=new_sn))

        if stay_tris:
            culled += _compact_mesh_att(att, stay_tris)
            new_slots.append(s)
        else:
            culled += len(tris) // 3
            atts[sn].pop(an, None)

    if back_slots or front_slots:
        fi = next((i for i, x in enumerate(new_slots) if x.get('name') == face_slot_name), None)
        if fi is not None:
            b_anchor = fi - 1 if fi > 0 and (new_slots[fi - 1].get('name') or '') == f'{face_slot_name}_o' else fi
            new_slots = new_slots[:b_anchor] + back_slots + new_slots[b_anchor:fi + 1] + front_slots + new_slots[fi + 1:]
        else:
            new_slots = back_slots + new_slots + front_slots
    sk['slots'] = new_slots
    # 整条插槽被剔掉时，皮肤里那一项（哪怕只剩空字典）也要删：Spine 读骨骼时皮肤里出现不存在的插槽会直接报错
    # 「Couldn't find slot … for skin default」，整个骨骼加载失败——对战入场立绘不显示、战斗里变成洋红色块
    # （2026-12-04 用户：除了曼城茶座，其它赛马娘都这样；3601 的 p23_o、p0、p4 被整条剔除）。
    keep = {x.get('name') for x in new_slots}
    for sn in [k for k in atts if k not in keep]:
        del atts[sn]
    return culled + reordered


def classic_idle(leader, pack=None):
    """这位赛马娘的 3D 渲染帧：(meta, [待机帧 PIL…], {动作: [表情帧 PIL…]}) 或 None。
    优先读取已整合在 .svpack 内 `idle/{id}/` 下的数据；不存在时回退读取外置 `影之诗赛马娘动画数据.zip`。"""
    from PIL import Image
    k = str(leader.get('id'))
    if pack is not None and pack.has(f'idle/{k}/meta.json'):
        prefix = f'idle/{k}/'
        read_bytes = pack.read
    else:
        z = _classic_idle_zip()
        if not z:
            return None
        prefix = f'{k}/'
        def read_bytes(name):
            with _IDLE_ZIP_LOCK:
                return z.read(name)
    try:
        meta = json.loads(read_bytes(f'{prefix}meta.json').decode('utf-8'))
        frames = [Image.open(io.BytesIO(read_bytes(f'{prefix}{i:03d}.webp'))).convert('RGBA') for i in range(meta['frames'])]
        emotes = {c: [Image.open(io.BytesIO(read_bytes(f'{prefix}e/{c}/{i:03d}.webp'))).convert('RGBA') for i in range(e['frames'])]
                  for c, e in (meta.get('emotes') or {}).items()}
        eh = meta.get('evo_hi') or {}
        hi = [Image.open(io.BytesIO(read_bytes(f'{prefix}x/{i:03d}.webp'))).convert('RGBA') for i in range(eh.get('frames', 0))]
        eb = meta.get('evo_bg') or {}
        if eb:
            meta['_evo_bg'] = [Image.open(io.BytesIO(read_bytes(f'{prefix}eb/{i:03d}.webp'))).convert('RGBA') for i in range(eb.get('frames', 0))]
    except KeyError:
        return None
    sp = None
    if meta.get('spine'):
        try:
            sp = (json.loads(read_bytes(f'{prefix}s/skel.json').decode('utf-8')),
                  Image.open(io.BytesIO(read_bytes(f'{prefix}s/page.webp'))).convert('RGBA'))
        except KeyError:
            sp = None
    if sp:
        n = sanitize_spine_anims(sp[0])
        if n:
            print(f'[一代主战者] 骨骼待机动作清理拟合退化的关键帧 {n} 个', flush=True)
        ne = freeze_uma_eyes(sp[0]) if UMA_FREEZE_EYES else 0
        if ne:
            print(f'[一代主战者] 赛马娘表情里眼部骨骼保持睁眼姿势 {ne} 根', flush=True)
        nc = clean_uma_spine(sp[0], sp[1], frames[0], meta)
        if nc:
            print(f'[一代主战者] 赛马娘骨骼背面剔除与前后层重排处理 {nc} 项', flush=True)
    return (meta, frames, emotes, hi, sp) if frames else None


def static_idle(sv1, leader, img, atlas_text, kind='class', budget=None, pack=None):
    """3D 渲染帧排进贴图（_repack_static）、加进一代骨骼（3.8 dict，原地修改）。新插槽 IDLE_SLOT 放在 body 上面：
    一代 idle 动作改成逐帧切换待机帧（body 不显示）；战斗模型（class）里有渲染帧的表情动作（greet、damage……）也换成逐帧
    切换（只有战斗里看得到的上半身）；其余动作把 IDLE_SLOT 关掉、照旧用官方立绘。
    对战立绘（vs）用不到进化过场，进化帧直接去掉（vs 包更小，腾出地方放待机帧）。返回 (新贴图, 新图集文本) 或 None。"""
    got = classic_idle(leader, pack=pack)
    if not got:
        return None
    meta, frames, emotes, hi, sp = got
    if kind != 'class':
        emotes, hi = {}, []
    if sp:
        # 骨骼动画版（二代主战者的做法：3D 模型转成 Spine 网格 + 骨骼，uma3d/spine_export.py）：待机和表情都用它，
        # 不再用逐帧图（2026-12-02 用户：「把赛马娘主战用二代的办法做」）
        frames, emotes = [], {}
    skins = sv1.get('skins') or []
    if isinstance(skins, dict):
        return None
    default = next((s for s in skins if s.get('name') == 'default'), None)
    atts = (default or {}).get('attachments') or {}
    body = atts.get('body', {}).get('body')
    if not body or 'idle' not in sv1.get('animations', {}):
        return None
    bx0, by0, bx1, by1 = meta['box']
    w, h = bx1 - bx0, by1 - by0
    if abs(body.get('width', 0) - w) > 1 or abs(body.get('height', 0) - h) > 1:
        return None                              # 数据包和渲染数据不是同一批做的，位置对不上就不用
    idle_rect = list(meta['rect'])
    view = meta.get('view')
    if frames and kind == 'class' and view and idle_rect[1] < view < idle_rect[3] - 8:
        # 战斗里只看得到上半身（屏幕下沿以下看不见）：待机帧也只留这一段，底边淡出，省下贴图给表情帧
        frames, idle_rect = _crop_view(frames, idle_rect, view)
    names = [f'{IDLE_SLOT}_{i:03d}' for i in range(len(frames))]
    evo_bg = meta.get('_evo_bg') if kind == 'class' else None
    drop_evolve = kind != 'class'
    # 画质按目标包大小分配：已恢复 1 级 mip，不再扣减 MIP_COST
    cap = (budget or DEFAULT_BUDGET) * PX_PER_BYTE.get(kind, 4.4)
    regs = _atlas_regions(img, atlas_text) or []
    a0 = sum(w_ * h_ for n_, w_, h_ in regs if not n_.startswith('evolve_'))
    aev = 0 if (drop_evolve or evo_bg) else sum(w_ * h_ for n_, w_, h_ in regs if n_.startswith('evolve_'))
    aeb = sum(fr.width * fr.height for fr in evo_bg) if evo_bg else 0.0
    idle_max = 1.0 if kind == 'class' else 2.0          # 对战入场立绘放大约 2 倍显示
    s_idle = frames[0].width / (idle_rect[2] - idle_rect[0]) if frames else 1.0
    t_idle = min(s_idle, idle_max)
    if emotes:
        # 表情动作每秒 15 帧降到 10 帧（每 3 帧去 1 帧），省下的地方给分辨率（2026-12-02 用户：「还是很糊」）
        meta = dict(meta, emotes={c: dict(e) for c, e in meta['emotes'].items()})
        for c in list(emotes):
            fs, e = emotes[c], meta['emotes'][c]
            n_ = len(fs)
            kept = [i for i in range(n_) if i % 3 != 2 or i == n_ - 1]
            newi, j = [], 0
            for i in range(n_):
                while j + 1 < len(kept) and kept[j + 1] <= i:
                    j += 1
                newi.append(j)
            emotes[c] = [fs[i] for i in kept]
            e['keys'] = [newi[i] for i in e['keys']]
            e['frames'] = len(kept)
    groups = [(frames, t_idle / s_idle)] if frames else []
    for c, fs in emotes.items():
        r = meta['emotes'][c]['rect']
        s_e = fs[0].width / (r[2] - r[0])
        groups.append((fs, min(s_e, 1.0) / s_e))
    k_hi = 0.0
    hi_map = (meta.get('evo_hi') or {}).get('keys')
    has_tight_rects = bool((meta.get('evo_hi') or {}).get('rects'))
    if hi:
        if sp and len(hi) > 12 and not has_tight_rects:
            # 非逐帧紧致裁边时，把 47 帧抽帧保留 11 帧关键帧省体积
            n_hi = len(hi)
            kept_hi = [i for i in range(n_hi) if i % 5 == 0 or i == n_hi - 1]
            hi_map, j_hi = [], 0
            for i in range(n_hi):
                while j_hi + 1 < len(kept_hi) and kept_hi[j_hi + 1] <= i:
                    j_hi += 1
                hi_map.append(j_hi)
            hi = [hi[i] for i in kept_hi]
        rh = meta['evo_hi']['rect']
        s_h = hi[0].width / (rh[2] - rh[0])
        k_hi = min(s_h, EVOHI_MAX * (0.94 if sp else 1.0)) / s_h
        aev *= 0.36                              # 有高清人物层时，低清整帧只剩模糊的背景，最多 0.6 倍
    aoth = aev + aeb + sum(len(fs) * fs[0].width * fs[0].height * k * k for fs, k in groups)
    ahi = (sum(fr.width * fr.height for fr in hi) * k_hi * k_hi) if hi else 0.0
    room = max(cap - a0 - (750000 if evo_bg else 0), 1.0)
    k_sp = 1.0
    if sp:
        # 骨骼动画的图集是待机和表情的全部画面，最优先：有其它帧竞争时最多占 70%，独占（如 vs）时允许吃到 98%
        a_sp = sp[1].width * sp[1].height
        sp_share = 0.70 if (hi or frames or emotes) else 0.98
        k_sp = max(0.5, min(1.0, (room * sp_share / a_sp) ** 0.5))
        room = max(room - a_sp * k_sp * k_sp, 1.0)
    f = max(0.3, min(1.0, (room / max(aoth + ahi, 1.0)) ** 0.5))
    # 进化过场的高清人物层全屏显示，最需要清楚：画质系数比其它的高 HI_PRIORITY 倍（到 1 为止），严格受 room 上限约束不挤爆 BC7
    fe = min(1.0, f * HI_PRIORITY) if hi else f
    if hi:
        eb_budget = aeb if evo_bg else 0.0
        fe = min(fe, (max(room - eb_budget - aev * 0.36, 1.0) / max(ahi, 1.0)) ** 0.5)
        fe = max(0.3, min(1.0, fe))
        f = max(0.3, min(1.0, (max(room - ahi * fe * fe, 1.0) / max(aoth, 1.0)) ** 0.5))
    while True:
        tiles = [(nm, _scaled(fr, groups[0][1] * f)) for nm, fr in zip(names, frames)]
        if sp:
            tiles.append(('uma_all', _scaled(sp[1], k_sp)))   # 骨骼动画的贴图（网格的贴图坐标相对区域，缩放不影响）
        for (c, fs), (_fs, k) in zip(emotes.items(), groups[1:]):
            tiles += [(f'emo_{c}_{i:03d}', _scaled(fr, k * f)) for i, fr in enumerate(fs)]
        if evo_bg:
            tiles += [(f'evolve_{i:03d}', fr) for i, fr in enumerate(evo_bg)]
        tiles += [(f'{EVOHI_SLOT}_{i:03d}', _scaled(fr, k_hi * fe, sharpen=True)) for i, fr in enumerate(hi)]
        keep = max(0.4, min(0.6, f)) if hi else max(0.5, min(1.0, f))
        area = a0 + (aev / (0.36 if hi else 1.0)) * keep * keep + sum(t.width * t.height for _n, t in tiles)
        width = 16384 if area * 1.1 > 8192 * 15000 else 8192 if area * 1.1 > 4096 * 15000 else None
        packed = _repack_static(img, atlas_text, tiles, drop_evolve or bool(evo_bg), keep, width)
        if packed is None:
            return None
        canvas, text = packed
        if canvas.height <= 16384 or (f <= 0.3 and fe <= 0.3):
            break
        f, fe, k_sp = max(0.3, f * 0.85), max(0.3, fe * 0.85), max(0.5, k_sp * 0.9)    # 贴图边长超过 16384（显卡上限）再缩
    print(f'[一代主战者] {kind} 渲染帧画质 {f:.2f}，进化人物层 {fe:.2f}，骨骼动画贴图 {k_sp:.2f}（目标包 {(budget or 0) >> 10} KB，'
          f'贴图 {canvas.width}×{canvas.height}）', flush=True)
    if evo_bg:
        sv1['_wide_cutin'] = True
    if drop_evolve:
        atts.pop('evolve', None)
        sv1['slots'] = [s for s in sv1.get('slots', []) if s.get('name') != 'evolve']
        for a in sv1['animations'].values():
            (a.get('slots') or {}).pop('evolve', None)

    def place(rect):
        # 帧画面中心换到骨骼坐标（官方立绘裁切框左上角 = 骨骼 (-w/2, h)，y 向上）
        rx0, ry0, rx1, ry1 = rect
        return {'x': round((rx0 + rx1) / 2 - bx0 - w / 2, 2), 'y': round(h - ((ry0 + ry1) / 2 - by0), 2),
                'width': rx1 - rx0, 'height': ry1 - ry0}
    slots = sv1.setdefault('slots', [])
    bi = next((i for i, s in enumerate(slots) if s.get('name') == 'body'), len(slots) - 1)
    if sp:
        _merge_spine(sv1, sp[0], bx0, by0, w, h)
        slots = sv1['slots']
    slots.insert(bi + 1, {'name': IDLE_SLOT, 'bone': 'root'})
    mine = {nm: place(idle_rect) for nm in names}
    for c in emotes:
        e = meta['emotes'][c]
        mine.update({f'emo_{c}_{i:03d}': place(e['rect']) for i in range(e['frames'])})
    default.setdefault('attachments', {})[IDLE_SLOT] = mine
    ev0 = (atts.get('evolve') or {}).get('evolve_000')
    if hi and ev0:
        # 进化过场的高清人物层：和进化整帧一一对应（支持逐帧紧致 rects）
        rects_hi = (meta.get('evo_hi') or {}).get('rects')
        rh0 = meta['evo_hi']['rect']
        ex, ey, ew = ev0['x'], ev0['y'], ev0.get('width', 1024)
        kk = ew / 1024.0
        def _hi_att(idx):
            rh = rects_hi[idx] if rects_hi and idx < len(rects_hi) else rh0
            return {'x': round(ex + ((rh[0] + rh[2]) / 2 - 512) * kk, 2),
                    'y': round(ey - ((rh[1] + rh[3]) / 2 - 512) * kk, 2),
                    'width': round((rh[2] - rh[0]) * kk, 2),
                    'height': round((rh[3] - rh[1]) * kk, 2)}
        default['attachments'][EVOHI_SLOT] = {f'{EVOHI_SLOT}_{i:03d}': _hi_att(i) for i in range(len(hi))}
        ei = next((i for i, s_ in enumerate(slots) if s_.get('name') == 'evolve'), len(slots) - 1)
        slots.insert(ei + 1, {'name': EVOHI_SLOT, 'bone': 'root'})
    anims = sv1['animations']
    for a in anims.values():
        a.setdefault('slots', {})[IDLE_SLOT] = {'attachment': [{'time': 0, 'name': None}]}
        if hi and ev0:
            ev = (a['slots'].get('evolve') or {}).get('attachment')
            if ev:
                ks_ev, last_ev = [], object()
                for k_ in ev:
                    nm_k = k_.get('name')
                    if nm_k and hi_map is not None:
                        try:
                            nm_new = f'{EVOHI_SLOT}_{hi_map[int(nm_k.rsplit("_", 1)[-1])]:03d}'
                        except (ValueError, IndexError):
                            nm_new = EVOHI_SLOT + nm_k[len('evolve'):]
                    else:
                        nm_new = (EVOHI_SLOT + nm_k[len('evolve'):]) if nm_k else None
                    if nm_new != last_ev:
                        ks_ev.append({'time': k_['time'], 'name': nm_new})
                        last_ev = nm_new
                a['slots'][EVOHI_SLOT] = {'attachment': ks_ev}
            else:
                a['slots'][EVOHI_SLOT] = {'attachment': [{'time': 0, 'name': None}]}
    fps = float(meta['fps'])
    n = len(frames)
    if n:
        keys = [{'time': round(i / fps, 4), 'name': names[i]} for i in range(n)]
        keys.append({'time': round(n / fps, 4), 'name': names[0]})     # 动作长度正好一圈，循环接得上
        anims['idle'] = {'slots': {'body': {'attachment': [{'time': 0, 'name': None}]}, IDLE_SLOT: {'attachment': keys}}}
    for c in emotes:
        e = meta['emotes'][c]
        efps = float(e['fps'])
        ks, last = [], None
        for t, i in enumerate(e['keys']):
            if i != last:                       # 停住不动的那几帧只记一次
                ks.append({'time': round(t / efps, 4), 'name': f'emo_{c}_{i:03d}'})
                last = i
        end = round((len(e['keys']) - 1) / efps, 4)
        if ks[-1]['time'] < end:
            ks.append({'time': end, 'name': ks[-1]['name']})       # 动作长度 = 一代原动作长度
        anims[c] = {'slots': {'body': {'attachment': [{'time': 0, 'name': None}]}, IDLE_SLOT: {'attachment': ks}}}
    return canvas, text


UMA_RESHOW = 0.25       # 进化等「赛马娘缩成 0」的动作，结尾这么多秒里把赛马娘淡入回来


def _anim_end(a):
    """4.2 JSON 动作的时长（所有关键帧里最大的 time）。"""
    t = 0.0

    def walk(x):
        nonlocal t
        if isinstance(x, dict):
            if isinstance(x.get('time'), (int, float)):
                t = max(t, float(x['time']))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(a)
    return t


def _draw_decode(setup, offsets):
    """Spine drawOrder 偏移 → 这一帧的完整插槽顺序（照 Spine 运行库）。"""
    n = len(setup)
    pos = {s: i for i, s in enumerate(setup)}
    order = [-1] * n
    unchanged = []
    orig = 0
    for e in sorted(offsets, key=lambda e: pos[e['slot']]):
        si = pos[e['slot']]
        while orig != si:
            unchanged.append(orig)
            orig += 1
        order[orig + e['offset']] = orig
        orig += 1
    while orig < n:
        unchanged.append(orig)
        orig += 1
    ui = len(unchanged)
    for i in range(n - 1, -1, -1):
        if order[i] == -1:
            ui -= 1
            order[i] = unchanged[ui]
    return [setup[i] for i in order]


def _draw_encode(setup, order):
    """完整插槽顺序 → Spine drawOrder 偏移（先试只写变了位置的，解不回来就全写）。"""
    pos = {s: i for i, s in enumerate(setup)}
    offs = [{'slot': s, 'offset': i - pos[s]} for i, s in enumerate(order)]
    offs.sort(key=lambda e: pos[e['slot']])
    short = [e for e in offs if e['offset']]
    if _draw_decode(setup, short) == order:
        return short
    return offs


def uma_front(skel):
    """赛马娘手臂提到最前：数据包按 3D 深度逐帧算好「哪几个手臂/手插槽此时在身前」（动作里的 umaFront），
    这里按最终的插槽列表把它们移到赛马娘所有插槽的最前面，其余插槽保持冻结的顺序（不会像逐帧 drawOrder 那样让耳朵闪）。
    （2026-12-04 用户：黄金船称赞/吃惊时手被身体、蝴蝶结挡住，碎成一片片。）
    有这个标记时，其它没有 drawOrder 的动作补一个「回到默认顺序」的起始帧，免得做完表情手一直停在前面。返回改了几个动作。"""
    anims = skel.get('animations') or {}
    for s in skel.get('slots') or []:
        s.pop('umaDyn', None)                     # 数据包内部用的标记，不写进游戏的骨骼
    if not any('umaFront' in a for a in anims.values()):
        return 0
    slots = skel.get('slots') or []
    setup = [s['name'] for s in slots]
    uma = [s['name'] for s in slots if s.get('bone') == 'uma']
    n = 0
    for a in anims.values():
        keys = a.pop('umaFront', None)
        if keys is None:
            a.setdefault('drawOrder', [{'time': 0}])
            continue
        do = []
        for k in keys:
            fs = set(k.get('slots') or [])
            front = [x for x in setup if x in fs]
            t = k.get('time', 0)
            if not front or not uma:
                do.append({'time': t})
                continue
            rest = [x for x in setup if x not in fs]
            last = next((x for x in reversed(uma) if x not in fs), None)
            p = rest.index(last) + 1 if last else len(rest)
            offs = _draw_encode(setup, rest[:p] + front + rest[p:])
            do.append({'time': t, 'offsets': offs} if offs else {'time': t})
        a['drawOrder'] = do
        n += 1
    return n


def uma_reshow(skel):
    """赛马娘骨骼动画版：进化（10_extra_*）这类动作把赛马娘缩成 0、换成全屏进化画面，
    原来动作结束时露出来的是官方静态立绘（body），而且游戏没马上切回待机时就一直是静态图/空的
    （2026-12-04 用户：「进化之后模型消失」「用表情时模型消失」）。改成：结尾 UMA_RESHOW 秒把赛马娘淡入回来，
    静态立绘保持隐藏。返回改了几个动作。"""
    if not any(b.get('name') == 'uma' for b in skel.get('bones', [])):
        return 0
    att0 = {s_['name']: s_.get('attachment') for s_ in skel.get('slots', []) if s_.get('bone') == 'uma'}
    n = 0
    for name, a in (skel.get('animations') or {}).items():
        if not name.startswith('10_'):
            continue                              # 只管进化（10_extra_*）：其它动作该显示什么由 _merge_spine 决定
        sc = ((a.get('bones') or {}).get('uma') or {}).get('scale')
        if not sc or sc[0].get('x', 1) != 0:
            continue
        end = _anim_end(a)
        if end <= UMA_RESHOW:
            continue
        t0 = round(end - UMA_RESHOW, 4)
        # 阶梯曲线：t0 之前一直是 0，t0 直接回到原尺寸（这时全屏进化画面正在淡出，盖着它，不会像「蹦出来」）
        a['bones']['uma']['scale'] = [{'x': 0, 'y': 0, 'curve': 'stepped'}, {'time': t0, 'x': 1, 'y': 1}]
        sl = a.setdefault('slots', {})
        for sn, att in att0.items():
            if att:
                tl = sl.setdefault(sn, {}).setdefault('attachment', [])
                tl[:] = [k for k in tl if k.get('time', 0) < t0] + [{'time': t0, 'name': att}]
        body = sl.get('body', {}).get('attachment')
        if body:
            sl['body']['attachment'] = [{'time': 0, 'name': None}]
        n += 1
    return n


def _merge_spine(sv1, sk, bx0, by0, w, h):
    """骨骼动画版（Spine 3.8 dict：骨骼 b0…、插槽/附件 p…、网格 path=all、坐标 x = 立绘像素 x − 512、y = 1024 − 像素 y）
    并进赛马娘静态骨骼 sv1（原地修改）：骨骼挂在新的 uma 骨骼下（换算到 sv1 的坐标：官方立绘裁切框左上角 = (−w/2, h)），
    插槽插在 body 后面（前后顺序时间轴的偏移量是相对位置，整块插进去仍然对），网格里的骨骼序号按合并后的顺序改。
    骨骼动画里有的动作（待机、表情）换成它的、隐藏官方立绘；其余动作（进化等）把 uma 缩成 0 藏起来。"""
    bones = sv1['bones']
    base = len(bones)
    bones.append({'name': 'uma', 'parent': bones[0]['name'], 'x': round(512 - bx0 - w / 2, 3), 'y': round(h - 1024 + by0, 3)})
    nb = len(sk['bones']) - 1
    for j in range(nb):
        sb = sk['bones'][j + 1]
        b = {'name': f'u{sb["name"]}', 'parent': 'uma'}
        if sb.get('x'):
            b['x'] = sb['x']
        if sb.get('y'):
            b['y'] = sb['y']
        bones.append(b)
    ren = lambda n_: 'u' + n_  # noqa: E731
    slots = sv1['slots']
    bi = next((i for i, s_ in enumerate(slots) if s_.get('name') == 'body'), len(slots) - 1)
    mine = []
    for s_ in sk['slots']:
        d_ = dict(s_, name=ren(s_['name']), bone='uma')
        if d_.get('attachment'):                  # 动态插槽初始可能没有附件（null），保持为空
            d_['attachment'] = ren(d_['attachment'])
        else:
            d_.pop('attachment', None)
        mine.append(d_)
    sv1['slots'] = slots[:bi + 1] + mine + slots[bi + 1:]
    default = next(s_ for s_ in sv1['skins'] if s_.get('name') == 'default')
    src = next(s_ for s_ in sk['skins'] if s_.get('name') == 'default')
    have = {s_['name'] for s_ in sk['slots']}
    for sn, atts in src['attachments'].items():
        if sn not in have or not atts:            # 插槽已不存在：皮肤里留着会让整个骨骼加载失败
            continue
        out = {}
        for an, att in atts.items():
            att = dict(att, path='uma_all')
            v = list(att['vertices'])
            i = 0
            while i < len(v):                     # 带权重的顶点：[骨骼数, (骨骼序号, x, y, 权重)…]
                c = int(v[i])
                for m in range(c):
                    v[i + 1 + 4 * m] = int(v[i + 1 + 4 * m]) - 1 + base + 1
                i += 1 + 4 * c
            att['vertices'] = v
            out[ren(an)] = att
        default['attachments'][ren(sn)] = out
    anims = sv1['animations']
    for an, a in sk['animations'].items():
        na = {'bones': {ren(bn): tl for bn, tl in a.get('bones', {}).items()},
              'slots': {'body': {'attachment': [{'time': 0, 'name': None}]}}}
        na['bones']['uma'] = {'scale': [{'time': 0, 'x': 1, 'y': 1}]}
        for sn, tls in (a.get('slots') or {}).items():  # 动态剔除插槽的附件切换（插槽名、附件名都要换成合并后的）
            if sn not in have:
                continue
            na['slots'][ren(sn)] = {kind: ([dict(k, name=ren(k['name']) if k.get('name') else None) for k in keys]
                                           if kind == 'attachment' else keys) for kind, keys in tls.items()}
        if a.get('umaFront'):                     # 数据包里按 3D 深度算好的「手臂在身前」时间段（插槽名换成合并后的）
            na['umaFront'] = [{'time': k.get('time', 0), 'slots': [ren(x) for x in k.get('slots', [])]}
                              for k in a['umaFront']]
        # 不拷贝逐帧 drawOrder：导出器按每帧深度估的前后顺序噪声很大（待机 95 帧里有几千次插槽互换），
        # 头发丝/耳朵会一帧在前一帧在后地跳（2026-12-02 用户：「头顶的耳朵一会在前面一会在后面」）。
        # 冻结成固定的插槽顺序，所有动作都用同一套前后关系。
        anims[an] = na
    # 导出数据里缺的表情（黄金船只导出了 7 个动作）用她自己的待机动画顶上，全程都是骨骼动画，
    # 不退回官方静态立绘（2026-12-04：曼城茶座 11 个动作齐全所以从来没这个问题）
    emote_like = {'greet', 'damage', 'positive', 'positive_2', 'negative', 'negative_2', 'negative_2_a', 'shock',
                  'think', 'extra_2'}
    base_an = 'idle' if 'idle' in sk['animations'] else next(iter(sk['animations']), None)
    if base_an:
        for an in emote_like:
            if an in anims and an not in sk['animations']:
                na = copy.deepcopy(anims[base_an])
                for k in ('events',):
                    if k in anims[an]:
                        na[k] = anims[an][k]
                anims[an] = na
    u_slots = [ren(s_['name']) for s_ in sk['slots'] if s_.get('attachment')]
    for an, a in anims.items():
        if an not in sk['animations'] and an not in emote_like:
            a.setdefault('bones', {})['uma'] = {'scale': [{'time': 0, 'x': 0, 'y': 0}]}
            sl_a = a.setdefault('slots', {})
            for usn in u_slots:
                sl_a.setdefault(usn, {'attachment': [{'time': 0, 'name': None}]})


VIEW_FADE = 48          # 待机帧按战斗可见范围裁掉下半身时，底边淡出的高度（1024 坐标）


def _crop_view(frames, rect, view):
    """帧画面（覆盖 1024 坐标 rect）只留 y < view 的部分，底边 VIEW_FADE 淡出。返回 (新帧, 新 rect)。"""
    import numpy as np
    from PIL import Image
    k = frames[0].height / (rect[3] - rect[1])
    h = max(1, round((view - rect[1]) * k))
    n = max(1, round(VIEW_FADE * k))
    fade = np.ones(h, np.float32)
    fade[-n:] = np.linspace(1, 0, n + 1)[1:]
    out = []
    for f in frames:
        a = np.asarray(f.crop((0, 0, f.width, h))).copy()
        a[..., 3] = (a[..., 3] * fade[:, None]).astype(np.uint8)
        out.append(Image.fromarray(a, 'RGBA'))
    return out, [rect[0], rect[1], rect[2], rect[1] + h / k]


# 战斗模型包要塞回二代原包大小，贴图越大整体缩得越多（立绘跟着糊）。进化过场帧（47 帧全屏带背景）占了贴图大半，
# 播放时本来就放大到 CUTIN_SCALE 倍、四边羽化；目标包放不下时跟着待机、表情帧一起按比例缩（static_idle）。
EVOLVE_KEEP = 1.0


DEFAULT_BUDGET = 6 << 20   # 不知道目标包多大时按 6MB 算
PX_PER_BYTE = {'class': 2.22, 'vs': 4.5}   # 1 级 mip 下原生 BC7+LZMA 压缩后每字节约能放的像素（预留 JSON 与彩图空间，保证稳进 fmt=25）


def _scaled(im, k, sharpen=False):
    from PIL import Image, ImageFilter
    if k < 0.98:
        im = im.resize((max(4, round(im.width * k)), max(4, round(im.height * k))), Image.LANCZOS)
    if sharpen:
        r_, g_, b_, a_ = im.split()
        shp = Image.merge('RGB', (r_, g_, b_)).filter(ImageFilter.UnsharpMask(radius=0.8, percent=45, threshold=4))
        im = Image.merge('RGBA', (*shp.split(), a_))
    return im


def _atlas_regions(img, atlas_text):
    """图集里各区域的像素大小 [(名字, 宽, 高)]（按页尺寸换算到贴图像素）。"""
    W1, H1 = img.size
    text = atlas_text.replace('\r\n', '\n')
    m = re.search(r'size:\s*(\d+)\s*,\s*(\d+)', text)
    if not m:
        return None
    kx, ky = W1 / float(m.group(1)), H1 / float(m.group(2))
    return [(n, int(w) * kx, int(h) * ky) for n, w, h in
            re.findall(r'\n(\S+)\n\s*rotate: \w+\n\s*xy: \d+, \d+\n\s*size: (\d+), (\d+)', '\n' + text)]


VS_TRIM = True          # 入场立绘只保留用得到的图块（trim_vs_atlas）；对照测试时可关掉


def _prune_unused_attachments(skel):
    """删掉骨骼里永远不会显示的带贴图附件（不是任何插槽的初始附件，也不在任何动作的附件切换里），
    连带删掉它们的变形时间轴。返回还要用的图集区域名集合；有序列帧附件（sequence）等不好判断的情况返回 None（不精简）。"""
    skins = skel.get('skins')
    if isinstance(skins, dict):
        skins = [{'name': k, 'attachments': v} for k, v in skins.items()]
        skel['skins'] = skins
    if not skins:
        return None
    used = {(s['name'], s['attachment']) for s in skel.get('slots') or [] if s.get('attachment')}
    for a in (skel.get('animations') or {}).values():
        for sn, tl in (a.get('slots') or {}).items():
            for k in tl.get('attachment') or []:
                if k.get('name'):
                    used.add((sn, k['name']))
    textured = ('region', 'mesh', 'linkedmesh')
    # 用到的链接网格，它的父网格也得留着
    for s in skins:
        for sn, m in (s.get('attachments') or {}).items():
            for an, att in m.items():
                if att.get('sequence'):
                    return None
                if (sn, an) in used and att.get('type') == 'linkedmesh' and att.get('parent'):
                    used.add((sn, att['parent']))
    removed, paths = set(), set()
    for s in skins:
        atts = s.get('attachments') or {}
        for sn in list(atts):
            m = atts[sn]
            for an in list(m):
                att = m[an]
                if att.get('type', 'region') not in textured:
                    continue
                if (sn, an) in used:
                    paths.add(att.get('path', an))
                else:
                    del m[an]
                    removed.add((s.get('name'), sn, an))
            if not m:
                del atts[sn]
    if not removed:
        return paths
    for a in (skel.get('animations') or {}).values():
        for key in ('attachments', 'deform'):
            tl = a.get(key)
            if not tl:
                continue
            for skn in list(tl):
                for sn in list(tl[skn]):
                    for an in list(tl[skn][sn]):
                        if (skn, sn, an) in removed:
                            del tl[skn][sn][an]
                    if not tl[skn][sn]:
                        del tl[skn][sn]
                if not tl[skn]:
                    del tl[skn]
            if not tl:
                del a[key]
    return paths


def _skyline_pack(sizes, PW, m=1, gap=0):
    """把 [(名字, 宽, 高)]（像素）排进宽 PW 的贴图：Skyline 紧凑排图，优先放 y 最低、横向放得下的区段。
    位置按 m 像素对齐，图块之间留 gap 像素。返回 ({名字: (x, y)}, 总高)。"""
    sky = [[0, PW, m]]
    pos = {}
    for nm, w, h in sorted(sizes, key=lambda x: (-x[2], -x[1])):
        pad = max(m, gap)
        need_m = 0 if w + pad > PW else pad
        w2 = min(PW, w + (-w % m) + need_m)
        h2 = h + (-h % m) + pad
        best = None
        for i0 in range(len(sky)):
            px = pad if (i0 == 0 and sky[0][0] == 0 and w + 2 * pad <= PW) else sky[i0][0]
            px += -px % m
            if px + w2 > PW:
                continue
            py, i1 = sky[i0][2], i0
            while i1 < len(sky) and sky[i1][1] < px + w2:
                py = max(py, sky[i1][2])
                i1 += 1
            if i1 >= len(sky):
                continue
            py = max(py, sky[i1][2])
            cand = (py, px, i0, i1)
            if best is None or cand < best:
                best = cand
        if best is None:
            py = max(s[2] for s in sky)
            px = 0 if w2 >= PW else pad
            pos[nm] = (px, py)
            sky = [[0, PW, py + h2]]
            continue
        py, px, i0, i1 = best
        pos[nm] = (px, py)
        new_sky = [list(s) for s in sky[:i0]]
        if px > sky[i0][0]:
            new_sky.append([sky[i0][0], px, sky[i0][2]])
        new_sky.append([px, px + w2, py + h2])
        if sky[i1][1] > px + w2:
            new_sky.append([px + w2, sky[i1][1], sky[i1][2]])
        new_sky.extend(list(s) for s in sky[i1 + 1:])
        merged = []
        for s0 in new_sky:
            if merged and merged[-1][2] == s0[2] and merged[-1][1] == s0[0]:
                merged[-1][1] = s0[1]
            else:
                merged.append(s0)
        sky = merged
    return pos, max(s[2] for s in sky)


def trim_vs_atlas(skel, img, atlas_text):
    """入场立绘：删掉永远不显示的附件（_prune_unused_attachments），图集只留还要用的区域、重新排紧。
    区域的旋转、裁边、原始尺寸等属性原样保留，只改位置（贴图像素和图集坐标比例不是 1:1 时按比例换算，保留亚像素偏移）。
    返回 (新贴图, 新图集文本)；不需要或做不了返回 None（此时骨骼可能已删掉无用附件，但旧图集仍然完整可用）。"""
    import math
    from PIL import Image
    text = atlas_text.replace('\r\n', '\n')
    if sum(1 for ln in text.split('\n') if ln.strip().lower().endswith('.png')) != 1:
        return None
    keep = _prune_unused_attachments(skel)
    if keep is None:
        return None
    head, regions, cur = [], [], None
    for ln in text.rstrip('\n').split('\n'):
        st = ln.strip()
        if cur is None and (not st or ':' in st or st.lower().endswith('.png')):
            head.append(ln)
            continue
        if not st:
            continue
        if ':' not in st:
            cur = {'name': st, 'lines': []}
            regions.append(cur)
            continue
        k, v = (x.strip() for x in st.split(':', 1))
        cur[k] = v.replace(' ', '')
        cur['lines'].append((k, ln))
    si = next((i for i, ln in enumerate(head) if ln.replace(' ', '').lower().startswith('size:')), None)
    if si is None or not regions:
        return None
    img = img.convert('RGBA')
    W1, H1 = img.size
    Wa, Ha = (float(v) for v in head[si].split(':', 1)[1].split(','))
    ax, ay = Wa / W1, Ha / H1
    kept = [r for r in regions if r['name'] in keep]
    if len(kept) == len(regions) or not kept:
        return None
    tiles = []
    for r in kept:
        if 'xy' not in r or 'size' not in r:
            return None
        x, y = (float(v) for v in r['xy'].split(','))
        w, h = (float(v) for v in r['size'].split(','))
        if r.get('rotate', 'false') not in ('false', '0'):
            w, h = h, w                                   # 旋转的区域在贴图里占 高×宽
        px0, py0 = math.floor(x / ax), math.floor(y / ay)
        px1, py1 = min(W1, math.ceil((x + w) / ax)), min(H1, math.ceil((y + h) / ay))
        if px1 <= px0 or py1 <= py0:
            return None
        tiles.append((r, img.crop((px0, py0, px1, py1)), (x - px0 * ax, y - py0 * ay)))
    area = sum(t.width * t.height for _r, t, _o in tiles)
    m = max(1, round(1 / min(ax, ay)))
    PW = min(W1, max(max(t.width for _r, t, _o in tiles) + 4, int(math.sqrt(area * 1.25))))
    PW += -PW % 4
    pos, newH = _skyline_pack([(i, t.width, t.height) for i, (_r, t, _o) in enumerate(tiles)], PW, m, gap=2)
    newH += -newH % 4
    if newH > 8192 or PW * newH >= W1 * H1 * 0.97:
        return None
    canvas = Image.new('RGBA', (PW, newH), (0, 0, 0, 0))
    out = head[:]
    out[si] = f'size: {round(PW * ax)},{round(newH * ay)}'
    for i, (r, t, (ox, oy)) in enumerate(tiles):
        px, py = pos[i]
        canvas.paste(t, (px, py))
        nx, ny = px * ax + ox, py * ay + oy
        out.append(r['name'])
        for k, ln in r['lines']:
            if k == 'xy':
                ln = f'  xy: {round(nx)}, {round(ny)}'
            out.append(ln)
    return canvas, '\n'.join(out) + '\n'


def _repack_static(img, atlas_text, extra, drop_evolve=False, evolve_keep=None, width=None):
    """赛马娘静态骨骼的贴图整张重排：原有区域抠出来（evolve_### 缩到 evolve_keep 倍，drop_evolve 时不要）+ extra
    [(区域名, PIL)]，按高度从高到低分层排进新贴图（宽 width，默认和原来一样）。返回 (新贴图, 新图集文本) 或 None。"""
    from PIL import Image
    img = img.convert('RGBA')
    W1, H1 = img.size
    keep = EVOLVE_KEEP if evolve_keep is None else evolve_keep
    head, regions, cur = [], [], None
    for ln in atlas_text.replace('\r\n', '\n').rstrip('\n').split('\n'):
        st = ln.strip()
        if cur is None and (not st or ':' in st or st.endswith('.png')):
            head.append(ln)
            continue
        if not st:
            continue
        if ':' not in st:
            cur = {'name': st}
            regions.append(cur)
            continue
        k, v = (x.strip() for x in st.split(':', 1))
        cur[k] = v.replace(' ', '')
    si = next((i for i, ln in enumerate(head) if ln.replace(' ', '').startswith('size:')), None)
    if si is None or not regions:
        return None
    Wa, Ha = (float(v) for v in head[si].split(':', 1)[1].split(','))
    ax, ay = Wa / W1, Ha / H1
    m = max(1, round(1 / min(ax, ay)))           # 贴图比图集坐标精细时，位置、大小按 m 像素对齐（图集坐标要是整数）
    tiles = []
    for r in regions:
        if r.get('rotate', 'false') != 'false' or r.get('offset', '0,0') != '0,0' or r.get('orig') != r.get('size'):
            return None
        if drop_evolve and r['name'].startswith('evolve_'):
            continue
        x, y = (int(v) for v in r['xy'].split(','))
        w, h = (int(v) for v in r['size'].split(','))
        px, py, pw, ph = round(x / ax), round(y / ay), round(w / ax), round(h / ay)
        t = img.crop((px, py, px + pw, py + ph))
        if r['name'].startswith('evolve_'):
            t = t.resize((max(1, round(pw * keep)), max(1, round(ph * keep))), Image.LANCZOS)
        tiles.append((r['name'], t))
    tiles += list(extra)
    PW = max(width or W1, max((t.width for _n, t in tiles), default=0))
    # Skyline 紧凑排图：维护水平轮廓分段 [x0, x1, y]，优先放到 y 最低且横向能容纳的区段，消除超高图右侧空白浪费
    sky = [[0, PW, m]]
    pos = {}
    for nm, t in sorted(tiles, key=lambda x: (-x[1].height, -x[1].width)):
        need_m = 0 if t.width + m > PW else m
        w2 = min(PW, t.width + (-t.width % m) + need_m)
        h2 = t.height + (-t.height % m) + m
        best = None
        for i0 in range(len(sky)):
            px = m if (i0 == 0 and sky[0][0] == 0 and t.width + 2 * m <= PW) else sky[i0][0]
            if px + w2 > PW:
                continue
            py, i1 = sky[i0][2], i0
            while i1 < len(sky) and sky[i1][1] < px + w2:
                py = max(py, sky[i1][2])
                i1 += 1
            if i1 >= len(sky):
                continue
            py = max(py, sky[i1][2])
            cand = (py, px, i0, i1)
            if best is None or cand < best:
                best = cand
        if best is None:
            py = max(s[2] for s in sky)
            px = 0 if w2 >= PW else m
            pos[nm] = (px, py)
            sky = [[0, PW, py + h2]]
            continue
        py, px, i0, i1 = best
        pos[nm] = (px, py)
        new_sky = [list(s) for s in sky[:i0]]
        if px > sky[i0][0]:
            new_sky.append([sky[i0][0], px, sky[i0][2]])
        new_sky.append([px, px + w2, py + h2])
        if sky[i1][1] > px + w2:
            new_sky.append([px + w2, sky[i1][1], sky[i1][2]])
        new_sky.extend(list(s) for s in sky[i1 + 1:])
        merged = []
        for s0 in new_sky:
            if merged and merged[-1][2] == s0[2] and merged[-1][1] == s0[0]:
                merged[-1][1] = s0[1]
            else:
                merged.append(s0)
        sky = merged
    newH = max(s[2] for s in sky)
    newH += -newH % 4
    canvas = Image.new('RGBA', (PW, newH), (0, 0, 0, 0))
    out = head[:]
    out[si] = f'size: {round(PW * ax)},{round(newH * ay)}'
    for nm, t in tiles:
        px, py = pos[nm]
        canvas.paste(t, (px, py))
        rw, rh = round(t.width * ax), round(t.height * ay)
        out += [nm, '  rotate: false', f'  xy: {round(px * ax)}, {round(py * ay)}', f'  size: {rw}, {rh}',
                f'  orig: {rw}, {rh}', '  offset: 0, 0', '  index: -1']
    return canvas, '\n'.join(out) + '\n'


# ------------------------------------------------------------------ 赛马娘（一代 3D 主战者）进化过场
# 打包时用 3D 模型渲染的进化帧（evolve_###，512 格子 = 1024 立绘坐标）是一代的全屏进化过场：带天空、湖面、晚霞等完整背景。
# 按立绘大小放在人物位置上，战场上就冒出一个小方块（2026-12-01 用户：「赛马娘主战者进化还是有问题」）。
# 放大到 CUTIN_SCALE 倍（大约占屏幕中间一半多），四边羽化淡出，不再叠二代目标皮肤的进化特效。
CUTIN_SCALE = 1.65
CUTIN_CENTER = (0.0, 680.0)    # 战斗画面中心在二代战斗模型坐标里的位置（按用户的进化截图量的：屏幕下沿 y≈0、上沿≈1370）
CUTIN_FEATHER = 0.09


def static_cutin(skel, img, atlas_text, wide_bg=False):
    """放大进化帧附件、给进化帧的图羽化四边。返回改好的贴图（PIL），没有进化帧返回 None。skel 原地修改。"""
    import numpy as np
    from PIL import Image
    n = 0
    root = (skel.get('bones') or [{}])[0]
    rx, ry = root.get('x', 0.0), root.get('y', 0.0)
    # 若 evohi 与 evolve 因抽帧序号不一致，从动画时间轴反查对应 evolve 帧号
    hi_ev_idx = {}
    for a_ in (skel.get('animations') or {}).values():
        sl_ = a_.get('slots') or {}
        ev_tl = (sl_.get('evolve') or {}).get('attachment') or []
        hi_tl = (sl_.get(EVOHI_SLOT) or {}).get('attachment') or []
        if not (ev_tl and hi_tl):
            continue
        j_ = 0
        for hk in hi_tl:
            hn = hk.get('name')
            if not (hn and hn.startswith(f'{EVOHI_SLOT}_')):
                continue
            t_ = hk['time']
            while j_ + 1 < len(ev_tl) and ev_tl[j_ + 1]['time'] <= t_ + 1e-4:
                j_ += 1
            en = ev_tl[j_].get('name')
            if en and en.startswith('evolve_'):
                hi_ev_idx.setdefault(hn, []).append(int(en[7:]))
    cx, cy = CUTIN_CENTER
    base_w = None
    for sk in skel.get('skins', []):
        atts = {an: att for an, att in ((sk.get('attachments') or {}).get('evolve') or {}).items() if an.startswith('evolve_')}
        his = (sk.get('attachments') or {}).get(EVOHI_SLOT) or {}
        last = max((int(an[7:]) for an in atts), default=0)
        old_ev = {}
        new_ev = {}
        for an, att in atts.items():
            old = (att.get('x', 0), att.get('y', 0), att.get('width', 0) or 1)
            old_ev[int(an[7:])] = old
            if base_w is None:
                base_w = old[2]
            i = int(an[7:])
            r = min(1.0, i / 3.0, (last - i) / 5.0)
            r = r * r * (3 - 2 * r)
            k = 1 + (CUTIN_SCALE - 1) * r
            w_sq = old[2] * k
            w_new = w_sq * (1.0 + 0.85 * r) if wide_bg else w_sq
            h_new = att.get('height', old[2]) * k * (1.0 + 0.08 * r if wide_bg else 1.0)
            att['width'] = round(w_new, 3)
            att['height'] = round(h_new, 3)
            att['x'] = round(old[0] + (cx - rx - old[0]) * r, 2)
            att['y'] = round(old[1] + (cy - ry - old[1]) * r, 2)
            new_ev[i] = (att['x'], att['y'], w_sq)
            n += 1
        for hn, h_ in his.items():
            if not hn.startswith(f'{EVOHI_SLOT}_'):
                continue
            j = int(hn[len(EVOHI_SLOT) + 1:])
            evs = hi_ev_idx.get(hn)
            ei = evs[len(evs) // 2] if evs else j
            if ei not in old_ev:
                continue
            old = old_ev[ei]
            nx, ny, w_sq = new_ev[ei]
            q = w_sq / old[2]
            h_['x'] = round(nx + (h_.get('x', 0) - old[0]) * q, 2)
            h_['y'] = round(ny + (h_.get('y', 0) - old[1]) * q, 2)
            h_['width'] = round(h_.get('width', 0) * q, 3)
            h_['height'] = round(h_.get('height', 0) * q, 3)
    if base_w is not None:
        skel['_cutin_box'] = (cx, cy, base_w * CUTIN_SCALE)
    if not n:
        return None
    W1, H1 = img.size
    text = atlas_text.replace('\r\n', '\n')
    Wa = Ha = None
    for ln in text.split('\n'):
        if ln.replace(' ', '').startswith('size:'):
            Wa, Ha = (float(v) for v in ln.split(':', 1)[1].split(','))
            break
    kx, ky = W1 / (Wa or W1), H1 / (Ha or H1)
    regs = re.findall(r'\n(evolve_\d+)\n\s*rotate: \w+\n\s*xy: (\d+), (\d+)\n\s*size: (\d+), (\d+)', '\n' + text)
    a = np.asarray(img.convert('RGBA')).copy()
    mask = None
    for _nm, x, y, w, h in regs:
        x0, y0 = int(round(int(x) * kx)), int(round(int(y) * ky))
        w1, h1 = int(round(int(w) * kx)), int(round(int(h) * ky))
        if mask is None or mask.shape != (h1, w1):
            fy = np.clip(np.minimum(np.arange(h1), np.arange(h1)[::-1]) / max(1.0, h1 * CUTIN_FEATHER), 0, 1)
            fx = np.clip(np.minimum(np.arange(w1), np.arange(w1)[::-1]) / max(1.0, w1 * CUTIN_FEATHER), 0, 1)
            f = np.outer(fy, fx)
            mask = f * f * (3 - 2 * f)                     # 平滑淡出
        blk = a[y0:y0 + h1, x0:x0 + w1]
        mh, mw = blk.shape[:2]
        blk[..., 3] = (blk[..., 3] * mask[:mh, :mw]).astype(np.uint8)
    return Image.fromarray(a, 'RGBA')


# ------------------------------------------------------------------ 二代进化特效移植
# 二代每个皮肤的进化背景（全屏背景光、风、光环、魔法阵、烟雾……）都画在它自己的战斗骨骼里，换成一代骨骼后就没了
# （2026-12-01 用户反馈「进化效果的背景也没了」）。游戏外没法跑 Spine，所以打包时用官方运行库把每个二代战斗模型
# 进化动作里的特效层逐帧烘焙好（tools/build_classic_fx.py → data/wb_fx.zip：每帧的骨骼矩阵/顶点、颜色、显示哪张图），
# 替换时从玩家自己游戏里的二代贴图抠出这些图，拼到一代贴图下面，特效插槽和逐帧动画加进一代骨骼。
FX_SCALE = 0.5            # 特效图大多是模糊的光，半分辨率放进贴图就够了（显示大小不变）
_WB_FX = None


def _wb_fx_zip():
    global _WB_FX
    if _WB_FX is None:
        import sys
        cands = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'wb_fx.zip')]
        if getattr(sys, '_MEIPASS', None):
            cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'data', 'wb_fx.zip'))
        _WB_FX = False
        for c in cands:
            if os.path.isfile(c):
                try:
                    _WB_FX = zipfile.ZipFile(c)
                    break
                except Exception:
                    pass
    return _WB_FX or None


def wb_fx_for(skel_bytes):
    """二代战斗骨骼（原版 .skel 字节）对应的烘焙特效；没有（9xxx 这类没有进化特效、或游戏更新换了骨骼）返回 None。"""
    import hashlib
    z = _wb_fx_zip()
    if not z:
        return None
    try:
        return json.loads(z.read(hashlib.sha1(skel_bytes).hexdigest() + '.json'))
    except KeyError:
        return None


def _bone_mat(b):
    import math
    r = math.radians(b.get('rotation', 0.0))
    shx, shy = math.radians(b.get('shearX', 0.0)), math.radians(b.get('shearY', 0.0))
    sx, sy = b.get('scaleX', 1.0), b.get('scaleY', 1.0)
    return (math.cos(r + shx) * sx, math.cos(r + math.pi / 2 + shy) * sy,
            math.sin(r + shx) * sx, math.sin(r + math.pi / 2 + shy) * sy, b.get('x', 0.0), b.get('y', 0.0))


def _decompose(a, b, c, d, x, y, prev_rot=None):
    """2x3 矩阵 → Spine 骨骼参数（旋转、缩放、Y 切变，X 切变为 0）。prev_rot：上一帧的旋转，展开成连续的角度。"""
    import math
    sx, sy = math.hypot(a, c), math.hypot(b, d)
    r = math.degrees(math.atan2(c, a)) if sx > 1e-9 else 0.0
    shy = (math.degrees(math.atan2(d, b)) - r - 90.0) if sy > 1e-9 else 0.0
    shy = (shy + 180.0) % 360.0 - 180.0
    if prev_rot is not None:
        r += round((prev_rot - r) / 360.0) * 360.0
    return r, sx, sy, shy, x, y


def _runs(vals):
    """逐帧的值 → 要留的帧（每段相同值的第一帧和最后一帧；中间线性插值不会走样）。"""
    keep = []
    n = len(vals)
    for i in range(n):
        if i == 0 or i == n - 1 or vals[i] != vals[i - 1] or vals[i] != vals[i + 1]:
            keep.append(i)
    return keep


def _pack_shelves(sizes, width):
    """简单货架装箱：[(w, h)] → [(x, y)]、总高。按高度从大到小排。"""
    order = sorted(range(len(sizes)), key=lambda i: -sizes[i][1])
    pos = [None] * len(sizes)
    x = y = row = 0
    for i in order:
        w, h = sizes[i]
        if x + w > width:
            x, y, row = 0, y + row + 2, 0
        pos[i] = (x, y)
        x += w + 2
        row = max(row, h)
    return pos, y + row


def graft_fx(d, fx, wb_img, img, atlas_text, prefix='wbfx'):
    """把烘焙的二代进化特效拼进一代骨骼 d（4.2 JSON，已摆放好）。wb_img：二代原贴图（预乘透明）；img：一代贴图（不预乘）。
    返回 (新贴图, 新图集文本, 加了几个特效插槽)；d 原地修改。"""
    import copy as _copy
    import math
    import numpy as np
    from PIL import Image
    anims = d.get('animations') or {}
    alias = fx.get('alias') or {}
    use = {n: fx['anims'][alias.get(n, n)] for n in anims if alias.get(n, n) in fx['anims']}
    if not use or not fx.get('slots'):
        return img, atlas_text, 0
    atts = fx['atts']
    used = sorted({a for fa in use.values() for tr in fa['tracks'].values() for a in tr['att'] if a is not None and a >= 0})
    if not used:
        return img, atlas_text, 0
    W2, H2 = fx['page']
    kx, ky = wb_img.width / W2, wb_img.height / H2
    # 1) 抠图：每张特效图按 UV 范围在二代贴图上取矩形（去掉预乘），缩到 FX_SCALE，装进一代贴图下面的新区域
    rect_of, rects, att_rect = {}, [], {}
    for ai in used:
        uv = atts[ai]['uv']
        us, vs = uv[0::2], uv[1::2]
        x0, x1 = int(math.floor(min(us) * W2 * kx)), int(math.ceil(max(us) * W2 * kx))
        y0, y1 = int(math.floor(min(vs) * H2 * ky)), int(math.ceil(max(vs) * H2 * ky))
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(wb_img.width, max(x1, x0 + 1)), min(wb_img.height, max(y1, y0 + 1))
        key = (x0, y0, x1, y1)
        if key not in rect_of:
            rect_of[key] = len(rects)
            rects.append(key)
        att_rect[ai] = rect_of[key]
    W1, H1 = img.size
    scale = 1.0 if fx.get('cam_space') else FX_SCALE
    while True:
        sizes = [(max(1, min(W1, round((x1 - x0) * scale))), max(1, round((y1 - y0) * scale))) for x0, y0, x1, y1 in rects]
        pos, hh = _pack_shelves(sizes, W1)
        if H1 + hh + 2 <= 8192 or scale < 0.1:
            break
        scale *= 0.8
    newH = H1 + hh + 2
    newH += -newH % 4
    canvas = Image.new('RGBA', (W1, newH), (0, 0, 0, 0))
    canvas.paste(img.convert('RGBA'), (0, 0))
    wb = wb_img.convert('RGBA')
    for i, (x0, y0, x1, y1) in enumerate(rects):
        c = np.asarray(wb.crop((x0, y0, x1, y1)), np.float32)
        a = c[..., 3:4]
        c[..., :3] = np.where(a > 0, np.clip(c[..., :3] * 255.0 / np.maximum(a, 1), 0, 255), 0)
        tile = Image.fromarray(np.uint8(c + 0.5), 'RGBA').resize(sizes[i], Image.LANCZOS)
        canvas.paste(tile, (pos[i][0], H1 + 2 + pos[i][1]))
    # 图集：页尺寸改成新尺寸，追加特效区域（和原图集同一种写法）。图集坐标不一定等于贴图像素
    # （数据包里很多是 8192 的坐标配 4096 的图，UV 按比例算），按图集自己的坐标系换算
    lines = atlas_text.replace('\r\n', '\n').rstrip('\n').split('\n')
    new_fmt = any(ln.startswith('bounds:') for ln in lines)
    ax, ay = 1.0, 1.0
    for i, ln in enumerate(lines):
        if ln.replace(' ', '').startswith('size:'):
            Wa, Ha = (float(v) for v in ln.split(':', 1)[1].split(','))
            ax, ay = Wa / W1, Ha / H1
            nh = round(newH * ay)
            lines[i] = f'size:{round(Wa)},{nh}' if new_fmt else f'size: {round(Wa)},{nh}'
            break
    for i in range(len(rects)):
        x, y = round(pos[i][0] * ax), round((H1 + 2 + pos[i][1]) * ay)
        w, h = max(1, round(sizes[i][0] * ax)), max(1, round(sizes[i][1] * ay))
        if new_fmt:
            lines += [f'{prefix}_r{i}', f'bounds:{x},{y},{w},{h}']
        else:
            lines += [f'{prefix}_r{i}', '  rotate: false', f'  xy: {x}, {y}', f'  size: {w}, {h}', f'  orig: {w}, {h}',
                      '  offset: 0, 0', '  index: -1']
    new_atlas = '\n'.join(lines) + '\n'
    # 2) 骨骼：根骨骼下挂一根抵消根骨骼初始变换的 wbfx（它的世界坐标 = 二代骨骼的世界坐标），每个特效插槽一根骨骼
    bones = d['bones']
    root = bones[0]
    a, b, c, dd, x, y = _bone_mat(root)
    det = a * dd - b * c
    if abs(det) < 1e-9:
        return img, atlas_text, 0
    ia, ib, ic, idd = dd / det, -b / det, -c / det, a / det
    r, sx, sy, shy, _, _ = _decompose(ia, ib, ic, idd, 0, 0)
    fxb = {'name': prefix, 'parent': root['name'], 'x': round(-(ia * x + ib * y), 3), 'y': round(-(ic * x + idd * y), 3)}
    if abs(r) > 1e-6:
        fxb['rotation'] = round(r, 4)
    if abs(sx - 1) > 1e-6:
        fxb['scaleX'] = round(sx, 6)
    if abs(sy - 1) > 1e-6:
        fxb['scaleY'] = round(sy, 6)
    if abs(shy) > 1e-6:
        fxb['shearY'] = round(shy, 4)
    bones.append(fxb)
    slots = d.setdefault('slots', [])
    behind, mid, front = [], [], []
    for i, sl in enumerate(fx['slots']):
        bones.append({'name': f'{prefix}_{i}', 'parent': prefix})
        sd = {'name': f'{prefix}_{i}', 'bone': f'{prefix}_{i}'}
        if sl.get('blend', 'normal') != 'normal':
            sd['blend'] = sl['blend']
        if sl.get('layer') == 'mid':
            mid.append(sd)
        elif sl.get('behind'):
            behind.append(sd)
        else:
            front.append(sd)
    nbg = next((i for i, x in enumerate(slots) if not x['name'].startswith(BG_PREFIX)), len(slots))
    n_hi = next((i for i, x in enumerate(slots) if x['name'] == EVOHI_SLOT), None)
    if mid and n_hi is not None:
        # 人物背后且在 evolve 暗雾背景之上的特效层：插在 evohi 正前方
        d['slots'] = slots[:nbg] + behind + slots[nbg:n_hi] + mid + slots[n_hi:] + front
    else:
        d['slots'] = slots[:nbg] + behind + mid + slots[nbg:] + front
    skins = d.setdefault('skins', [])
    default = next((s for s in skins if s.get('name') == 'default'), None)
    if default is None:
        default = {'name': 'default', 'attachments': {}}
        skins.insert(0, default)
    datt = default.setdefault('attachments', {})
    # 非刚性的图（加权网格/有形变）：顶点直接用世界坐标，初始顶点取它第一次出现那帧，其余帧用形变
    setup_v = {}
    for fa in use.values():
        for tr in fa['tracks'].values():
            for ai, frames in (tr.get('dv') or {}).items():
                ai = int(ai)
                if ai not in setup_v:
                    setup_v[ai] = next(v for v in frames if v)
    for fa in use.values():
        for si_s, tr in fa['tracks'].items():
            si = int(si_s)
            for ai in {v for v in tr['att'] if v is not None and v >= 0}:
                at = atts[ai]
                x0, y0, x1, y1 = rects[att_rect[ai]]
                uv = at['uv']
                rel = []
                for j in range(0, len(uv), 2):
                    rel.append(round(min(1.0, max(0.0, (uv[j] * W2 * kx - x0) / (x1 - x0))), 5))
                    rel.append(round(min(1.0, max(0.0, (uv[j + 1] * H2 * ky - y0) / (y1 - y0))), 5))
                verts = at['v'] if at['v'] is not None else setup_v[ai]
                datt.setdefault(f'{prefix}_{si}', {})[f'a{ai}'] = {
                    'type': 'mesh', 'path': f'{prefix}_r{att_rect[ai]}', 'uvs': rel, 'triangles': at['tri'], 'vertices': verts}
    # 3) 动作：用到的二代进化动作里加特效的逐帧关键帧（各个动作先拆开，一代多个二代动作可能共用一个动画对象）
    for name, fa in use.items():
        an = anims[name] = _copy.deepcopy(anims[name])
        fps, n, dur = fa['fps'], fa['n'], fa['dur']
        times = [round(min(dur, f / fps), 4) for f in range(n)]
        for si_s, tr in fa['tracks'].items():
            si = int(si_s)
            sn = f'{prefix}_{si}'
            att = [(tr['att'][f] if f < len(tr['att']) and tr['att'][f] is not None else -1) for f in range(n)]
            if all(v < 0 for v in att):
                continue
            keys = [{'time': times[f], 'name': (f'a{att[f]}' if att[f] >= 0 else None)}
                    for f in range(n) if f == 0 or att[f] != att[f - 1]]
            if att[-1] >= 0:
                keys.append({'time': round(dur + 1.0 / fps, 4), 'name': None})
            st = an.setdefault('slots', {}).setdefault(sn, {})
            st['attachment'] = keys
            # 颜色（看不见的帧沿用前一帧）
            col, last = [], [1, 1, 1, 1]
            for f in range(n):
                v = tr['col'][f] if f < len(tr['col']) and tr['col'][f] is not None and att[f] >= 0 else last
                col.append(tuple(v))
                last = v
            st['rgba'] = [{'time': times[f], 'color': ''.join(f'{max(0, min(255, round(c * 255))):02x}' for c in col[f])}
                          for f in _runs(col)]
            # 骨骼矩阵：刚性图逐帧记矩阵；非刚性的帧骨骼保持单位矩阵（顶点已是世界坐标）
            mats, lastm = [], (1, 0, 0, 1, 0, 0)
            for f in range(n):
                if att[f] >= 0 and atts[att[f]]['v'] is None:
                    m = (1, 0, 0, 1, 0, 0)
                elif att[f] >= 0 and f < len(tr['m']) and tr['m'][f] is not None:
                    m = tuple(tr['m'][f])
                else:
                    m = lastm
                mats.append(m)
                lastm = m
            prs, prev = [], None
            for m in mats:
                p = _decompose(*m, prev_rot=prev)
                prev = p[0]
                prs.append(tuple(round(v, 3) for v in p))
            bt = an.setdefault('bones', {}).setdefault(sn, {})
            bt['rotate'] = [{'time': times[f], 'value': prs[f][0]} for f in _runs([p[0] for p in prs])]
            bt['scale'] = [{'time': times[f], 'x': prs[f][1], 'y': prs[f][2]} for f in _runs([p[1:3] for p in prs])]
            bt['shear'] = [{'time': times[f], 'y': prs[f][3]} for f in _runs([p[3] for p in prs])]
            bt['translate'] = [{'time': times[f], 'x': prs[f][4], 'y': prs[f][5]} for f in _runs([p[4:6] for p in prs])]
            # 非刚性图的形变
            for ai_s, frames in (tr.get('dv') or {}).items():
                ai = int(ai_s)
                base = setup_v[ai]
                vals = []
                for f in range(n):
                    v = frames[f] if f < len(frames) and frames[f] else None
                    if v:
                        vals.append(tuple(round(v[j] - base[j], 1) for j in range(len(base))))
                    else:
                        vals.append(vals[-1] if vals else tuple([0.0] * len(base)))
                dk = []
                for f in _runs(vals):
                    k = {'time': times[f]}
                    if any(vals[f]):
                        k['vertices'] = list(vals[f])
                    dk.append(k)
                an.setdefault('attachments', {}).setdefault('default', {}).setdefault(sn, {})[f'a{ai}'] = {'deform': dk}
    return canvas, new_atlas, len(fx['slots'])


# ------------------------------------------------------------------ 一代背景骨骼
# 部分豪华皮肤（3304 万花凤凰、3904、3918、4002、4601、4608）的一代模型里除了人物骨骼，还有一个背景骨骼（神殿、场景……），
# 和人物同位置同缩放、动作同名，一代进化时一起播；一代平时靠战场上的主战者框遮罩裁掉，二代没有这个遮罩，
# 所以只在二代的进化动作（10_extra_*）里显示。数据：data/classic_bg.zip（tools/build_classic_bg.py，数据包不用重下）。
# 2026-12-01 用户：「万花凤凰的进化背景是这样的」（神殿）。
BG_PREFIX = 'bg1_'
_CLASSIC_BG = None


def _classic_bg_zip():
    global _CLASSIC_BG
    if _CLASSIC_BG is None:
        import sys
        cands = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'classic_bg.zip')]
        if getattr(sys, '_MEIPASS', None):
            cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'data', 'classic_bg.zip'))
        _CLASSIC_BG = False
        for c in cands:
            if os.path.isfile(c):
                try:
                    _CLASSIC_BG = zipfile.ZipFile(c)
                    break
                except Exception:
                    pass
    return _CLASSIC_BG or None


def classic_bg(leader):
    """这位一代主战者的背景骨骼：(3.8 骨骼 dict, 图集文本, PIL RGBA 贴图) 或 None。"""
    from PIL import Image
    z = _classic_bg_zip()
    if not z:
        return None
    k = str(leader.get('id'))
    try:
        sk = json.loads(z.read(f'{k}/skel.json').decode('utf-8-sig'))
        at = z.read(f'{k}/skel.atlas').decode('utf-8-sig')
        im = Image.open(io.BytesIO(z.read(f'{k}/atlas.webp'))).convert('RGBA')
    except KeyError:
        return None
    return sk, at, im


def _weighted_offset(att, n_add):
    """加权顶点里的骨骼序号整体加 n_add（背景骨骼的骨骼排在人物骨骼后面）。"""
    t = att.get('type', 'region')
    v = att.get('vertices')
    if not v:
        return
    n = len(att.get('uvs', [])) // 2 if t == 'mesh' else att.get('vertexCount', 0)
    if len(v) == n * 2:
        return
    out, i = [], 0
    while i < len(v):
        c = int(v[i])
        out.append(c)
        for j in range(c):
            b, x, y, w = v[i + 1 + j * 4: i + 5 + j * 4]
            out += [int(b) + n_add, x, y, w]
        i += 1 + c * 4
    att['vertices'] = out


def merge_bg(d, bg38, s, ox, oy, src_of):
    """把一代背景骨骼（3.8 dict）并进已摆放好的人物骨骼 d（4.2 dict）：同样缩放 s、平移 (ox, oy)，
    骨骼/插槽/图片区域名字加 BG_PREFIX，插槽放在最底层、初始不显示；二代进化动作（10_extra_*）里按
    src_of[二代动作名] = 一代动作名 合并背景的同名动作，并让背景显示。返回加了几个插槽。"""
    import math
    P = BG_PREFIX
    bg = convert_skeleton(bg38, ())
    hide_background(bg, keep_bg=True)
    scale_skeleton(bg, s)
    bones_main = d['bones']
    root = bones_main[0]
    n_main = len(bones_main)
    rn = {b['name']: P + b['name'] for b in bg['bones']}
    for b in bg['bones']:
        b['name'] = rn[b['name']]
        if b.get('parent'):
            b['parent'] = rn[b['parent']]
    # 背景的根挂到人物的根下面：世界坐标 = 一代坐标 × s + (ox, oy)，扣掉人物根的初始变换
    broot = bg['bones'][0]
    a, b_, c, dd, rx, ry = _bone_mat(root)
    det = a * dd - b_ * c
    wx, wy = broot.get('x', 0.0) + ox, broot.get('y', 0.0) + oy
    px, py = wx - rx, wy - ry
    broot['x'] = round((dd * px - b_ * py) / det, 3)
    broot['y'] = round((-c * px + a * py) / det, 3)
    rr = math.degrees(math.atan2(c, a))
    if abs(rr) > 1e-6:
        broot['rotation'] = round(broot.get('rotation', 0.0) - rr, 4)
    broot['parent'] = root['name']
    bones_main += bg['bones']
    sl_ren = {sl['name']: P + sl['name'] for sl in bg.get('slots', [])}
    setup_att = {}
    for sl in bg.get('slots', []):
        sl['name'] = sl_ren[sl['name']]
        sl['bone'] = rn[sl['bone']]
        if sl.get('attachment'):
            setup_att[sl['name']] = sl.pop('attachment')       # 初始不显示（只在进化动作里显示）
    d['slots'] = bg.get('slots', []) + d.get('slots', [])
    for key in ('ik', 'transform', 'path', 'physics'):
        for cst in bg.get(key, []):
            cst['name'] = P + cst['name']
            if 'bones' in cst:
                cst['bones'] = [rn[x] for x in cst['bones']]
            if 'bone' in cst:
                cst['bone'] = rn[cst['bone']]
            if 'target' in cst:
                cst['target'] = sl_ren.get(cst['target']) if key == 'path' else rn.get(cst['target'], cst['target'])
            d.setdefault(key, []).append(cst)
    skins = d.setdefault('skins', [])
    for sk in bg.get('skins', []):
        dst = next((x for x in skins if x.get('name') == sk.get('name')), None)
        if dst is None:
            dst = next((x for x in skins if x.get('name') == 'default'), None)
        if dst is None:
            dst = {'name': 'default', 'attachments': {}}
            skins.insert(0, dst)
        for sn, atts in (sk.get('attachments') or {}).items():
            for an, att in atts.items():
                t = att.get('type', 'region')
                if t in ('region', 'mesh', 'linkedmesh'):
                    att['path'] = P + (att.get('path') or an)
                if t == 'clipping' and att.get('end'):
                    att['end'] = sl_ren.get(att['end'], att['end'])
                _weighted_offset(att, n_main)
            dst.setdefault('attachments', {})[sl_ren[sn]] = atts
    banims = bg.get('animations', {})
    tl_bone = lambda m: {rn.get(k, P + k): v for k, v in m.items()}  # noqa: E731
    n_added = 0
    for n, an in list(d.get('animations', {}).items()):
        if not n.startswith('10_extra'):
            continue
        ba = banims.get(src_of.get(n) or '') or {}
        an = d['animations'][n] = copy.deepcopy(an)
        if ba.get('bones'):
            an.setdefault('bones', {}).update(tl_bone(ba['bones']))
        if ba.get('slots'):
            an.setdefault('slots', {}).update({sl_ren[k]: v for k, v in ba['slots'].items() if k in sl_ren})
        for key in ('ik', 'transform', 'path', 'physics'):
            if ba.get(key):
                an.setdefault(key, {}).update({P + k: v for k, v in ba[key].items()})
        for skn, slots in (ba.get('attachments') or {}).items():
            dst = an.setdefault('attachments', {}).setdefault(skn if skn in {x.get('name') for x in skins} else 'default', {})
            for sn, v in slots.items():
                if sn in sl_ren:
                    dst[sl_ren[sn]] = dict(v)
        # 背景动作没管的插槽：从动作开头就显示初始的图
        st = an.setdefault('slots', {})
        for sn, att in setup_att.items():
            if 'attachment' not in st.get(sn, {}):
                st.setdefault(sn, {})['attachment'] = [{'time': 0, 'name': att}]
        n_added += 1
    return len(bg.get('slots', [])) if n_added else 0


def merge_bg_page(img, atlas_text, bg_img, bg_atlas, max_h=8192):
    """背景骨骼的贴图拼到人物贴图下面，背景图集的区域（名字加 BG_PREFIX）换算进人物图集的坐标系。
    返回 (新贴图, 新图集文本)。两边图集坐标都不一定等于贴图像素（按各自 size 换算）。"""
    from PIL import Image
    W1, H1 = img.size
    lines = atlas_text.replace('\r\n', '\n').rstrip('\n').split('\n')
    new_fmt = any(ln.startswith('bounds:') for ln in lines)
    blines = bg_atlas.replace('\r\n', '\n').split('\n')
    # 背景图集（一代是 3.8 的旧写法）：页尺寸 + 各区域
    bWa = bHa = None
    regions, cur = [], None
    for ln in blines:
        st = ln.strip()
        if not st:
            continue
        if ':' not in st:
            if st.endswith('.png'):
                continue
            cur = {'name': st}
            regions.append(cur)
            continue
        k, v = (x.strip() for x in st.split(':', 1))
        if cur is None:
            if k == 'size':
                bWa, bHa = (float(x) for x in v.split(','))
            continue
        cur[k] = v
    bW, bH = bg_img.size
    bWa, bHa = bWa or bW, bHa or bH
    k = min(1.0, W1 / bW)
    if H1 < max_h - 64 and H1 + 2 + bH * k > max_h:
        k = min(k, (max_h - H1 - 4) / bH)
    pw, ph = max(1, round(bW * k)), max(1, round(bH * k))
    newH = H1 + 2 + ph
    newH += -newH % 4
    canvas = Image.new('RGBA', (W1, newH), (0, 0, 0, 0))
    canvas.paste(img.convert('RGBA'), (0, 0))
    canvas.paste(bg_img.resize((pw, ph), Image.LANCZOS) if (pw, ph) != (bW, bH) else bg_img, (0, H1 + 2))
    ax, ay = 1.0, 1.0
    for i, ln in enumerate(lines):
        if ln.replace(' ', '').startswith('size:'):
            Wa, Ha = (float(v) for v in ln.split(':', 1)[1].split(','))
            ax, ay = Wa / W1, Ha / H1
            nh = round(newH * ay)
            lines[i] = f'size:{round(Wa)},{nh}' if new_fmt else f'size: {round(Wa)},{nh}'
            break
    fx, fy = (bW / bWa) * k * ax, (bH / bHa) * k * ay          # 背景图集单位 → 人物图集单位
    for r in regions:
        if 'bounds' in r:
            x, y, w, h = (float(v) for v in r['bounds'].split(','))
        else:
            x, y = (float(v) for v in r.get('xy', '0,0').split(','))
            w, h = (float(v) for v in r.get('size', '0,0').split(','))
        if 'orig' in r:
            ow, oh = (float(v) for v in r['orig'].split(','))
        elif 'offsets' in r:
            ow, oh = (float(v) for v in r['offsets'].split(',')[2:4])
        else:
            ow, oh = w, h
        if 'offset' in r:
            offx, offy = (float(v) for v in r['offset'].split(','))
        elif 'offsets' in r:
            offx, offy = (float(v) for v in r['offsets'].split(',')[:2])
        else:
            offx = offy = 0.0
        rot = r.get('rotate', 'false')
        nx, ny = round(x * fx), round((H1 + 2) * ay + y * fy)
        nw, nh_ = max(1, round(w * fx)), max(1, round(h * fy))
        now, noh = max(1, round(ow * fx)), max(1, round(oh * fy))
        nox, noy = round(offx * fx), round(offy * fy)
        name = BG_PREFIX + r['name']
        if new_fmt:
            lines += [name, f'bounds:{nx},{ny},{nw},{nh_}']
            if (now, noh, nox, noy) != (nw, nh_, 0, 0):
                lines.append(f'offsets:{nox},{noy},{now},{noh}')
            if rot not in ('false', '0'):
                lines.append(f'rotate:{"90" if rot == "true" else rot}')
        else:
            lines += [name, f'  rotate: {rot}', f'  xy: {nx}, {ny}', f'  size: {nw}, {nh_}', f'  orig: {now}, {noh}',
                      f'  offset: {nox}, {noy}', f'  index: {r.get("index", "-1")}']
    return canvas, '\n'.join(lines) + '\n'



# ------------------------------------------------------------------ 一代专属进化粒子特效
# 一代豪华皮肤进化时同时生成 effect_skn_class_<id>_1..N（Unity 粒子：羽毛、闪光、光晕……），各自用启动延迟卡点。
# 打包时模拟 Unity 粒子烘焙成逐帧数据（tools/build_classic_pfx.py → data/classic_pfx.zip，坐标是一代骨骼单位），
# 替换时按人物摆放（缩放 s、平移 ox/oy）换算，用 graft_fx 加进二代进化动作（10_extra_*）。2026-12-01 用户：「粒子特效也加上」。
_CLASSIC_PFX = None


def _classic_pfx_zip():
    global _CLASSIC_PFX
    if _CLASSIC_PFX is None:
        import sys
        cands = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'classic_pfx.zip')]
        if getattr(sys, '_MEIPASS', None):
            cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'data', 'classic_pfx.zip'))
        _CLASSIC_PFX = False
        for c in cands:
            if os.path.isfile(c):
                try:
                    _CLASSIC_PFX = zipfile.ZipFile(c)
                    break
                except Exception:
                    pass
    return _CLASSIC_PFX or None


def classic_pfx(leader, place, anim_names, cutin_box=None):
    """→ (fx dict, 贴图页 PIL 预乘) 或 None。place = (s, ox, oy)：一代骨骼坐标 → 摆放后的坐标。"""
    from PIL import Image
    z = _classic_pfx_zip()
    if not z:
        return None
    k = str(leader.get('id'))
    try:
        fx = json.loads(z.read(f'{k}.json'))
        page = Image.open(io.BytesIO(z.read(f'{k}.webp'))).convert('RGBA')
    except KeyError:
        return None
    if fx.get('cam_space'):
        if cutin_box:
            cx, cy, w_cutin = cutin_box
            s, ox, oy = w_cutin / 1024.0, cx, cy
        else:
            s, ox, oy = place
        for an in fx['anims'].values():
            for tr in an['tracks'].values():
                tr['m'] = [[m[0] * s, m[1] * s, m[2] * s, m[3] * s, m[4] * s + ox, m[5] * s + oy] for m in tr['m']]
        fx['alias'] = {n: 'evo' for n in anim_names if n.startswith('10_extra')}
        return fx, page
    if str((leader.get('battle') or {}).get('is_3D', '0')) == '1':
        return None              # 赛马娘：一代是 3D 模型，未按镜头投影的特效应跳过
    s, ox, oy = place
    for an in fx['anims'].values():
        for tr in an['tracks'].values():
            tr['m'] = [[m[0] * s, m[1] * s, m[2] * s, m[3] * s, m[4] * s + ox, m[5] * s + oy] for m in tr['m']]
    fx['alias'] = {n: 'evo' for n in anim_names if n.startswith('10_extra')}
    return fx, page


def _anim_duration(a):
    """JSON 动画里最大的时间点（秒）。"""
    best = 0.0

    def walk(x):
        nonlocal best
        if isinstance(x, dict):
            t = x.get('time')
            if isinstance(t, (int, float)):
                best = max(best, float(t))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(a)
    return best


def inject_wb_events(skel, wb_skel, zero_evo=False):
    """二代主战者的语音靠骨骼动画里的事件触发（动作播到某处发出 1_JP/dx_btl_<ID>_03_1_jpn，游戏再播 Wwise 语音）。
    一代骨骼里只有一代自己的 vo_* 事件，游戏不认，换成一代模型后表情、进化等全都没声音（2026-11-30 实测）。
    这里把目标皮肤二代骨骼里每个动作的语音事件（日语、英语各一个）原样搬进一代骨骼的同名动作：
    时间用一代这个动作原来语音事件的时间（和一代的口型对得上），没有就用二代的时间（不超过动作长度）；一代的 vo_* 事件去掉。
    wb_skel 是 4.2 二进制骨骼（读不出来就什么都不做）。返回搬进来的事件关键帧个数。"""
    from . import spine
    try:
        defs, per = spine.voice_events(wb_skel)
    except Exception:
        return 0
    used = {k['name'] for ks in per.values() for k in ks}
    if not used:
        return 0
    import copy
    n = 0
    anims = skel.get('animations') or {}
    # 几个二代动作常共用一代同一个动画对象（受伤 1～5 都借一代的受伤动画）：先记下一代语音事件的时间，再拆成各自一份
    t_old = {id(a): min((float(e.get('time', 0)) for e in a.get('events') or []), default=None) for a in anims.values()}
    seen = set()
    for an in list(anims):
        a = anims[an]
        t_cls = t_old.get(id(a))
        if id(a) in seen:
            a = anims[an] = copy.deepcopy(a)
        seen.add(id(a))
        a.pop('events', None)
        wb = per.get(an) or []
        if not wb:
            continue
        dur = _anim_duration(a)
        t0 = min(k['time'] for k in wb)
        evs = []
        for k in wb:
            t = (t_cls + (k['time'] - t0)) if t_cls is not None else k['time']      # 日/英两个事件之间的相对间隔保持
            if zero_evo and an.startswith('10_extra'):
                # 有专属进化音效：进化语音事件挪到动作开头（音效从进化一开始就响，台词在语音包里按原时间往后挪，见 evo_voice_delay）
                t = k['time'] - t0
            if dur:
                t = min(t, dur)
            e = {'time': round(max(t, 0.0), 4), 'name': k['name']}
            if k.get('volume', 1.0) != 1.0:
                e['volume'] = k['volume']
            if k.get('balance', 0.0):
                e['balance'] = k['balance']
            evs.append(e)
        a['events'] = sorted(evs, key=lambda e: e['time'])
        n += len(evs)
    skel['events'] = {d['name']: {'int': d['int'], 'float': d['float'], 'string': d['string'] or '',
                                  **({'audio': d['audio'], 'volume': d.get('volume', 1.0), 'balance': d.get('balance', 0.0)}
                                     if d['audio'] is not None else {})}
                      for d in defs if d['name'] in used}
    return n


def texfit_flags(env):
    from . import texfit
    return texfit._flags(env)


# ------------------------------------------------------------------ 图片类资源
def _full_rect_sprite(tt):
    """把 Sprite 的网格换成覆盖整块区域的矩形（原来贴着人物轮廓的紧密网格会把新人物裁掉）。不支持返回 None。"""
    import struct
    from . import texfit
    rd = tt['m_RD']
    vd = rd['m_VertexData']
    chans = vd['m_Channels']
    if not chans or chans[0]['dimension'] < 2 or chans[0]['format'] != 0 or tt['m_SpriteAtlas']['m_PathID']:
        return None
    strides = {}
    for c in chans:
        if c['dimension']:
            size = texfit._VFMT_SIZE.get(c['format'])
            if size is None:
                return None
            strides[c['stream']] = max(strides.get(c['stream'], 0), c['offset'] + size * c['dimension'])
    n = 4
    starts, pos = {}, 0
    for st in sorted(strides):
        pos = (pos + 15) // 16 * 16
        starts[st] = pos
        pos += strides[st] * n
    raw = bytearray(pos)
    ppu = tt['m_PixelsToUnits']
    r = tt['m_Rect']
    w, h = r['width'] / ppu, r['height'] / ppu
    px, py = tt['m_Pivot']['x'], tt['m_Pivot']['y']
    x0, x1, y0, y1 = -px * w, (1 - px) * w, -py * h, (1 - py) * h
    p = chans[0]
    for i, (x, y) in enumerate(((x0, y1), (x1, y1), (x0, y0), (x1, y0))):
        off = starts[p['stream']] + i * strides[p['stream']] + p['offset']
        struct.pack_into('<3f' if p['dimension'] >= 3 else '<2f', raw, off, *((x, y, 0.0) if p['dimension'] >= 3 else (x, y)))
    out = copy.deepcopy(tt)
    ro = out['m_RD']
    ro['m_VertexData']['m_VertexCount'] = n
    ro['m_VertexData']['m_DataSize'] = bytes(raw) if isinstance(vd['m_DataSize'], (bytes, bytearray)) else list(raw)
    ib = struct.pack('<6H', 0, 1, 2, 2, 1, 3)
    ro['m_IndexBuffer'] = ib if isinstance(rd['m_IndexBuffer'], (bytes, bytearray)) else list(ib)
    sm = copy.deepcopy(rd['m_SubMeshes'][0])
    sm.update(firstByte=0, indexCount=6, topology=0, baseVertex=0, firstVertex=0, vertexCount=n)
    if 'localAABB' in sm:
        sm['localAABB'] = {'m_Center': {'x': (x0 + x1) / 2, 'y': (y0 + y1) / 2, 'z': 0.0},
                           'm_Extent': {'x': (x1 - x0) / 2, 'y': (y1 - y0) / 2, 'z': 0.0}}
    ro['m_SubMeshes'] = [sm]
    ro['settingsRaw'] = rd['settingsRaw'] & ~0x40          # 网格类型：紧密 → 整块矩形
    tr = rd['textureRect']
    ro['textureRect'] = {**tr, 'x': r['x'], 'y': r['y'], 'width': r['width'], 'height': r['height']}
    ro['textureRectOffset'] = {'x': 0.0, 'y': 0.0}
    if 'm_PhysicsShape' in out:
        out['m_PhysicsShape'] = []
    return out


def paint_bundle(data_a, make_image, bits=0, scale=1.0):
    """make_image(纹理名, 宽, 高) → 直通透明度的 PIL RGBA 图（尺寸等于宽高）或 None（这张不换）。
    纹理尺寸、格式不变；用到这张纹理的紧密网格 Sprite 改成整块矩形。
    放不进原文件时的后备办法：scale < 1 贴图降分辨率（Sprite 区域按比例换算，游戏里显示大小不变）；
    bits > 0 每通道只留这么多位（会出现色带，最后才用）。"""
    import UnityPy
    from . import texfit
    env = UnityPy.load(data_a)
    by_tex = texfit._sprites_by_texture(env)
    todo = []
    for o in env.objects:
        if o.type.name != 'Texture2D':
            continue
        t = o.read()
        if getattr(make_image, 'needs_orig', False):
            img = make_image(t.m_Name, t.m_Width, t.m_Height, lambda t=t: t.image)
        else:
            img = make_image(t.m_Name, t.m_Width, t.m_Height)
        if img is None:
            continue
        img = img.convert('RGBA')
        if img.size != (t.m_Width, t.m_Height):
            img = img.resize((t.m_Width, t.m_Height))
        W, H = t.m_Width, t.m_Height
        w, h = W, H
        sprites = by_tex.get(o.path_id, [])
        if scale < 1 and sprites:
            w, h = max(4, round(W * scale / 4) * 4), max(4, round(H * scale / 4) * 4)
        for so in sprites:
            tt = so.read_typetree()
            if tt['m_RD']['settingsRaw'] & 0x40 and tt['m_RD']['m_VertexData']['m_VertexCount'] > 4:
                tt = _full_rect_sprite(tt) or tt
            if (w, h) != (W, H):
                sc = texfit._transplant_sprite(tt, tt, (W, H), (w, h), (W, H))
                if sc is None:
                    w, h = W, H              # 换算不了就不降分辨率
                else:
                    tt = sc
            so.save_typetree(tt)
        if (w, h) != (W, H):
            from PIL import Image as _I
            img = img.resize((w, h), _I.LANCZOS)
        if bits:
            img = texfit.posterize(img, bits)
        todo.append((t, img, False))
    if not todo:
        return None
    _set_textures(env, todo)
    return env.file.save(packer=texfit_flags(env))


def _alpha_box(img):
    bb = img.getchannel('A').point(lambda v: 255 if v > 24 else 0).getbbox()
    return bb or (0, 0, img.width, img.height)


def _crop(img, box, out_wh, fill=(0, 0, 0, 0)):
    """按 box（可超出原图）裁剪并缩放到 out_wh；大图（如入场立绘）自动防暗边并做温和保锐。"""
    from PIL import Image, ImageFilter
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    canvas = Image.new('RGBA', (x1 - x0, y1 - y0), fill)
    canvas.paste(img, (-x0, -y0))            # 背景全透明，直接复制像素（带透明度）
    if max(out_wh) >= 512 and fill == (0, 0, 0, 0):
        rgba = canvas.convert('RGBA')
        rgb = _bleed_rgb(rgba, radii=(1, 2, 4)).resize(out_wh, Image.LANCZOS)
        rgb = rgb.filter(ImageFilter.UnsharpMask(radius=0.8, percent=35, threshold=2))
        alpha = rgba.getchannel('A').resize(out_wh, Image.LANCZOS)
        r, g, b = rgb.split()
        return Image.merge('RGBA', (r, g, b, alpha))
    return canvas.resize(out_wh, Image.LANCZOS)


def portrait_crop(base, out_wh, head_ratio, top_pad=0.06, cx_bias=0.0):
    """从一代全身立绘（透明背景）裁人物上半身：头顶留 top_pad，画面高度 = 人物高 × head_ratio。
    Q 版、小动物（乌萨奇等）人物矮、头占比大，裁上半身只剩耳朵或半张脸：整只放进画面（上下各留一点边）。"""
    x0, y0, x1, y1 = _alpha_box(base)
    bh = y1 - y0
    ow, oh = out_wh
    if bh < FULL_FIGURE * base.height / 1024:
        h = bh * (1 + 2 * top_pad)
        w = h * ow / oh
        if w < (x1 - x0) * 1.04:                  # 横向也要放得下（竖长的图）
            w = (x1 - x0) * 1.04
            h = w * oh / ow
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        return _crop(base, (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), out_wh)
    h = bh * head_ratio
    w = h * ow / oh
    cx = (x0 + x1) / 2 + cx_bias * w
    top = y0 - h * top_pad
    return _crop(base, (cx - w / 2, top, cx + w / 2, top + h), out_wh)


def cover(img, out_wh):
    """等比缩放铺满 out_wh，居中裁掉多余部分。"""
    from PIL import Image
    ow, oh = out_wh
    s = max(ow / img.width, oh / img.height)
    im = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    l, t = (im.width - ow) // 2, (im.height - oh) // 2
    return im.crop((l, t, l + ow, t + oh))


def contain(img, out_wh):
    """等比缩放放进 out_wh，四周透明。"""
    from PIL import Image
    ow, oh = out_wh
    s = min(ow / img.width, oh / img.height)
    im = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    c = Image.new('RGBA', out_wh, (0, 0, 0, 0))
    c.alpha_composite(im, ((ow - im.width) // 2, (oh - im.height) // 2))
    return c


def image_for(asset_name, leader, pack):
    """二代某个图片资源该画什么：返回 make_image 函数（给 paint_bundle 用），不认识的资源返回 None。"""
    f = leader['files']
    get = lambda k: pack.image(f[k]) if k in f else None  # noqa: E731
    n = asset_name

    def maker(fn):
        def mk(tex, w, h):
            try:
                return fn(w, h)
            except Exception:
                return None
        return mk
    def by_face(kind, head_ratio, top_pad=0.06):
        """按脸定位裁全身立绘；Q 版、找不到脸的，用以前按人物高度裁的办法。"""
        def fn(w, h):
            base = get('base')
            face = None if is_chibi(leader, pack) else leader_face(leader, pack)
            if not face:
                return portrait_crop(base, (w, h), head_ratio, top_pad)
            if kind == 'deck':
                return deck_char(base, face, (w, h))
            return face_crop(base, face, (w, h), FACE_LAYOUT[kind])
        return fn
    if '/LeaderSkinLow/' in n:                         # 战斗低配模式的静态立绘（胸像）
        return maker(by_face('low', 0.55))
    if '/LeaderSkinVs' in n:                           # 匹配界面左侧立绘（近景）
        return maker(by_face('vs', 0.56))
    if '/utx_pict_leader_' in n:                       # 职业/主战者选择的大立绘
        return maker(by_face('pict', 0.75, 0.03))
    if n.endswith('_char') and '/Deck/' in n:          # 卡组横幅里的人物
        return maker(by_face('deck', 0.36, 0.03))
    if '/utx_btn_class_leader_' in n or '/utx_btn_vs_leader_' in n:
        return maker(lambda w, h: get('head').resize((w, h)))
    if '/utx_btn_leader_skin_' in n:
        return maker(lambda w, h: contain(get('profile') or get('head'), (w, h)))
    if '/LeaderSkinThumbnail/' in n or '/LeaderSkinHologram/' in n or '/ShopLeaderSkinThumbnail/' in n:
        return maker(lambda w, h: cover(get('profile') or get('head'), (w, h)))
    if n.startswith('Card/Header/log_leader_'):
        return maker(lambda w, h: cover(get('log'), (w, h)) if 'log' in f else None)
    if '/HeroEmblem/' in n:                            # 自走棋的玩家头像（圆形大头）
        return maker(by_face('emblem', 0.3, 0.05))
    return None


# ------------------------------------------------------------------ 一代主战者战斗边框 & 进化点边框
# 从一代资源提取并重绘贴合二代圆形轮廓的边框包（tools/build_classic_frames.py → data/classic_frames.zip）
CLASSIC_FRAME_KEYS = frozenset({
    '3301', '3302', '3303', '3304', '3306', '3307', '3315', '3328',
    '3901', '3903', '3904', '3905', '3906', '3912', '3917', '3918',
    '4002', '4201', '4413', '4601', '4602', '4603', '4604', '4606',
    '4607', '4608', '4615',
})
# 赛马娘（3601..3608, 3617）：3D 转 2D 的效果还在优化，暂时从可选里移除（2026-12-04 用户要求，界面上有黄色提醒）。
# 列表里不显示、已存的方案不生效（下次替换会把之前换上的赛马娘还原）。优化好之后把这里清空即可。
UMA_IDS = frozenset({'3601', '3602', '3603', '3604', '3605', '3606', '3607', '3608', '3617'})
EXCLUDED_IDS = UMA_IDS
_FRAME_ZIP_LOCK = None


def frame_key(cid: str) -> str:
    """一代主战者编号 → 边框资源键（专用边框 / 赛马娘 uma / 三丽鸥 sn / 通用框 default）。"""
    cid = str(cid or '')
    if cid in CLASSIC_FRAME_KEYS:
        return cid
    if cid.startswith('36'):
        return 'uma'
    if cid.startswith('43'):
        return 'sn'
    return 'default'


def _classic_frames_zip():
    """查找随工具打包的一代边框包 data/classic_frames.zip；没有时返回 None。"""
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [os.path.join(here, 'data', 'classic_frames.zip')]
    if getattr(sys, '_MEIPASS', None):
        cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'data', 'classic_frames.zip'))
    return next((p for p in cands if os.path.isfile(p)), None)


def _read_frame_asset(subpath: str):
    """从 classic_frames.zip 读出一张 RGBA Image；失败返回 None。"""
    import io
    import threading
    import zipfile
    from PIL import Image
    global _FRAME_ZIP_LOCK
    if _FRAME_ZIP_LOCK is None:
        _FRAME_ZIP_LOCK = threading.Lock()
    zp = _classic_frames_zip()
    if not zp:
        return None
    with _FRAME_ZIP_LOCK:
        try:
            with zipfile.ZipFile(zp, 'r') as zf:
                if subpath not in zf.namelist():
                    return None
                return Image.open(io.BytesIO(zf.read(subpath))).convert('RGBA')
        except Exception:
            return None


def _bilinear_rgba(arr, sx, sy):
    import numpy as np
    h, w = arr.shape[:2]
    valid = (sx >= 0) & (sx <= w - 1) & (sy >= 0) & (sy <= h - 1)
    sx_c = np.clip(sx, 0, w - 1)
    sy_c = np.clip(sy, 0, h - 1)
    x0 = np.floor(sx_c).astype(np.int32)
    y0 = np.floor(sy_c).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    wx = (sx_c - x0)[..., None]
    wy = (sy_c - y0)[..., None]
    af = arr.astype(np.float32)
    rgb = af[..., :3] * (af[..., 3:4] / 255.0)
    pre = np.concatenate([rgb, af[..., 3:4]], axis=-1)
    c = (pre[y0, x0] * (1 - wx) * (1 - wy) +
         pre[y0, x1] * wx * (1 - wy) +
         pre[y1, x0] * (1 - wx) * wy +
         pre[y1, x1] * wx * wy)
    c[~valid] = 0.0
    out = np.zeros_like(c)
    a = c[..., 3:4]
    out[..., :3] = np.where(a > 1e-3, c[..., :3] / (np.maximum(a, 1e-3) / 255.0), 0.0)
    out[..., 3:4] = a
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _wrap_evo_bezel(frame_im, orig_im, is_super: bool, dim: bool):
    """用同一张重绘后的一代圆形主战者边框（500x480）包住二代进化点/超进化点中央光球。"""
    import numpy as np
    from PIL import Image
    w, h = orig_im.size
    orb = np.array(orig_im.convert('RGBA'), dtype=np.uint8)
    cx, cy = w * 0.5, h * 0.5
    if is_super:
        r_orb = h * (42.0 / 136.0)
        r_out = h * (63.0 / 136.0)
    else:
        r_orb = min(w, h) * (35.0 / 116.0)
        r_out = min(w, h) * (53.5 / 116.0)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dist = np.hypot(xx - cx, yy - cy)
    orb_mask = np.clip((r_orb + 2.5 - dist) / 3.0, 0.0, 1.0)
    orb[..., 3] = np.round(orb[..., 3].astype(np.float32) * orb_mask).astype(np.uint8)

    fr = np.array(frame_im.convert('RGBA'), dtype=np.uint8)
    theta = np.arctan2(yy - cy, xx - cx)
    r_sv2_in = (206.0 * 195.0) / np.sqrt((195.0 * np.cos(theta)) ** 2 + (206.0 * np.sin(theta)) ** 2)
    t_band = (dist - (r_orb - 1.5)) / max(8.0, (r_out - (r_orb - 1.5)))
    r_f = r_sv2_in + t_band * 40.0
    sx = 250.0 + r_f * np.cos(theta)
    sy = 240.0 + r_f * np.sin(theta)
    bez = _bilinear_rgba(fr, sx, sy)
    bez_mask = np.clip((dist - (r_orb - 3.0)) / 2.5, 0.0, 1.0)
    bez[..., 3] = np.round(bez[..., 3].astype(np.float32) * bez_mask).astype(np.uint8)
    if dim:
        bez[..., :3] = np.round(bez[..., :3].astype(np.float32) * 0.62).astype(np.uint8)
    return Image.alpha_composite(Image.fromarray(orb, 'RGBA'), Image.fromarray(bez, 'RGBA'))


def frame_image_for(asset_name: str, cid: str):
    """为一代主战者的战斗边框、遮罩、进化点/超进化点框及法线贴图生成替换画笔；未启用边框包或无关资源返回 None。"""
    if not _classic_frames_zip():
        return None
    fk = frame_key(cid)
    n = asset_name
    if n.endswith('_nm') and n.startswith('UI/LeaderSkinFrame/utx_base_btl_'):
        def mk_nm(tex, w, h):
            from PIL import Image
            return Image.new('RGBA', (w, h), (255, 128, 128, 128))
        return mk_nm
    if re.match(r'^UI/LeaderSkinFrame/utx_base_btl_leader_\d+$', n):
        def mk_leader(tex, w, h):
            from PIL import Image
            im = _read_frame_asset(f'leader/{fk}.png') or _read_frame_asset('leader/default.png')
            return im.resize((w, h), Image.Resampling.LANCZOS) if im else None
        return mk_leader
    if re.match(r'^Battle/Textures/LeaderSkin/Mask/utx_encampment_mask_\d+$', n):
        def mk_mask(tex, w, h):
            from PIL import Image
            im = _read_frame_asset('mask.png')
            return im.resize((w, h), Image.Resampling.LANCZOS) if im else None
        return mk_mask
    m = re.match(r'^UI/LeaderSkinFrame/utx_base_btl_evo_frame_\d+_(super_)?(active|disable)$', n)
    if m:
        is_super = bool(m.group(1))
        dim = m.group(2) == 'disable'

        def mk_evo(tex, w, h, orig_fn=None):
            im = _read_frame_asset(f'leader/{fk}.png') or _read_frame_asset('leader/default.png')
            if not im or orig_fn is None:
                return None
            return _wrap_evo_bezel(im, orig_fn(), is_super, dim)
        mk_evo.needs_orig = True
        return mk_evo
    return None


# ------------------------------------------------------------------ 语音
# 二代对战语音包 dx_btl_<id> 的事件（Play_dx_btl_<id>_NN_k）→ 一代台词表的表情编号（emotion_id），按顺序取第一个有语音的。
# 一代：1 打招呼 2 感谢 3 道歉 4 称赞 5 惊讶 6 困惑 8 挑衅 12~14 对战中台词 15 败北 16 投降 17~19 进化 20~24 受伤 25~27 其它
VOICE_MAP = {
    '01_1': [20], '01_2': [21, 20], '01_3': [22, 20], '01_4': [23, 21], '01_5': [24, 22],
    '02_1': [15], '02_2': [16, 15],
    '03_1': [1], '04_1': [2], '05_1': [4], '06_1': [3], '07_1': [5], '08_1': [6], '09_1': [8],
    '10_1': [17], '10_2': [18, 17], '10_3': [19, 17],
    # 胜利（11_result_win）：一代的胜利台词没写进台词表（没有文字），是 14 号语音（用户确认巴巴洛丝的胜利台词是「真不愧是我」；
    # 圣辉女剑士 3917 的写法「普通:进化」里 14 号和败北/投降一样两种形态都有，12、13 号只有普通形态 → 14 号是进化后也会说的胜利）。
    # 以前对到 25（待机闲聊）/ 4（称赞对手）都不对。没有 14 号退到第三句进化台词。2026-12-01
    '11_1': [14, 19, 8], '12_1': [12], '13_1': [13], '14_1': [14],
}
# 语音写成 Wwise 的 ADPCM（PTADPCM，fmt 标记 0x8311，插件 0x20001，放在银行内存里），照抄游戏里现成的 ADPCM 音频：
# 每帧 36 字节 = 两个 16 位历史采样 + 1 字节表序号 + 31 字节（62 个 4 位码，低 4 位先），一帧 64 个采样；
# 新采样 = 表[序号][码].步长 + 2×前一个 − 前两个。表和解码流程见 vgmstream 的 ptadpcm_decoder.c，已用游戏原生音频验证。
# 为什么不用 PCM：PCM 比原来的 Vorbis 大 4 倍，语音包放不进原文件大小；游戏按索引里登记的大小读文件，变大的语音包整包无声。
ADPCM_PLUGIN = 0x00020001
PT_FRAME = 36
PT_SAMPLES = 2 + (PT_FRAME - 5) * 2                    # 64
_PT_TABLE = [
    [(-14, 2), (-10, 2), (-7, 1), (-5, 1), (-3, 0), (-2, 0), (-1, 0), (0, 0), (0, 0), (1, 0), (2, 0), (3, 0), (5, 1), (7, 1), (10, 2), (14, 2)],
    [(-28, 3), (-20, 3), (-14, 2), (-10, 2), (-7, 1), (-5, 1), (-3, 1), (-1, 0), (1, 0), (3, 1), (5, 1), (7, 1), (10, 2), (14, 2), (20, 3), (28, 3)],
    [(-56, 4), (-40, 4), (-28, 3), (-20, 3), (-14, 2), (-10, 2), (-6, 2), (-2, 1), (2, 1), (6, 2), (10, 2), (14, 2), (20, 3), (28, 3), (40, 4), (56, 4)],
    [(-112, 5), (-80, 5), (-56, 4), (-40, 4), (-28, 3), (-20, 3), (-12, 3), (-4, 2), (4, 2), (12, 3), (20, 3), (28, 3), (40, 4), (56, 4), (80, 5), (112, 5)],
    [(-224, 6), (-160, 6), (-112, 5), (-80, 5), (-56, 4), (-40, 4), (-24, 4), (-8, 3), (8, 3), (24, 4), (40, 4), (56, 4), (80, 5), (112, 5), (160, 6), (224, 6)],
    [(-448, 7), (-320, 7), (-224, 6), (-160, 6), (-112, 5), (-80, 5), (-48, 5), (-16, 4), (16, 4), (48, 5), (80, 5), (112, 5), (160, 6), (224, 6), (320, 7), (448, 7)],
    [(-896, 8), (-640, 8), (-448, 7), (-320, 7), (-224, 6), (-160, 6), (-96, 6), (-32, 5), (32, 5), (96, 6), (160, 6), (224, 6), (320, 7), (448, 7), (640, 8), (896, 8)],
    [(-1792, 9), (-1280, 9), (-896, 8), (-640, 8), (-448, 7), (-320, 7), (-192, 7), (-64, 6), (64, 6), (192, 7), (320, 7), (448, 7), (640, 8), (896, 8), (1280, 9), (1792, 9)],
    [(-3584, 10), (-2560, 10), (-1792, 9), (-1280, 9), (-896, 8), (-640, 8), (-384, 8), (-128, 7), (128, 7), (384, 8), (640, 8), (896, 8), (1280, 9), (1792, 9), (2560, 10), (3584, 10)],
    [(-7168, 11), (-5120, 11), (-3584, 10), (-2560, 10), (-1792, 9), (-1280, 9), (-768, 9), (-256, 8), (256, 8), (768, 9), (1280, 9), (1792, 9), (2560, 10), (3584, 10), (5120, 11), (7168, 11)],
    [(-14336, 11), (-10240, 11), (-7168, 11), (-5120, 11), (-3584, 10), (-2560, 10), (-1536, 10), (-512, 9), (512, 9), (1536, 10), (2560, 10), (3584, 10), (5120, 11), (7168, 11), (10240, 11), (14336, 11)],
    [(-28672, 11), (-20480, 11), (-14336, 11), (-10240, 11), (-7168, 11), (-5120, 11), (-3072, 11), (-1024, 10), (1024, 10), (3072, 11), (5120, 11), (7168, 11), (10240, 11), (14336, 11), (20480, 11), (28672, 11)],
]
_PT_STEPS = [[s for s, _ in row] for row in _PT_TABLE]     # 每行的步长按码值升序


def pt_encode(x):
    """int16 单声道采样（list 或 ndarray）→ PTADPCM 数据（36 字节一帧）。每个采样挑预测误差最小的码（步长升序，二分找）。"""
    import bisect
    import struct
    x = [int(v) for v in x]
    n = len(x)
    frames = max(1, -(-n // PT_SAMPLES))
    x += [0] * (frames * PT_SAMPLES - n)
    out = bytearray()
    idx = 0
    for f in range(frames):
        base = f * PT_SAMPLES
        h2, h1 = x[base], x[base + 1]
        frame = bytearray(struct.pack('<hhB', h2, h1, idx))
        nib = []
        for k in range(base + 2, base + PT_SAMPLES):
            pred = 2 * h1 - h2
            steps = _PT_STEPS[idx]
            want = x[k] - pred
            j = bisect.bisect_left(steps, want)
            if j == 16 or (j > 0 and want - steps[j - 1] <= steps[j] - want):
                j -= 1
            # 算上解码端的截断（clamp16），可能要换邻近的码
            best, be = j, None
            for c in (j - 1, j, j + 1):
                if 0 <= c < 16:
                    v = steps[c] + pred
                    v = -32768 if v < -32768 else 32767 if v > 32767 else v
                    e = abs(x[k] - v)
                    if be is None or e < be:
                        best, be = c, e
            v = steps[best] + pred
            v = -32768 if v < -32768 else 32767 if v > 32767 else v
            idx = _PT_TABLE[idx][best][1]
            h2, h1 = h1, v
            nib.append(best)
        for i in range(0, len(nib), 2):
            frame.append(nib[i] | (nib[i + 1] << 4))
        out += frame
    return bytes(out)


def pt_decode(data):
    """PTADPCM → int16 列表（自检/测试用，流程同 vgmstream）。"""
    import struct
    out = []
    for b in range(0, len(data) - PT_FRAME + 1, PT_FRAME):
        h2, h1 = struct.unpack_from('<hh', data, b)
        idx = min(data[b + 4], 11)
        out += [h2, h1]
        for i in range((PT_FRAME - 5) * 2):
            byte = data[b + 5 + i // 2]
            st, idx = _PT_TABLE[idx][(byte >> 4) if i & 1 else (byte & 15)]
            v = st + 2 * h1 - h2
            v = -32768 if v < -32768 else 32767 if v > 32767 else v
            h2, h1 = h1, v
            out.append(v)
    return out


def make_wem(x, sr):
    """int16 单声道采样 → Wwise ADPCM 的 wem（块布局照抄游戏原生的：fmt 28 字节、hash、data 从第 80 字节开始）。
    返回 (wem, 缓存 ID)：缓存 ID 是 hash 块的前 4 字节，声音对象里要填同一个值。"""
    import hashlib
    import struct
    data = pt_encode(x)
    n = len(x)
    fmt = struct.pack('<HHIIHHHHII', 0x8311, 1, sr, sr * PT_FRAME // PT_SAMPLES, PT_FRAME, 4, 10, 0, 0x4101, n)
    h = hashlib.md5(data).digest()
    body = (b'WAVE' + b'fmt ' + struct.pack('<I', len(fmt)) + fmt + b'hash' + struct.pack('<I', 16) + h
            + b'data' + struct.pack('<I', len(data)) + data)
    return b'RIFF' + struct.pack('<I', len(body)) + body, struct.unpack('<I', h[:4])[0]


def _resample(y, sr, rate):
    """float 单声道 → 新采样率（频域截断/补零，带限，不依赖 scipy）。两头补零减少首尾的环绕失真。"""
    import numpy as np
    if rate == sr:
        return y
    pad = 256
    z = np.concatenate([np.zeros(pad), y, np.zeros(pad)])
    n2 = max(1, int(round(len(z) * rate / sr)))
    Y = np.fft.rfft(z)
    m = n2 // 2 + 1
    Y2 = np.zeros(m, complex)
    k = min(m, len(Y))
    Y2[:k] = Y[:k]
    out = np.fft.irfft(Y2, n2) * (n2 / len(z))
    p2 = int(round(pad * rate / sr))
    return out[p2:len(out) - p2]


EVO_SE_GAIN = 1.4


def evo_voice_delay(leader, pack):
    """{二代进化语音编号 k: 一代进化动作里台词开口的时间（秒）}。专属进化音效从进化一开始就播（和一代一样），
    台词要在语音包里往后挪这么多（骨骼里的进化语音事件挪到了动作开头，见 inject_wb_events 的 zero_evo）。"""
    try:
        sv1 = json.loads(pack.read(leader['files']['skel']).decode('utf-8-sig'))
    except Exception:
        return {}
    have = set(sv1.get('animations', {}))
    out = {}
    for k in (1, 2, 3):
        a = anim_source(f'10_extra_a{k}', have, leader.get('emote'))
        evs = (sv1['animations'].get(a) or {}).get('events') or [] if a else []
        ts = [float(e.get('time', 0)) for e in evs]
        out[str(k)] = min(ts) if ts else 0.0
    return out


def shrink_voice_pck(data, limit, log=None):
    """普通换皮的语音包（来源换成目标名字后的 .pck）比原文件大时：把里面流式的 Wwise Vorbis 语音解码，
    按原文件大小从高往低挑采样率，重编成 ADPCM 放进银行内存（和一代语音同一套写法），一句不删。
    返回 (新的 pck, 采样率) 或 None（解不了码、或最低档也放不下）。"""
    import struct
    import numpy as np
    from . import wwise, wwvorbis
    pk = wwise.Pck(data)
    streamed = {s['id']: s['payload'] for s in pk.sounds}
    refs = []                                    # [(银行序号, {声音对象: 媒体 ID})]
    for bi, bk in enumerate(pk.banks):
        hirc = next((b for t, b in wwise.bnk_sections(bk['payload']) if t == b'HIRC'), None)
        if hirc is None:
            continue
        m = {}
        for t, iid, raw in wwise.hirc_items(hirc):
            if t == 2:
                st, mid = struct.unpack_from('<BI', raw, 13)
                if st != 0 and mid in streamed:
                    m[iid] = mid
        if m:
            refs.append((bi, m))
    pcm = {}
    for mid in sorted({mid for _, m in refs for mid in m.values()}):
        try:
            sr, x = wwvorbis.decode(streamed[mid])
        except Exception:
            continue
        # 去掉首尾静音（各留 20 毫秒，和一代语音一样），腾出空间给更高的采样率
        pcm[mid] = (np.asarray(_voice_samples(x, sr), np.float64), sr)
    if not pcm:
        return None
    refs = [(bi, {s: mid for s, mid in m.items() if mid in pcm}) for bi, m in refs]
    done = set(pcm)
    top = max(sr for _, sr in pcm.values())
    rates = [r for r in VOICE_RATES if r <= top] or [VOICE_RATES[-1]]
    base = len(data) - sum(len(streamed[mid]) for mid in done)
    cache = {}

    def wem(mid, rate):
        if (mid, rate) not in cache:
            y, sr = pcm[mid]
            z = _resample(y, sr, rate)
            cache[(mid, rate)] = make_wem(np.clip(np.round(z * 32767), -32768, 32767).astype(np.int32).tolist(), rate)
        return cache[(mid, rate)]

    def build(rate):
        p2 = wwise.Pck(data)
        for bi, m in refs:
            if not m:
                continue
            media = {mid: wem(mid, rate) for mid in set(m.values())}
            p2.banks[bi]['payload'] = _bank_rebuild(p2.banks[bi]['payload'], m, media)
        p2.sounds = [s for s in p2.sounds if s['id'] not in done]
        return p2.build()

    for rate in rates:
        need = sum(-(-int(round(len(y) * rate / sr)) // PT_SAMPLES) * PT_FRAME + 112 for y, sr in pcm.values())
        if base + need > limit:
            continue
        out = build(rate)
        if len(out) <= limit:
            if log:
                log(f'{len(pcm)} 段语音重编成 ADPCM {rate} Hz')
            return out, rate
    return None


def _mix(a, b):
    """两段单声道 float 叠在一起（从头对齐，长度取长的），太响就整体压一点。"""
    import numpy as np
    n = max(len(a), len(b))
    y = np.zeros(n, np.float64)
    y[:len(a)] += a
    y[:len(b)] += b
    peak = float(np.abs(y).max()) if n else 0.0
    return y * (0.98 / peak) if peak > 0.98 else y


def _voice_samples(pcm, sr):
    """解码出来的一代语音（float (n, ch)）→ 单声道、去掉首尾静音（各留 20 毫秒）。"""
    import numpy as np
    y = pcm.mean(axis=1) if pcm.ndim == 2 else pcm
    loud = np.nonzero(np.abs(y) > 0.004)[0]
    if len(loud):
        keep = int(sr * 0.02)
        y = y[max(0, loud[0] - keep):loud[-1] + keep]
    return y


def _bank_rebuild(bnk, sound_patch, media):
    """sound_patch：{声音对象 ID: 新的媒体 ID}（改成内存中的 ADPCM）；media：{媒体 ID: (wem, 缓存 ID)}。
    返回新银行：加上 DIDX/DATA 段（在 BKHD 之后），声音对象改编码/存放方式/缓存 ID/大小。"""
    import struct
    from . import wwise
    secs = wwise.bnk_sections(bnk)
    didx, data = bytearray(), bytearray()
    for mid, (w, _) in sorted(media.items()):          # Wwise 按媒体 ID 二分查找，必须升序
        data += b'\x00' * (-len(data) % 16)
        didx += struct.pack('<III', mid, len(data), len(w))
        data += w
    out = bytearray()
    for tag, body in secs:
        if tag in (b'DIDX', b'DATA'):
            continue                          # 原来的（若有）不要了，下面重写（语音包本来都是流式的，没有这两段）
        if tag == b'HIRC':
            items = wwise.hirc_items(bytes(body))
            parts = []
            for t, iid, raw in items:
                raw = bytearray(raw)
                if t == 2 and iid in sound_patch:
                    mid = sound_patch[iid]
                    w, cache = media[mid]
                    # 类型(1) 长度(4) ID(4) | 插件(4) 存放方式(1) 媒体ID(4) 缓存ID(4) 内存大小(4) 标志(1)
                    struct.pack_into('<IBIII', raw, 9, ADPCM_PLUGIN, 0, mid, cache, len(w))
                parts.append(bytes(raw))
            body = struct.pack('<I', len(items)) + b''.join(parts)
        if tag == b'BKHD' and media:
            # 原生银行会在 BKHD 末尾补零，让 DATA 段的数据从 16 字节边界开始
            pad = (-(len(out) + 8 + len(body) + 8 + len(didx) + 8)) % 16
            body = bytes(body) + b'\x00' * pad
        out += tag + struct.pack('<I', len(body)) + body
        if tag == b'BKHD' and media:
            out += b'DIDX' + struct.pack('<I', len(didx)) + didx
            out += b'DATA' + struct.pack('<I', len(data)) + data
    return bytes(out)


# 采样率按原文件大小从高往低挑（一句都不删，放不下只降采样率）
# 每 1000 Hz 一档（Wwise ADPCM 任意采样率都行，引擎自己重采样）：挑放得下的最高一档，不在 32k/24k 之间整档往下跳
VOICE_RATES = tuple(sorted({48000, 44100, 22050, 11025} | set(range(47000, 7999, -1000)), reverse=True))


def _voice_plan(data_a, a_id):
    """读出语音包里每个银行认得出的 Play 事件：([(银行序号, 事件 ID, 'NN_k', [声音对象 ID], {声音对象 ID: 媒体 ID})],
    没认出来的事件还在用的流式音频 ID 集合)。"""
    import struct
    from . import wwise
    pk = wwise.Pck(data_a)
    plan, handled, all_media = [], set(), set()
    for bi, bk in enumerate(pk.banks):
        hirc = next((b for t, b in wwise.bnk_sections(bk['payload']) if t == b'HIRC'), None)
        if hirc is None:
            continue
        actions, events, sounds = {}, {}, {}
        for t, iid, raw in wwise.hirc_items(hirc):
            body = raw[9:]
            if t == 2:
                sounds[iid] = struct.unpack_from('<IBI', body, 0)[2]
            elif t == 3:
                actions[iid] = struct.unpack_from('<HI', body, 0)[1]
            elif t == 4:
                n, p = wwise._varint(body, 0)
                events[iid] = list(struct.unpack_from(f'<{n}I', body, p))
        all_media.update(sounds.values())
        names = wwise.resolve_events(f'dx_btl_{a_id}', str(a_id), list(events))
        for ev, tpl in names.items():
            if not tpl.startswith('Play_'):
                continue
            m = re.search(r'_(\d+_\d+)$', tpl)
            snds = [actions[x] for x in events[ev] if x in actions and actions[x] in sounds]
            plan.append((bi, ev, m.group(1) if m else '', snds, sounds))
            handled.update(sounds[x] for x in snds)
    return plan, all_media - handled


def rewrite_voice_pck(data_a, a_id, leader, pack, log=None, limit=None):
    """二代对战语音包（dx_btl_<A>.pck）：每个事件播放一代对应台词（解码后编成 ADPCM、放进银行内存）；一代没有的台词静音。
    limit：原文件大小（游戏按索引里登记的大小读文件，写进去不能比它大）。一句都不删，按大小从高往低选采样率；
    最低档也放不下返回 None（保留二代原语音）。"""
    import numpy as np
    from . import hca, wwise
    plan, other_media = _voice_plan(data_a, a_id)
    voices, encoded = {}, {}

    evo_se = (leader.get('files') or {}).get('evo_se')
    delays = {}

    def voice(eid):
        """eid：表情编号；('evo', 表情编号或 None) = 进化台词混上专属进化音效（没有台词就只有音效）。"""
        if eid not in voices:
            if isinstance(eid, tuple):
                if 'se' not in voices:
                    sr, pcm = hca.decode_acb(pack.read(evo_se), hca.SHADOWVERSE_KEY)
                    voices['se'] = (_voice_samples(pcm, sr), sr)
                se, se_sr = voices['se']
                if eid[1] is None:
                    voices[eid] = (se, se_sr)
                else:
                    y, sr = voice(eid[1])
                    # 音效从进化开头播，台词按一代开口的时间往后挪
                    lag = int(round(delays.get(eid[2], 0.0) * sr)) if len(eid) > 2 else 0
                    y = np.concatenate([np.zeros(lag), y]) if lag > 0 else y
                    # 音效在一代是单独的音效声道，混进台词里容易被盖住：音量提一点（_mix 太响会整体压回去）
                    voices[eid] = (_mix(y, (_resample(se, se_sr, sr) if se_sr != sr else se) * EVO_SE_GAIN), sr)
            else:
                sr, pcm = hca.decode_acb(pack.read(leader['voices'][str(eid)]), hca.SHADOWVERSE_KEY)
                voices[eid] = (_voice_samples(pcm, sr), sr)
        return voices[eid]

    def wem(eid, rate):
        if (eid, rate) not in encoded:
            y, sr = voice(eid)
            z = _resample(y, sr, rate)
            encoded[(eid, rate)] = make_wem(np.clip(np.round(z * 32767), -32768, 32767).astype(np.int32).tolist(), rate)
        return encoded[(eid, rate)]

    # 每个事件用哪句一代语音（{(银行, 事件): 表情编号 或 None}）
    choice = {(bi, ev): next((e for e in (VOICE_MAP.get(key) or []) if str(e) in leader['voices']), None) if snds else None
              for bi, ev, key, snds, _ in plan}
    if evo_se:
        # 一代进化时，进化台词和这位主战者专属的进化音效一起播（豪华皮肤、联动等 29 位有）。二代按 BaseSkinId 加载进化音效库，
        # 一代主战者借的是普通皮肤（不能指向特殊皮肤，见 core），只能把音效混进进化台词里一起放
        delays = evo_voice_delay(leader, pack)
        for bi, ev, key, snds, _ in plan:
            if snds and key.startswith('10_'):
                choice[(bi, ev)] = ('evo', choice[(bi, ev)], key.split('_', 1)[1])
    eids = sorted({e for e in choice.values() if e is not None}, key=repr)

    def build(rate, silent=False):
        pk = wwise.Pck(data_a)
        per_bank = {}
        for bi, ev, key, snds, sounds in plan:
            per_bank.setdefault(bi, ([], sounds))[0].append((ev, snds, None if silent else choice[(bi, ev)]))
        for bi, (evs, sounds) in per_bank.items():
            sound_patch, media, silence, canon = {}, {}, {}, {}
            for ev, snds, eid in evs:
                if eid is None:
                    silence[ev] = None
                    continue
                if eid not in canon:                  # 同一句一代语音只存一份，用到它的事件共用
                    canon[eid] = sounds[snds[0]]
                    media[canon[eid]] = wem(eid, rate)
                for sid in snds:
                    sound_patch[sid] = canon[eid]
            bk = pk.banks[bi]
            bnk = _bank_rebuild(bk['payload'], sound_patch, media)
            if silence:
                bnk = wwise.retarget_events(bnk, silence)
            bk['payload'] = bnk
        # 认出来的事件原来的流式音频都用不上了（换成了内存里的 ADPCM，或静音）
        handled = {sounds[x] for bi, ev, key, snds, sounds in plan for x in snds}
        pk.sounds = [s for s in pk.sounds if s['id'] not in handled or s['id'] in other_media]
        return pk.build()

    top = max([voice(e)[1] for e in eids] or [44100])
    rates = [r for r in VOICE_RATES if r <= top] or [VOICE_RATES[-1]]
    n_ev = sum(1 for v in choice.values() if v is not None)
    n_sil = len(choice) - n_ev

    def note(rate):
        if log:
            msg = f'语音：{n_ev} 个事件换成一代台词（{len(eids)} 句，ADPCM {rate} Hz）'
            if n_sil:
                msg += f'，{n_sil} 个事件一代没有对应台词（静音）'
            if any(isinstance(e, tuple) for e in eids):
                msg += '；进化时混入了专属进化音效'
            log(msg)

    if limit is None:
        note(rates[0])
        return build(rates[0])
    base = len(build(rates[0], silent=True))
    for rate in rates:
        need = sum(-(-int(round(len(voice(e)[0]) * rate / voice(e)[1])) // PT_SAMPLES) * PT_FRAME + 96 for e in eids)
        if base + need > limit:
            continue
        out = build(rate)
        if len(out) <= limit:
            note(rate)
            return out
    if log:
        secs = sum(len(voice(e)[0]) / voice(e)[1] for e in eids)
        log(f'语音：这个皮肤的语音包只有 {limit // 1024} KB，一代台词共 {secs:.0f} 秒，降到 {rates[-1]} Hz 也放不下，'
            f'保留了二代原语音（换一个语音包大一些的皮肤当目标就能放下）')
    return None
