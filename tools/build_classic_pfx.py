"""一代豪华皮肤的专属进化粒子特效（effect_skn_class_<id>_1..N，Unity 粒子系统）→ 烘焙成逐帧数据，给一代主战者用。
一代进化一开始就同时生成这几个特效，各粒子系统靠自己的启动延迟卡点；二代没法跑 Unity 粒子，
所以这里照 Unity（Shuriken）的规则模拟：发射（速率/爆发）、形状（球/半球/锥/盒/圆/边）、初速度/寿命/大小/旋转/颜色、
重力、速度/力/限速、噪声（近似）、颜色/大小/旋转随寿命变化、序列帧，渲染成广告牌（拉伸广告牌按速度拉长）。
3D 的位置和旋转按一代镜头方向正交投影到平面（丢掉前后深度）。
输出 svwb_skinswap/data/classic_pfx.zip：<id>.json（和 data/wb_fx.zip 同一种格式：page、slots、atts、anims['evo']）
+ <id>.webp（用到的贴图拼成一页，预乘透明）。替换时 classic.graft_fx 按人物摆放换算后加进二代进化动作。
    python tools/build_classic_pfx.py <一代导出 zip>...   （要有 effect_skn_class_* 和它们依赖的 effect_ef_* 贴图包）
"""
import io
import json
import math
import os
import random
import re
import sys
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), 'svwb_skinswap', 'data', 'classic_pfx.zip')
FPS = 12
T_MAX = 6.0                      # 最多烘焙到这么多秒
DT = 1.0 / 60                    # 物理步长
K = 1.0 / (0.01 * 0.115)         # Unity 单位 → 一代骨骼单位（SkeletonData scale 0.01 × 模型节点缩放 0.115）
GRAVITY = -9.81
MAX_SLOTS = 600                  # 粒子插槽上限（同时在场的粒子超过就按比例抽掉一部分）


# ------------------------------------------------------------------ 曲线 / 渐变
def hermite(keys, t):
    if not keys:
        return 1.0
    if t <= keys[0]['time']:
        return keys[0]['value']
    if t >= keys[-1]['time']:
        return keys[-1]['value']
    for a, b in zip(keys, keys[1:]):
        if t <= b['time']:
            dt = b['time'] - a['time']
            if dt <= 0:
                return b['value']
            u = (t - a['time']) / dt
            m0, m1 = a.get('outSlope', 0) * dt, b.get('inSlope', 0) * dt
            if not all(map(math.isfinite, (m0, m1))):
                return a['value']                     # 阶梯（斜率无穷）
            u2, u3 = u * u, u * u * u
            return ((2 * u3 - 3 * u2 + 1) * a['value'] + (u3 - 2 * u2 + u) * m0 + (-2 * u3 + 3 * u2) * b['value'] + (u3 - u2) * m1)
    return keys[-1]['value']


class MinMax:
    """Unity MinMaxCurve：0 常数、1 曲线、2 两条曲线之间随机、3 两个常数之间随机。r：这个粒子的随机数（0..1）。"""

    def __init__(self, m, default=0.0):
        m = m or {}
        self.mode = m.get('minMaxState', 0)
        self.s = m.get('scalar', default)
        self.mn = m.get('minScalar', self.s)
        self.c1 = (m.get('maxCurve') or {}).get('m_Curve') or []
        self.c0 = (m.get('minCurve') or {}).get('m_Curve') or []

    def __call__(self, t=0.0, r=0.5):
        if self.mode == 0:
            return self.s
        if self.mode == 1:
            return self.s * hermite(self.c1, t)
        if self.mode == 2:
            return self.s * (hermite(self.c0, t) + r * (hermite(self.c1, t) - hermite(self.c0, t)))
        return self.mn + r * (self.s - self.mn)


