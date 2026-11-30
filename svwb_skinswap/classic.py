"""初代影之诗（怀旧服）主战者 → 二代。

一代主战者是 Spine 3.8 的 JSON 骨骼，二代用 Spine 4.2 运行库。二代游戏按骨骼文本资源的名字判断格式
（名字里带 ".skel" 按二进制读，否则按 JSON 读，见 il2cpp 的 SkeletonDataAsset.GetSkeletonData），
所以这里把 3.8 的 JSON 转成 4.2 的 JSON，换进目标皮肤的模型包即可。
"""
import copy
import json
import re

SPINE_VERSION = '4.2.38'
ALGO_VER = 'classic-2026.11.30-6'     # 生成算法有变化时改这里，让结果缓存失效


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


def rename_atlas_page(atlas_text, new_page):
    """把 atlas 里唯一一页的图片名换成 new_page（二代按材质贴图名对页）。"""
    lines = atlas_text.replace('\r\n', '\n').split('\n')
    for i, ln in enumerate(lines):
        if ln.strip():
            if ln.strip().endswith('.png'):
                lines[i] = new_page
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
FRAMES = {'class': ((0.0, 220.0), 135.0), 'vs': ((100.0, 750.0), 280.0)}


def anim_source(wb_name, have):
    """二代动作名 → 用一代的哪个动作。"""
    n = wb_name.lower()
    if n == 'none':
        return None                         # 二代的空动作（静止在初始姿势）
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


def build_skeleton(sv1_json, head, kind, wb_anims, skins=('JP', 'US'), body=None, max_top=None):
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
    src = d['animations']
    have = set(src)
    out = {}
    for n in wb_anims:
        a = anim_source(n, have)
        out[n] = src[a] if a else {}
    d['animations'] = out
    return d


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


def placement_head(leader, pack):
    """摆放用的头部框。打包时算的头部框可能把帽子、头饰、长发也算进去，人会被缩得太小：
    立绘里人物有正常身高的（不是 Q 版、小动物），头高最多按全身的 0.2 算。"""
    f = leader.get('frame') or {}
    head, body = f.get('head'), f.get('body')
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
            x0, y0, x1, y1 = _alpha_box(pack.image(leader['files']['base']))
            cache[key] = y1 - y0
        except Exception:
            cache[key] = 0
    return cache[key]


def is_chibi(leader, pack):
    """Q 版、小动物：立绘里人物明显比正常人矮（乌萨奇 478、大耳狗 338，正常人 820～900）。"""
    return 0 < figure_height(leader, pack) < FULL_FIGURE


def skeleton_names_of(skel_bytes):
    """二代模型里原骨骼（二进制 .skel）的动作名，读不了返回 []。"""
    try:
        from . import spine as _spine
        return _spine.Skel(skel_bytes).animation_names()
    except Exception:
        return []


# ------------------------------------------------------------------ 写进二代的资源包
def _premultiply(img):
    from PIL import Image, ImageChops
    r, g, b, a = img.split()
    return Image.merge('RGBA', (ImageChops.multiply(r, a), ImageChops.multiply(g, a), ImageChops.multiply(b, a), a))


def _set_textures(env, todo):
    """todo: [(Texture2D 对象(已 read), PIL 图, pma)]。图的尺寸就是新纹理尺寸（可以和原来不同）。"""
    import math
    from . import texfit
    bufs = texfit._resS_bufs(env)
    texs = [o.read() for o in env.objects if o.type.name == 'Texture2D']
    by_id = {t.object_reader.path_id: t for t in texs}
    resized = False
    for t0, img, pma in todo:
        t = by_id[t0.object_reader.path_id]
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
        t.save()
    if resized:
        bufs = texfit._compact_resS(env, bufs, texs)
    texfit._put_resS(env, bufs)


def _script_bytes(d):
    s = d.m_Script
    return s.encode('utf-8', 'surrogateescape') if isinstance(s, str) else bytes(s)


