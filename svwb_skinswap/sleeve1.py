"""一代（怀旧服）卡背：一代卡背数据包（.svsleeve，tools/build_classic_sleeves.py 生成）的读取，和把一代图案画进二代卡背。

2026-12-02 用户给了朋友导出的一代卡背，要求「做成一个数据包，作为可选项加进卡背替换功能」。
卡背选项卡里一代卡背的编号写成 c1_<一代编号>，只能当来源（想显示成）。替换时（core._compute / _fit_item）：
目标是静态卡背就用目标自己的材质包；目标是动态卡背（带遮罩、光效）就借一个普通静态卡背的材质包、编号改成目标的
（和二代卡背互换一样），然后把一代图案拉伸画进主贴图 sleeve_<目标编号>（一代 512×512，二代 1024×1024，游戏里都拉伸贴到竖长卡背上）。
"""
import io
import json
import os
import threading
import zipfile

KIND = 'sv1-sleeves'
VER = 'sleeve1-2026.12.02-3'      # 一代卡背的处理方式有变化时改这里，让结果缓存失效
PREFIX = 'c1_'


def is_classic(sid):
    return str(sid).startswith(PREFIX)


class SleevePack:
    """一代卡背数据包（zip）。读文件加锁：zipfile 对象不能多线程同时读。"""

    def __init__(self, path):
        self.path = path
        self._zf = zipfile.ZipFile(path)
        self._lock = threading.Lock()
        self.meta = json.loads(self._zf.read('pack.json').decode('utf-8'))
        if self.meta.get('kind') != KIND:
            self._zf.close()
            raise ValueError('不是一代卡背数据包')
        self.items = {str(x['id']): x for x in self.meta.get('sleeves', [])}
        st = os.stat(path)
        self.ident = f'{st.st_size}-{int(st.st_mtime)}-{self.meta.get("made", "")}'

    def image(self, sid):
        """一代卡背的主图（PIL RGBA）。sid 可以带 c1_ 前缀。"""
        from PIL import Image
        sid = str(sid)
        if is_classic(sid):
            sid = sid[len(PREFIX):]
        with self._lock:
            data = self._zf.read(f'img/{sid}.webp')
        im = Image.open(io.BytesIO(data))
        im.load()
        return im.convert('RGBA')

    def listing(self):
        """卡背选项卡用：[{id: c1_编号, name, cat, anim, downloaded, classic}]。"""
        return [{'id': PREFIX + k, 'name': x.get('name') or k, 'cat': '一代' + (('·' + x['cat']) if x.get('cat') else ''),
                 'anim': bool(x.get('fx')), 'downloaded': True, 'classic': True} for k, x in self.items.items()]

    def _img(self, name):
        from PIL import Image
        with self._lock:
            data = self._zf.read(name)
        im = Image.open(io.BytesIO(data))
        im.load()
        return im.convert('RGBA')

    def fx(self, sid):
        """豪华卡背的动态效果（材质参数），没有返回 None。"""
        sid = str(sid)
        if is_classic(sid):
            sid = sid[len(PREFIX):]
        return (self.items.get(sid) or {}).get('fx')

    def mask(self, sid):
        sid = str(sid)
        if is_classic(sid):
            sid = sid[len(PREFIX):]
        return self._img(f'mask/{sid}.webp')

    def fx_texture(self, name):
        """特效层贴图：(PIL, 环绕U, 环绕V)。"""
        wu, wv = (self.meta.get('fx_tex') or {}).get(name, (0, 0))
        return self._img(f'fx/{name}.webp'), wu, wv

    def close(self):
        try:
            self._zf.close()
        except Exception:
            pass


def paint(bundle, target_id, img, template_id=None):
    """把图案拉伸画进卡背材质包里的主贴图 sleeve_<target_id>（尺寸、格式、mipmap 不变）。返回新的包。
    借别的卡背当底子时包里的编号改了，贴图对象的名字还是底子的 sleeve_<template_id>。"""
    import UnityPy
    from PIL import Image
    from . import classic
    env = UnityPy.load(bundle)
    texs = [o.read() for o in env.objects if o.type.name == 'Texture2D']
    want = {f'sleeve_{target_id}', f'sleeve_{template_id}'}
    main = next((t for t in texs if t.m_Name in want), None)
    if main is None:
        raise ValueError(f'包里没有主贴图 sleeve_{target_id}')
    im = img.convert('RGBA').resize((main.m_Width, main.m_Height), Image.LANCZOS)
    classic._set_textures(env, [(main, im, False)])
    return env.file.save(packer=classic.texfit_flags(env))