def grad_eval(g, t):
    if not g:
        return (1, 1, 1, 1)
    nc, na = g.get('m_NumColorKeys', 2), g.get('m_NumAlphaKeys', 2)
    fixed = g.get('m_Mode', 0) == 1

    def ev(n, tkey, comp):
        ks = [(g[f'{tkey}{i}'] / 65535.0, g[f'key{i}']) for i in range(n)]
        ks.sort(key=lambda x: x[0])
        if t <= ks[0][0]:
            return [ks[0][1][c] for c in comp]
        for (ta, a), (tb, b) in zip(ks, ks[1:]):
            if t <= tb:
                if fixed:
                    return [b[c] for c in comp]
                u = (t - ta) / (tb - ta) if tb > ta else 1.0
                return [a[c] + u * (b[c] - a[c]) for c in comp]
        return [ks[-1][1][c] for c in comp]
    r, gg, b = ev(nc, 'ctime', 'rgb')
    a, = ev(na, 'atime', 'a')
    return (r, gg, b, a)


class MinMaxGrad:
    def __init__(self, m):
        m = m or {}
        self.mode = m.get('minMaxState', 0)
        self.c0, self.c1 = m.get('minColor'), m.get('maxColor')
        self.g0, self.g1 = m.get('minGradient'), m.get('maxGradient')

    def __call__(self, t, r):
        col = lambda c: (c['r'], c['g'], c['b'], c['a']) if c else (1, 1, 1, 1)   # noqa: E731
        if self.mode == 0:
            return col(self.c1)
        if self.mode == 1:
            return grad_eval(self.g1, t)
        if self.mode == 2:
            a, b = col(self.c0), col(self.c1)
            return tuple(x + r * (y - x) for x, y in zip(a, b))
        if self.mode == 3:
            a, b = grad_eval(self.g0, t), grad_eval(self.g1, t)
            return tuple(x + r * (y - x) for x, y in zip(a, b))
        return grad_eval(self.g1, r)                    # 4：从渐变里随机取一个颜色