def rewrite_spine_bundle(data_a, kind, leader, pack, head=None):
    """二代 Spine 预制体包（class_* 战斗模型 / vs_* 对战立绘）：骨骼换成一代的（转 4.2 JSON），图集、贴图跟着换。
    包里的对象、名字、引用关系都不动，只改这三样的内容（骨骼文本资源的名字去掉 .skel，游戏就按 JSON 读）。"""
    import UnityPy
    env = UnityPy.load(data_a)
    tas = [o for o in env.objects if o.type.name == 'TextAsset']
    skels = [(o, o.read()) for o in tas]
    skels = [(o, d) for o, d in skels if d.m_Name.endswith('.skel')]
    if not skels:
        raise ValueError('包里没有 Spine 骨骼')
    # 主骨骼：最大的那个（有的包另带背景骨骼 *_bg）
    o_sk, d_sk = max(skels, key=lambda x: len(_script_bytes(x[1])))
    base = d_sk.m_Name[:-len('.skel')]
    names = skeleton_names_of(_script_bytes(d_sk)) or ['00_idle']
    d_at = next((o.read() for o in tas if o.read().m_Name == base + '.atlas'), None)
    tex = next((o.read() for o in env.objects if o.type.name == 'Texture2D' and o.read().m_Name == base), None)
    if d_at is None or tex is None:
        raise ValueError(f'找不到 {base} 的图集或贴图')
    sv1 = json.loads(pack.read(leader['files']['skel']).decode('utf-8-sig'))
    chibi = kind == 'vs' and is_chibi(leader, pack)
    skel = build_skeleton(sv1, placement_head(leader, pack), kind, names,
                          body=(leader.get('frame') or {}).get('body') if chibi else None, max_top=VS_TOP if chibi else None)
    d_sk.m_Name = base + '.json'
    d_sk.m_Script = dumps(skel)
    d_sk.save()
    page_text = pack.read(leader['files']['atlas']).decode('utf-8-sig')
    d_at.m_Script = rename_atlas_page(page_text, base + '.png')
    d_at.save()
    img = pack.image(leader['files']['tex'])
    _set_textures(env, [(tex, _premultiply(img), True)])
    return env.file.save(packer=texfit_flags(env))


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
    """按 box（可超出原图）裁剪并缩放到 out_wh。"""
    from PIL import Image
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    canvas = Image.new('RGBA', (x1 - x0, y1 - y0), fill)
    canvas.paste(img, (-x0, -y0))            # 背景全透明，直接复制像素（带透明度）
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
    if '/LeaderSkinLow/' in n:                         # 战斗低配模式的静态立绘（胸像）
        return maker(lambda w, h: portrait_crop(get('base'), (w, h), 0.55))
    if '/LeaderSkinVs' in n:                           # 匹配界面左侧立绘（近景）
        return maker(lambda w, h: portrait_crop(get('base'), (w, h), 0.48))
    if '/utx_pict_leader_' in n:                       # 职业/主战者选择的大立绘
        return maker(lambda w, h: portrait_crop(get('base'), (w, h), 0.75, 0.03))
    if n.endswith('_char') and '/Deck/' in n:          # 卡组横幅里的人物
        return maker(lambda w, h: portrait_crop(get('base'), (w, h), 0.36, 0.03))
    if '/utx_btn_class_leader_' in n or '/utx_btn_vs_leader_' in n:
        return maker(lambda w, h: get('head').resize((w, h)))
    if '/utx_btn_leader_skin_' in n:
        return maker(lambda w, h: contain(get('profile') or get('head'), (w, h)))
    if '/LeaderSkinThumbnail/' in n or '/LeaderSkinHologram/' in n or '/ShopLeaderSkinThumbnail/' in n:
        return maker(lambda w, h: cover(get('profile') or get('head'), (w, h)))
    if n.startswith('Card/Header/log_leader_'):
        return maker(lambda w, h: cover(get('log'), (w, h)) if 'log' in f else None)
    if '/HeroEmblem/' in n:
        return maker(lambda w, h: portrait_crop(get('base'), (w, h), 0.3, 0.05))
    return None


# ------------------------------------------------------------------ 语音
# 二代对战语音包 dx_btl_<id> 的事件（Play_dx_btl_<id>_NN_k）→ 一代台词表的表情编号（emotion_id），按顺序取第一个有语音的。
# 一代：1 打招呼 2 感谢 3 道歉 4 称赞 5 惊讶 6 困惑 8 挑衅 12~14 对战中台词 15 败北 16 投降 17~19 进化 20~24 受伤 25~27 其它
VOICE_MAP = {
    '01_1': [20], '01_2': [21, 20], '01_3': [22, 20], '01_4': [23, 21], '01_5': [24, 22],
    '02_1': [15], '02_2': [16, 15],
    '03_1': [1], '04_1': [2], '05_1': [4], '06_1': [3], '07_1': [5], '08_1': [6], '09_1': [8],
    '10_1': [17], '10_2': [18, 17], '10_3': [19, 17],
    '11_1': [25, 4], '12_1': [12], '13_1': [13], '14_1': [14],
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
VOICE_RATES = (48000, 44100, 32000, 24000, 22050, 20000, 16000, 12000, 11025, 10000, 8000)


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

    def voice(eid):
        if eid not in voices:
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
    eids = sorted({e for e in choice.values() if e is not None})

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