# ------------------------------------------------------------------ 一代豪华卡背的动态效果
# 一代、二代的卡背都用闪卡着色器 Wizard/VariantCardShader：一代是 Back1-2 / Front1-2 / Middle / Distortion 各一层，
# 二代扩成 Back1-4 / Front1-4 / Middle1-4 / Distortion1-2。参数名一一对应（渲染方式 1 叠加 2 减淡 3 透明、
# 移动方式 1 固定 2 滚动 3 旋转 4 极坐标），二代多了颜色类型（1 = 默认，一代就是这种）和隐藏的 _Flag* 参数
# （= 对应设置值 − 2，开关原样）。遮罩通道一样：R = Back、G = Front、B = 扭曲、A = Middle，二代 1-2 层用 _MaskTex，
# 3-4 层用 _MaskTexSub。一代层的开关看关键字（USE_BACK1…），闪烁、扭曲也各有成组开关。没用到的层贴图置空（默认黑 = 没有）。
# 2026-12-02 用户：「一代的卡背是有动态效果的」。
FX_LAYERS = {'Back1': 'Back1', 'Back2': 'Back2', 'Front1': 'Front1', 'Front2': 'Front2', 'Middle1': 'Middle', 'Distortion1': 'Distortion'}
WB_LAYERS = [f'{g}{i}' for g in ('Back', 'Front', 'Middle') for i in (1, 2, 3, 4)] + ['Distortion1', 'Distortion2']


def fx_layers(fx):
    """一代材质里实际打开的层：{二代层名: 一代层名}。"""
    kw = set(fx.get('kw') or [])
    out = {}
    for wb, s1 in FX_LAYERS.items():
        if f'_{s1}Tex' not in fx['t']:
            continue
        if kw and f'USE_{s1.upper()}' not in kw:
            continue
        out[wb] = s1
    return out


def fx_textures(fx):
    """打开的层用到的一代特效贴图名（去重、按层顺序）。"""
    seen = []
    for wb, s1 in fx_layers(fx).items():
        n = fx['t'][f'_{s1}Tex'][0]
        if n not in seen:
            seen.append(n)
    return seen


def _empty_tex():
    return {'m_Texture': {'m_FileID': 0, 'm_PathID': 0}, 'm_Scale': {'x': 1.0, 'y': 1.0}, 'm_Offset': {'x': 0.0, 'y': 0.0}}