# ------------------------------------------------------------------ 3D 小工具
def quat_mat(q):
    x, y, z, w = q['x'], q['y'], q['z'], q['w']
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def euler_mat(ex, ey, ez):
    """Unity 欧拉角（度）→ 旋转矩阵（先 Z 再 X 再 Y）。"""
    cx, sx = math.cos(math.radians(ex)), math.sin(math.radians(ex))
    cy, sy = math.cos(math.radians(ey)), math.sin(math.radians(ey))
    cz, sz = math.cos(math.radians(ez)), math.sin(math.radians(ez))
    rx = [[1, 0, 0], [0, cx, -sx], [0, sx, cx]]
    ry = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]
    rz = [[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]
    return mm(ry, mm(rx, rz))


def mm(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def mv(a, v):
    return [a[0][0] * v[0] + a[0][1] * v[1] + a[0][2] * v[2], a[1][0] * v[0] + a[1][1] * v[1] + a[1][2] * v[2],
            a[2][0] * v[0] + a[2][1] * v[1] + a[2][2] * v[2]]


def norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def rand_sphere(rng):
    while True:
        v = [rng.uniform(-1, 1) for _ in range(3)]
        n = sum(x * x for x in v)
        if 1e-6 < n <= 1:
            return v


# ------------------------------------------------------------------ 发射形状
def shape_spawn(sh, rng):
    """形状模块：返回（形状空间里的）出生位置、方向。"""
    if not sh or not sh.get('enabled'):
        return [0, 0, 0], [0, 0, 1]
    t = sh.get('type', 4)
    rad = sh.get('radius', {})
    r = rad.get('value', 1.0) if isinstance(rad, dict) else (rad or 1.0)
    thick = sh.get('radiusThickness', 1.0)
    arc_d = sh.get('arc', {})
    arc = math.radians(arc_d.get('value', 360.0) if isinstance(arc_d, dict) else (arc_d or 360.0))
    rr = r * (1 - thick + thick * rng.random()) ** (1 / 3)
    if t in (0, 1, 2, 3):                                  # 球 / 半球
        d = norm(rand_sphere(rng))
        if t in (2, 3):
            d[2] = abs(d[2])
        rr = r if t in (1, 3) else r * (1 - thick + thick * rng.random()) ** (1 / 3)
        return [x * rr for x in d], d
    if t in (4, 7, 8, 9):                                   # 锥
        ang = math.radians(sh.get('angle', 25.0))
        phi = rng.random() * arc
        q = (1 - thick + thick * rng.random()) ** 0.5
        px, py = math.cos(phi) * q, math.sin(phi) * q
        d = norm([px * math.sin(ang), py * math.sin(ang), math.cos(ang)])
        pos = [px * r, py * r, 0]
        if t in (8, 9):
            L = sh.get('length', 5.0) * rng.random()
            pos = [pos[0] + d[0] * L, pos[1] + d[1] * L, d[2] * L]
        return pos, d
    if t in (5, 15, 16):                                    # 盒
        sc = sh.get('m_Scale', {'x': 1, 'y': 1, 'z': 1})
        return [rng.uniform(-.5, .5) * sc['x'], rng.uniform(-.5, .5) * sc['y'], rng.uniform(-.5, .5) * sc['z']], [0, 0, 1]
    if t in (10, 11, 17):                                   # 圆 / 圆环 / 甜甜圈（XY 平面，径向向外）
        phi = rng.random() * arc
        q = 1.0 if t == 11 else (1 - thick + thick * rng.random()) ** 0.5
        d = [math.cos(phi), math.sin(phi), 0]
        return [d[0] * r * q, d[1] * r * q, 0], d
    if t == 12:                                             # 边（X 方向的线段）
        return [rng.uniform(-r, r), 0, 0], [0, 1, 0]
    if t == 18:                                             # 矩形
        sc = sh.get('m_Scale', {'x': 1, 'y': 1, 'z': 1})
        return [rng.uniform(-.5, .5) * sc['x'], rng.uniform(-.5, .5) * sc['y'], 0], [0, 0, 1]
    return [0, 0, 0], [0, 0, 1]


def shape_xform(sh, pos, d, rng):
    if not sh or not sh.get('enabled'):
        return pos, d
    p, rot, sc = sh.get('m_Position', {}), sh.get('m_Rotation', {}), sh.get('m_Scale', {})
    R = euler_mat(rot.get('x', 0), rot.get('y', 0), rot.get('z', 0))
    if sh.get('type') not in (5, 15, 16, 18):
        pos = [pos[0] * sc.get('x', 1), pos[1] * sc.get('y', 1), pos[2] * sc.get('z', 1)]
    pos = mv(R, pos)
    pos = [pos[0] + p.get('x', 0), pos[1] + p.get('y', 0), pos[2] + p.get('z', 0)]
    d = mv(R, d)
    ra = sh.get('randomDirectionAmount', 0.0)
    if ra:
        rd = norm(rand_sphere(rng))
        d = norm([a + ra * (b - a) for a, b in zip(d, rd)])
    sa = sh.get('sphericalDirectionAmount', 0.0)
    if sa:
        sd = norm(pos)
        d = norm([a + sa * (b - a) for a, b in zip(d, sd)])
    rp = sh.get('randomPositionAmount', 0.0)
    if rp:
        o = rand_sphere(rng)
        pos = [a + rp * b for a, b in zip(pos, o)]
    return pos, d


# ------------------------------------------------------------------ 模拟一个粒子系统
def simulate(ps, world_R, world_p, world_s, seed):
    """→ 粒子列表：每个 {'birth', 'frames': {帧号: (x, y, 2x2 矩阵 a b c d, 颜色 rgba, 序列帧号)}}（Unity 单位）。"""
    rng = random.Random(seed)
    ini, em, sh = ps['InitialModule'], ps['EmissionModule'], ps.get('ShapeModule')
    dur = ps.get('lengthInSec', 5.0)
    loop = ps.get('looping')
    delay = MinMax(ps.get('startDelay'))(0, rng.random())
    life_c, spd_c, size_c = MinMax(ini['startLifetime'], 5), MinMax(ini['startSpeed'], 5), MinMax(ini['startSize'], 1)
    sizey_c = MinMax(ini.get('startSizeY'), 1) if ini.get('size3D') else None
    rot_c = MinMax(ini.get('startRotation'))
    col_c = MinMaxGrad(ini.get('startColor'))
    grav_c = MinMax(ini.get('gravityModifier'))
    maxn = ini.get('maxNumParticles', 1000)
    rate = MinMax(em.get('rateOverTime'), 10)
    mods = {k: ps.get(k) for k in ('VelocityModule', 'ForceModule', 'ClampVelocityModule', 'ColorModule', 'SizeModule',
                                   'RotationModule', 'UVModule', 'NoiseModule')}
    mods = {k: v for k, v in mods.items() if v and v.get('enabled')}
    sim_speed = ps.get('simulationSpeed', 1.0) or 1.0
    parts = []
    alive = []
    acc = 0.0
    bursts = em.get('m_Bursts', []) if em.get('enabled', True) else []
    burst_done = {}
    nframes = int(T_MAX * FPS) + 1
    t = 0.0
    step = 0
    while t <= T_MAX + 1e-9:
        st = (t - delay) * sim_speed                       # 系统时间
        emitting = em.get('enabled', True) and st >= 0 and (loop or st < dur)
        if emitting:
            nt = (st % dur) / dur if dur else 0
            acc += rate(nt, rng.random()) * DT * sim_speed
            n = int(acc)
            acc -= n
            for bi, b in enumerate(bursts):
                cycles = b.get('cycleCount', 1) or 1
                interval = b.get('repeatInterval', 0.01) or 0.01
                for c in range(int(cycles) if cycles > 0 else 1000):
                    bt = b.get('time', 0) + c * interval
                    key = (bi, c, int(st // dur) if loop and dur else 0)
                    if key in burst_done or (st % dur if loop and dur else st) < bt:
                        continue
                    burst_done[key] = 1
                    if rng.random() <= b.get('probability', 1.0):
                        cnt = MinMax(b['countCurve'])(0, rng.random()) if 'countCurve' in b else rng.randint(b.get('minCount', 0), b.get('maxCount', 0))
                        n += int(round(cnt))
            for _ in range(n):
                if len(alive) >= maxn:
                    break
                nt = (st % dur) / dur if dur else 0
                pos, d = shape_spawn(sh, rng)
                pos, d = shape_xform(sh, pos, d, rng)
                wpos = [world_p[i] + x for i, x in enumerate(mv(world_R, [pos[0] * world_s, pos[1] * world_s, pos[2] * world_s]))]
                wd = mv(world_R, d)
                spd = spd_c(nt, rng.random()) * world_s
                life = max(0.02, life_c(nt, rng.random()))
                sz = size_c(nt, rng.random()) * world_s
                p = {'birth': t, 'life': life, 'age': 0.0, 'pos': wpos, 'vel': [x * spd for x in wd], 'size': sz,
                     'sizey': (sizey_c(nt, rng.random()) * world_s) if sizey_c else sz, 'rot': -rot_c(nt, rng.random()),
                     'col': col_c(nt, rng.random()), 'g': grav_c(nt, rng.random()), 'r': [rng.random() for _ in range(8)],
                     'frames': {}}
                parts.append(p)
                alive.append(p)
        # 推进已有粒子
        nxt = []
        for p in alive:
            p['age'] += DT * sim_speed
            if p['age'] >= p['life']:
                continue
            u = p['age'] / p['life']
            v = p['vel']
            v[1] += GRAVITY * p['g'] * DT * sim_speed
            if 'ForceModule' in mods:
                f = mods['ForceModule']
                for i, ax in enumerate('xyz'):
                    v[i] += MinMax(f.get(ax))(u, p['r'][i]) * DT * sim_speed
            if 'ClampVelocityModule' in mods:
                cm = mods['ClampVelocityModule']
                lim = MinMax(cm.get('magnitude'), 1)(u, p['r'][3])
                sp = math.sqrt(sum(x * x for x in v))
                if sp > lim > 0:
                    damp = cm.get('dampen', 1.0)
                    k = (sp - (sp - lim) * damp * min(1.0, DT * 30)) / sp
                    v = p['vel'] = [x * k for x in v]
            extra = [0.0, 0.0, 0.0]
            if 'VelocityModule' in mods:
                vm = mods['VelocityModule']
                for i, ax in enumerate('xyz'):
                    extra[i] += MinMax(vm.get(ax))(u, p['r'][i + 4] if i < 3 else 0.5)
            if 'NoiseModule' in mods:
                nm = mods['NoiseModule']
                stn = MinMax(nm.get('strength'), 1)(u, 0.5)
                fq = nm.get('frequency', 0.5) or 0.5
                for i in range(2):
                    extra[i] += stn * math.sin(2 * math.pi * (fq * p['age'] * 1.7 + p['r'][i]))
            for i in range(3):
                p['pos'][i] += (v[i] + extra[i]) * DT * sim_speed
            if 'RotationModule' in mods:
                p['rot'] -= MinMax(mods['RotationModule'].get('curve'))(u, p['r'][6]) * DT * sim_speed
            nxt.append(p)
        alive = nxt
        # 记录帧
        fi = step * FPS * DT
        if abs(fi - round(fi)) < 1e-6:
            f = int(round(fi))
            for p in alive:
                u = p['age'] / p['life']
                sm = MinMax(mods['SizeModule'].get('curve'), 1)(u, p['r'][7]) if 'SizeModule' in mods else 1.0
                col = p['col']
                if 'ColorModule' in mods:
                    c2 = MinMaxGrad(mods['ColorModule'].get('gradient'))(u, p['r'][5])
                    col = tuple(a * b for a, b in zip(col, c2))
                frame = 0
                if 'UVModule' in mods:
                    uvm = mods['UVModule']
                    tiles = max(1, uvm.get('tilesX', 1) * uvm.get('tilesY', 1))
                    cyc = uvm.get('cycles', 1) or 1
                    fot = MinMax(uvm.get('frameOverTime'), 1)((u * cyc) % 1.0, p['r'][0])
                    frame = int(min(tiles - 1, max(0, math.floor(fot + MinMax(uvm.get('startFrame'))(0, p['r'][1])))))
                p['frames'][f] = (p['pos'][0], p['pos'][1], p['size'] * sm, p['sizey'] * sm, p['rot'], tuple(col), frame,
                                  (p['vel'][0], p['vel'][1]))
        if not alive and t > delay + dur + 0.1 and not loop:
            break
        step += 1
        t = step * DT
    return parts


# ------------------------------------------------------------------ 读包
class Src:
    def __init__(self, srcs):
        self.where = {}
        for s in srcs:
            z = zipfile.ZipFile(s)
            for n in z.namelist():
                m = re.search(r'(^|/)a/([^/]+)\.unity3d$', n)
                if m:
                    self.where[m.group(2)] = (s, n)

    def read(self, name):
        s, n = self.where[name]
        return zipfile.ZipFile(s).read(n)


def tex_image(t):
    """贴图 → PIL RGBA（直通透明）。"""
    return t.image.convert('RGBA')


def material_info(mat):
    """→ (贴图 PIL, 混合方式, 颜色 tint, 是否跳过)。按着色器名字判断。"""
    try:
        sh = mat.m_Shader.read()
        sn = sh.read_typetree().get('m_ParsedForm', {}).get('m_Name', '') or ''
    except Exception:
        sn = ''
    nm = mat.m_Name.lower()
    img = None
    for k, v in mat.m_SavedProperties.m_TexEnvs:
        if k == '_MainTex' and v.m_Texture.path_id:
            img = tex_image(v.m_Texture.read())
    tint = (1, 1, 1, 1)
    for k, c in mat.m_SavedProperties.m_Colors:
        if k in ('_Color', '_TintColor'):
            tint = (c.r, c.g, c.b, c.a)
            if k == '_TintColor':
                tint = tuple(min(1.0, 2 * x) for x in tint)
    s = sn.lower()
    if 'distortion' in s or img is None:
        return None
    if 'additive' in s or '_add_' in nm:
        blend = 'additive'
    elif 'multiplyinverse' in s:
        blend = 'multiply_inv'
    elif 'multiply' in s:
        blend = 'multiply'
    elif 'bycolor' in s or '_col' in nm:
        blend = 'bycolor'
    else:
        blend = 'normal'
    return img, blend, tint, sn


def prep_texture(img, blend):
    """按混合方式整理贴图（直通透明）：叠加 → 透明度全满（颜色直接加）；按颜色透明 → 透明度 = 亮度、颜色白；
    正片叠底（反）→ 颜色取反；普通 → 没有透明通道时用亮度当透明度。"""
    import numpy as np
    from PIL import Image
    a = np.asarray(img, np.float32)
    rgb, al = a[..., :3], a[..., 3:4]
    lum = rgb.max(axis=2, keepdims=True)
    if blend == 'additive':
        out = np.concatenate([rgb * al / 255.0, np.full_like(al, 255)], 2)
    elif blend == 'bycolor':
        out = np.concatenate([np.full_like(rgb, 255), np.minimum(lum, al)], 2)
    elif blend == 'multiply_inv':
        out = np.concatenate([255 - rgb * al / 255.0, np.full_like(al, 255)], 2)
    elif blend == 'multiply':
        out = np.concatenate([rgb, np.full_like(al, 255)], 2)
    else:
        if al.min() >= 254:
            al = lum
        out = np.concatenate([rgb, al], 2)
    return Image.fromarray(np.uint8(np.clip(out, 0, 255)), 'RGBA')


def world_of(tf_by_go, go_name, tfs):
    """GameObject → (旋转矩阵, 位置, 平均缩放)：沿 Transform 父子链合成。"""
    R, p, s = [[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0, 0, 0], 1.0
    chain = []
    t = tf_by_go.get(go_name)
    seen = set()
    while t is not None and id(t) not in seen:
        seen.add(id(t))
        chain.append(t)
        fid = t['m_Father']['m_PathID']
        t = tfs.get(fid)
    for t in reversed(chain):
        lp, lq, ls = t['m_LocalPosition'], t['m_LocalRotation'], t['m_LocalScale']
        lpv = [lp['x'] * s, lp['y'] * s, lp['z'] * s]
        p = [p[i] + x for i, x in enumerate(mv(R, lpv))]
        R = mm(R, quat_mat(lq))
        s *= (abs(ls['x']) + abs(ls['y'])) / 2
    return R, p, s


def bake_leader(src, lid, names):
    """一位主战者的全部特效包 → (fx dict, 页面 PIL RGBA 预乘)。"""
    import UnityPy
    from PIL import Image
    lanes_all, textures = [], {}
    tex_list = []
    for nm in names:
        env = UnityPy.Environment()
        env.load_file(src.read(nm), name=nm + '.unity3d')
        deps = []
        for o in env.objects:
            if o.type.name == 'AssetBundle':
                deps = [d[:-8] for d in o.read().m_Dependencies]
        for d in deps:
            if d in src.where:
                env.load_file(src.read(d), name=d + '.unity3d')
        objs = [o for o in env.objects]
        tfs = {}
        tf_by_go = {}
        for o in objs:
            if o.type.name == 'Transform':
                tt = o.read_typetree()
                tfs[o.path_id] = tt
                tf_by_go.setdefault(o.read().m_GameObject.read().m_Name + f'#{o.read().m_GameObject.path_id}', tt)
        rend = {}
        for o in objs:
            if o.type.name == 'ParticleSystemRenderer':
                r = o.read()
                rend[r.m_GameObject.path_id] = (r, o.read_typetree())
        for o in objs:
            if o.type.name != 'ParticleSystem':
                continue
            ps = o.read_typetree()
            go = o.read().m_GameObject
            r = rend.get(go.path_id)
            if not r:
                continue
            rr, rt = r
            mats = [m for m in rr.m_Materials if m.path_id]
            if not mats:
                continue
            try:
                mi = material_info(mats[0].read())
            except Exception:
                mi = None
            if not mi:
                continue
            img, blend, tint, sn = mi
            key = (mats[0].path_id, nm, blend)
            if key not in textures:
                textures[key] = len(tex_list)
                tex_list.append(prep_texture(img, blend))
            ti = textures[key]
            R, p, s = world_of(tf_by_go, go.read().m_Name + f'#{go.path_id}', tfs)
            parts = simulate(ps, R, p, s, seed=zlib.crc32(f'{lid}|{nm}|{o.path_id}'.encode()))
            uvm = ps.get('UVModule') if (ps.get('UVModule') or {}).get('enabled') else None
            tiles = (uvm.get('tilesX', 1), uvm.get('tilesY', 1)) if uvm else (1, 1)
            mode = rt.get('m_RenderMode', 0)
            lanes_all.append({'tex': ti, 'tiles': tiles, 'blend': blend, 'tint': tint, 'parts': parts, 'mode': mode,
                              'len': rt.get('m_LengthScale', 2.0), 'vel': rt.get('m_VelocityScale', 0.0)})
    if not lanes_all:
        return None
    # 贴图拼一页（每张贴图按序列帧切成小块，各自一个区域）
    page_tiles = []
    for ti, im in enumerate(tex_list):
        page_tiles.append(im)
    W = 1024
    x = y = row = 0
    pos = []
    for im in page_tiles:
        w, h = im.size
        if x + w > W:
            x, y, row = 0, y + row + 2, 0
        pos.append((x, y))
        x += w + 2
        row = max(row, h)
    H = y + row
    page = Image.new('RGBA', (W, H + (-H % 4)), (0, 0, 0, 0))
    for im, (px, py) in zip(page_tiles, pos):
        page.paste(im, (px, py))
    PW, PH = page.size
    # 同时在场的粒子太多（每个要一个插槽）时按比例随机抽掉一部分：插槽多了骨骼文件太大，游戏里也会卡
    def peak(parts):
        ev = sorted([(min(p['frames']), 1) for p in parts if p['frames']] + [(max(p['frames']) + 1, -1) for p in parts if p['frames']])
        cur = best = 0
        for _, d in ev:
            cur += d
            best = max(best, cur)
        return best
    total = sum(peak(L['parts']) for L in lanes_all)
    if total > MAX_SLOTS:
        keep = MAX_SLOTS / total
        rng = random.Random(zlib.crc32(lid.encode()))
        for L in lanes_all:
            L['parts'] = [p for p in L['parts'] if rng.random() < keep]
    # 粒子 → 插槽（同一个系统里寿命不重叠的粒子共用一个插槽）
    slots, atts, att_key, tracks = [], [], {}, {}
    nfr = 0
    for L in lanes_all:
        for p in L['parts']:
            if p['frames']:
                nfr = max(nfr, max(p['frames']) + 1)
    nfr = min(nfr, int(T_MAX * FPS) + 1)
    for L in lanes_all:
        free = []                          # [(空出来的帧, 插槽号)]
        for p in sorted(L['parts'], key=lambda q: min(q['frames']) if q['frames'] else 1e9):
            if not p['frames']:
                continue
            f0, f1 = min(p['frames']), max(p['frames'])
            si = next((s for e, s in free if e < f0), None)
            if si is None:
                si = len(slots)
                slots.append({'name': f'p{si}', 'blend': {'additive': 'additive', 'multiply': 'multiply',
                                                          'multiply_inv': 'multiply'}.get(L['blend'], 'normal'),
                              'behind': False})
                tracks[str(si)] = {'att': [-1] * nfr, 'col': [None] * nfr, 'm': [None] * nfr, 'dv': {}}
            else:
                free = [(e, s) for e, s in free if s != si]
            free.append((f1, si))
            tr = tracks[str(si)]
            tx, ty = L['tiles']
            px, py = pos[L['tex']]
            tw, th = tex_list[L['tex']].size
            for f, (x0, y0, sx, sy, rot, col, frame, vel) in p['frames'].items():
                if f >= nfr:
                    continue
                cx, cy = frame % tx, frame // tx
                u0, u1 = (px + tw * cx / tx) / PW, (px + tw * (cx + 1) / tx) / PW
                v0, v1 = (py + th * cy / ty) / PH, (py + th * (cy + 1) / ty) / PH
                ak = (L['tex'], frame)
                if ak not in att_key:
                    att_key[ak] = len(atts)
                    # 角顺序：左下、左上、右上、右下（和区域附件一样）；本地顶点是单位正方形
                    atts.append({'uv': [round(u0, 5), round(v1, 5), round(u0, 5), round(v0, 5), round(u1, 5), round(v0, 5),
                                        round(u1, 5), round(v1, 5)],
                                 'tri': [0, 1, 2, 2, 3, 0], 'v': [-0.5, -0.5, -0.5, 0.5, 0.5, 0.5, 0.5, -0.5], 'n': 4})
                ai = att_key[ak]
                c, sn = math.cos(rot), math.sin(rot)
                if L['mode'] == 1:             # 拉伸广告牌：沿速度方向拉长
                    sp = math.hypot(*vel)
                    ln = sx * L['len'] + sp * L['vel']
                    ang = math.atan2(vel[1], vel[0]) if sp > 1e-6 else 0.0
                    c, sn = math.cos(ang), math.sin(ang)
                    a, b, cc, d = c * ln, -sn * sx, sn * ln, c * sx
                else:
                    a, b, cc, d = c * sx, -sn * sy, sn * sx, c * sy
                tint = L['tint']
                tr['att'][f] = ai
                tr['col'][f] = [round(max(0.0, min(1.0, col[i] * tint[i])), 3) for i in range(4)]
                tr['m'][f] = [round(a * K, 2), round(b * K, 2), round(cc * K, 2), round(d * K, 2), round(x0 * K, 1), round(y0 * K, 1)]
    for tr in tracks.values():
        tr['col'] = [c if c is not None else [1, 1, 1, 0] for c in tr['col']]
        tr['m'] = [m if m is not None else [1, 0, 0, 1, 0, 0] for m in tr['m']]
    fx = {'page': [PW, PH], 'slots': slots, 'atts': atts,
          'anims': {'evo': {'fps': FPS, 'n': nfr, 'dur': round((nfr - 1) / FPS, 3), 'tracks': tracks}}, 'alias': {}}
    # 预乘透明（graft_fx 当它是游戏里的预乘贴图，会先去掉预乘）
    import numpy as np
    a = np.asarray(page, np.float32)
    a[..., :3] *= a[..., 3:4] / 255.0
    return fx, Image.fromarray(np.uint8(np.clip(a + 0.5, 0, 255)), 'RGBA')


def main(srcs):
    src = Src(srcs)
    by = {}
    for n in src.where:
        m = re.fullmatch(r'effect_skn_class_(\d+)_(\d+)', n)
        if m:
            by.setdefault(m.group(1), []).append(n)
    only = os.environ.get('PFX_ONLY')
    with zipfile.ZipFile(OUT + '.tmp', 'w', zipfile.ZIP_DEFLATED) as zo:
        for lid in sorted(by, key=int):
            if only and lid not in only.split(','):
                continue
            r = bake_leader(src, lid, sorted(by[lid], key=lambda x: int(x.rsplit('_', 1)[1])))
            if not r:
                print(lid, '没有可用的粒子系统')
                continue
            fx, page = r
            bio = io.BytesIO()
            page.save(bio, 'WEBP', lossless=True)
            zo.writestr(f'{lid}.json', json.dumps(fx, separators=(',', ':')))
            zo.writestr(f'{lid}.webp', bio.getvalue())
            nk = sum(sum(1 for a in tr['att'] if a >= 0) for tr in fx['anims']['evo']['tracks'].values())
            print(lid, '插槽', len(fx['slots']), '帧', fx['anims']['evo']['n'], '粒子帧', nk, '贴图页', page.size, flush=True)
    os.replace(OUT + '.tmp', OUT)
    print('完成', OUT, f'{os.path.getsize(OUT) / 1e6:.1f} MB')


if __name__ == '__main__':
    main(sys.argv[1:])