def apply_fx(bundle, target_id, template_id, img, mask, fx, texmap):
    """二代动态卡背的材质包（编号已改成目标的、需要的闪卡贴图包已并进来）→ 一代豪华卡背：
    主图、遮罩画成一代的；texmap {一代贴图名: (二代包里的贴图名, None 或 (PIL, 环绕U, 环绕V))}：
    None = 直接用二代同名贴图，否则把一代贴图画进这张（借来当载体的）贴图；材质参数按一代的改。返回新的包。"""
    import UnityPy
    from PIL import Image
    from . import classic
    env = UnityPy.load(bundle)
    objs = list(env.objects)
    mats = [o for o in objs if o.type.name == 'Material']
    if len(mats) != 1:
        raise ValueError(f'包里有 {len(mats)} 个材质')
    texo = {o.path_id: o for o in objs if o.type.name == 'Texture2D'}
    tt = mats[0].read_typetree()
    sp = tt['m_SavedProperties']
    T = dict(sp['m_TexEnvs'])
    mref = T.get('_MaskTex', {}).get('m_Texture', {})
    if mref.get('m_FileID') != 0 or mref.get('m_PathID') not in texo:
        raise ValueError('底子卡背的遮罩不在包里')
    names = {pid: o.read().m_Name for pid, o in texo.items()}
    main = next((pid for pid, n in names.items() if n in (f'sleeve_{target_id}', f'sleeve_{template_id}')), None)
    if main is None:
        raise ValueError('包里没有主贴图')
    pid_of = {}
    todo = []
    for s1name, (wbname, paint_src) in texmap.items():
        pid = next((p for p, n in names.items() if n == wbname and p not in pid_of.values()), None)
        if pid is None:
            raise ValueError(f'包里没有贴图 {wbname}')
        pid_of[s1name] = pid
        if paint_src is not None:
            im, wu, wv = paint_src
            # 载体贴图原来可能是不带透明的格式（DXT1）：一律改成 DXT5，名字、环绕方式改成一代的
            todo.append((pid, im, {'m_Name': s1name, 'm_TextureFormat': 12, 'wrap': (wu, wv)}))
    # 主图、遮罩、载体贴图重画
    mt = texo[main].read()
    work = [(mt, img.convert('RGBA').resize((mt.m_Width, mt.m_Height), Image.LANCZOS), False),
            (texo[mref['m_PathID']].read(), mask.convert('RGBA'), False)]
    for pid, im, attrs in todo:
        w, h = im.size
        w2, h2 = max(4, w + (-w % 4)), max(4, h + (-h % 4))
        work.append((texo[pid].read(), im.resize((w2, h2), Image.LANCZOS) if (w2, h2) != (w, h) else im, False, attrs))
    classic._set_textures(env, work)
    # 材质参数
    F = dict(sp['m_Floats'])
    C = dict(sp['m_Colors'])
    sf, sc, st = fx['f'], fx['c'], fx['t']
    kw = set(fx.get('kw') or [])
    on = fx_layers(fx)
    flash_ok = {'Back': 'USE_BACK_1_2_FLASH' in kw, 'Front': 'USE_FRONT_1_2_FLASH' in kw,
                'Middle': False, 'Distortion': 'USE_DISTORTION_FLASH' in kw}
    dist_ok = 'USE_FRONT_BACK_1_2_DISTORTION' in kw and 'Distortion1' in on
    any_flash = False
    zero = {'r': 0.0, 'g': 0.0, 'b': 0.0, 'a': 0.0}
    for L in WB_LAYERS:
        s1 = on.get(L)
        slot = f'_{L}Tex'
        if slot not in T:
            continue
        group = L.rstrip('1234')
        if s1:
            name, sx, sy, ox, oy = st[f'_{s1}Tex']
            T[slot] = {'m_Texture': {'m_FileID': 0, 'm_PathID': pid_of[name]}, 'm_Scale': {'x': sx, 'y': sy},
                       'm_Offset': {'x': ox, 'y': oy}}
            pre = f'_{L}'
            for k in list(F):
                if k.startswith(pre):
                    src = f'_{s1}' + k[len(pre):]
                    if src in sf:
                        F[k] = float(sf[src])
            if f'_{L}_ColorType' in F:
                F[f'_{L}_ColorType'] = 1.0
            if f'_{s1}Color' in sc and f'_{L}Color' in C:
                r, g, b, a = sc[f'_{s1}Color']
                C[f'_{L}Color'] = {'r': r, 'g': g, 'b': b, 'a': a}
            if f'_{L}ColorSub' in C:
                C[f'_{L}ColorSub'] = dict(zero)
            if f'_{L}_Flash' in F and not flash_ok.get(group):
                F[f'_{L}_Flash'] = 0.0
            if f'_{L}_Distortion' in F and not dist_ok:
                F[f'_{L}_Distortion'] = 0.0
            any_flash = any_flash or F.get(f'_{L}_Flash', 0) >= 0.5
        else:
            T[slot] = _empty_tex()
            for k in (f'_{L}_Flash', f'_{L}_Distortion'):
                if k in F:
                    F[k] = 0.0
        # 隐藏的 _Flag*：设置值 − 2，开关原样
        for key in ('MoveType', 'RenderType', 'ColorType'):
            if f'_Flag{L}{key}' in F and f'_{L}_{key}' in F:
                F[f'_Flag{L}{key}'] = F[f'_{L}_{key}'] - 2
        for key in ('Flash', 'Distortion'):
            if f'_Flag{L}{key}' in F and f'_{L}_{key}' in F:
                F[f'_Flag{L}{key}'] = F[f'_{L}_{key}']
    if '_MaskTexSub' in T:
        T['_MaskTexSub'] = _empty_tex()
    T['_MainTex'] = dict(T['_MainTex'], m_Texture={'m_FileID': 0, 'm_PathID': main})
    valid = []
    if 'Middle1' in on:
        valid.append('USE_MIDDLE1_2')
    if 'Distortion1' in on:
        valid.append('USE_DISTORTION1')
    if any_flash:
        valid.append('USE_FLASH')
    tt['m_ValidKeywords'] = valid
    sp['m_TexEnvs'] = [(k, T[k]) for k, _ in sp['m_TexEnvs']]
    sp['m_Floats'] = [(k, F[k]) for k, _ in sp['m_Floats']]
    sp['m_Colors'] = [(k, C[k]) for k, _ in sp['m_Colors']]
    mats[0].save_typetree(tt)
    return env.file.save(packer=classic.texfit_flags(env))
