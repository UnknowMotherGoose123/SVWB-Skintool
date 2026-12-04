"""赛马娘（一代 3D 主战者）待机帧 → svwb_skinswap/data/classic_idle.zip（换皮时 classic.static_idle 用）。
    python tools/build_classic_idle.py <待机帧目录> <一代数据包.svpack> [输出 zip] [--emote <表情帧目录>]

待机帧目录：<编号>/000.png… + meta.json，用 3D 模型渲染的待机动作一整圈（1024 立绘坐标、透明背景、
和官方立绘的眼睛位置/头的大小对齐；渲染器在仓库外，uma3d/render_idle.py）。
每位写：<编号>/meta.json（fps、frames、box = 官方立绘裁切框、rect = 帧画面范围，都是 1024 坐标）+ 000.webp…
帧按 IDLE_SCALE（待机，对战入场立绘要放大约 2 倍显示所以存得比 1 大）/ EMOTE_SCALE 存（像素/1024 立绘坐标），
裁到所有帧不透明部分的并集；换皮时按目标包大小再缩（classic.static_idle）。输出放在工具 exe 旁边（太大，不打进 exe）。
待机一圈超过 MAX_FRAMES 帧时取其中首尾相接的子循环（sub_loop）。
表情帧（<表情帧目录>/<编号>/<动作>/000.png…，uma3d/render_emote.py）：只保留战斗里看得到的上半身
（emote_window，底边淡出），停住不动的帧去重，写进 <编号>/e/<动作>/，meta.json 的 emotes 记每个时间点用第几张。
3603、3617 的脸部特写取景和别人不同，渲染时按手工量的眼睛位置校正（render_idle.py 的 EYE_FIX）。
"""
import io
import json
import os
import sys
import zipfile

from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

IDLE_SCALE = 1.5      # 待机帧存的分辨率（像素/1024 立绘坐标；渲染是 2 倍）
EMOTE_SCALE = 0.8     # 表情帧存的分辨率（只在战斗里显示）
MAX_FRAMES = 60       # 待机一圈超过这么多帧时，从中找一段首尾几乎一样的子循环（MIN_LOOP～MAX_FRAMES 帧）
MIN_LOOP = 36
EVOHI_SCALE = 1.6     # 进化过场高清人物层存的分辨率（像素/1024 立绘坐标；全屏显示时约 1.8）
PAD = 2
VIEW_BOTTOM = -40     # 战斗模型摆放后二代骨骼 y 低于这里就在屏幕外（头中心 y=220、头高 135；2026-12-02 按用户的进化截图量的
                      # 屏幕下沿约在 y≈0，留了一点余量）
FADE = 48             # 表情帧下边被裁时淡出的高度（1024 坐标）
DEDUPE = 4e-4         # 相邻帧平均差异低于这个算没动（缩到 256 比较）


def sub_loop(frames):
    """待机动作太长时找子循环：第 i 帧到第 i+L-1 帧，第 i+L 帧和第 i 帧几乎一样（差异不超过相邻两帧的差异）。
    返回 (起点, 帧数)，找不到返回 (0, 全部)。"""
    import numpy as np
    n = len(frames)
    if n <= MAX_FRAMES:
        return 0, n
    X = []
    for f in frames:
        a = np.asarray(f.resize((256, 256), Image.BILINEAR), np.float32) / 255
        X.append(np.concatenate([a[..., :3] * a[..., 3:4], a[..., 3:4]], -1).ravel())
    X = np.stack(X)
    adj = float(np.median(np.abs(X - np.roll(X, -1, 0)).mean(1)))
    best = None
    for L in range(MIN_LOOP, MAX_FRAMES + 1):
        for i in range(0, n - L):
            e = float(np.abs(X[i] - X[i + L]).mean()) / max(adj, 1e-9)
            if best is None or e < best[0]:
                best = (e, i, L)
    if best and best[0] <= 1.0:
        return best[1], best[2]
    return 0, n


def pack_box(z, L):
    """官方立绘的裁切框（和 build_classic_pack.static_skeleton 一样：三张立绘不透明部分的并集）。
    优先用骨骼里的数值反推（webp 有损压缩后透明边可能差一个像素）。"""
    sk = json.loads(z.read(L['files']['skel']).decode('utf-8-sig'))
    att = sk['skins'][0]['attachments']
    b = att['body']['body']
    w, h = b['width'], b['height']
    ev = att.get('evolve') or {}
    if ev:
        e = next(iter(ev.values()))
        x0 = 512 - e['x'] - w / 2
        y0 = e['y'] - h + 512
        return [round(x0), round(y0), round(x0) + w, round(y0) + h]
    box = None
    for k in ('base', 'win', 'lose'):
        if k in L['files']:
            im = Image.open(io.BytesIO(z.read(L['files'][k]))).convert('RGBA')
            bb = im.getchannel('A').point(lambda v: 255 if v > 24 else 0).getbbox()
            if bb:
                box = bb if box is None else (min(box[0], bb[0]), min(box[1], bb[1]), max(box[2], bb[2]), max(box[3], bb[3]))
    if box and (box[2] - box[0], box[3] - box[1]) == (w, h):
        return list(box)
    return None


def emote_window(pack, sid, box):
    """战斗里能看到的下边界（1024 立绘坐标的 y）：按换皮时的摆放（classic.placement_head：头中心放到二代 (0, 220)、
    头高 135），二代骨骼 y 低于 VIEW_BOTTOM 的部分在屏幕外。"""
    from svwb_skinswap import classic
    L = pack.leaders[sid]
    head = classic.placement_head(L, pack)
    if not head or head[3] <= head[1]:
        return None
    s = 135.0 / (head[3] - head[1])
    yc = (head[1] + head[3]) / 2
    h = box[3] - box[1]
    return box[1] + h - yc + (220 - VIEW_BOTTOM) / s


def dedupe(frames):
    """连续几乎不变的帧（停住的姿势）合并：返回 (不重复的帧, 每个时间点用第几张)。"""
    import numpy as np
    uniq, keys, last = [], [], None
    for f in frames:
        a = np.asarray(f.resize((256, 256), Image.BILINEAR), np.float32) / 255
        x = np.concatenate([a[..., :3] * a[..., 3:4], a[..., 3:4]], -1)
        if last is None or float(np.abs(x - last).mean()) > DEDUPE:
            uniq.append(f)
            last = x
        keys.append(len(uniq) - 1)
    return uniq, keys


def write_emotes(zo, sid, edir, bottom):
    """表情动作：裁到战斗里看得到的范围（底边淡出）、去重、合计像素封顶后写进 <编号>/e/<动作>/。"""
    import numpy as np
    clips = {}
    for clip in sorted(os.listdir(edir)):
        mp = os.path.join(edir, clip, 'meta.json')
        if not os.path.exists(mp):
            continue
        meta = json.load(open(mp))
        frames = [Image.open(os.path.join(edir, clip, f'{i:03d}.png')).convert('RGBA') for i in range(meta['frames'])]
        uniq, keys = dedupe(frames)
        r = None
        for f in uniq:
            bb = f.getchannel('A').point(lambda v: 255 if v > 2 else 0).getbbox()
            if bb:
                r = bb if r is None else (min(r[0], bb[0]), min(r[1], bb[1]), max(r[2], bb[2]), max(r[3], bb[3]))
        W, H = uniq[0].size
        cut = bottom is not None and r[3] > bottom
        r = (max(0, r[0] - PAD), max(0, r[1] - PAD), min(W, r[2] + PAD), min(H, int(bottom) if cut else r[3] + PAD))
        clips[clip] = (meta, uniq, keys, r, cut)
    if not clips:
        return {}
    area = sum(len(u) * (r[2] - r[0]) * (r[3] - r[1]) for _m, u, _k, r, _c in clips.values())
    sc = EMOTE_SCALE
    out, total = {}, 0
    for clip, (meta, uniq, keys, r, cut) in clips.items():
        size = (round((r[2] - r[0]) * sc), round((r[3] - r[1]) * sc))
        fade = None
        if cut:                                # 下边被裁掉：最下面 FADE 像素淡出，不是一刀切
            n = max(1, round(FADE * sc))
            fade = np.ones(size[1], np.float32)
            fade[-n:] = np.linspace(1, 0, n + 1)[1:]
        for i, f in enumerate(uniq):
            im = f.crop(r).resize(size, Image.LANCZOS)
            if fade is not None:
                a = np.asarray(im).copy()
                a[..., 3] = (a[..., 3] * fade[:, None]).astype(np.uint8)
                im = Image.fromarray(a, 'RGBA')
            buf = io.BytesIO()
            im.save(buf, 'WEBP', quality=90, alpha_quality=100, method=4)
            zo.writestr(f'{sid}/e/{clip}/{i:03d}.webp', buf.getvalue())
            total += buf.tell()
        out[clip] = {'fps': meta['fps'], 'keys': keys, 'frames': len(uniq), 'rect': list(r), 'scale': sc}
        print(sid, clip, f'{len(keys)} 个时间点 → {len(uniq)} 张', '裁到看得见的范围' if cut else '')
    print(sid, f'表情合计 {area / 1e6:.1f}M 像素，缩到 {sc:.2f} 倍，{total // 1024} KB')
    return out


def write_evohi(zo, sid, hdir):
    """进化过场的高清人物层（uma3d/render_all.py 的 <编号>/hi/NNN.png：只有人物、2 倍分辨率、
    只留进化时屏幕看得见的高度 HI_Y）：裁到人物范围，按 EVOHI_SCALE 存进 <编号>/x/。"""
    import numpy as np
    fs = sorted(f for f in os.listdir(hdir) if f.endswith('.png'))
    meta = json.load(open(os.path.join(os.path.dirname(hdir), 'meta.json')))
    frames = [Image.open(os.path.join(hdir, f)).convert('RGBA') for f in fs]
    r = None
    for f in frames:
        bb = f.getchannel('A').point(lambda v: 255 if v > 2 else 0).getbbox()
        if bb:
            r = bb if r is None else (min(r[0], bb[0]), min(r[1], bb[1]), max(r[2], bb[2]), max(r[3], bb[3]))
    if r is None:
        return None
    W, H = frames[0].size
    r = (max(0, r[0] - PAD), max(0, r[1] - PAD), min(W, r[2] + PAD), min(H, r[3] + PAD))
    res = 2.0
    size = (round((r[2] - r[0]) / res * EVOHI_SCALE), round((r[3] - r[1]) / res * EVOHI_SCALE))
    total = 0
    for i, f in enumerate(frames):
        buf = io.BytesIO()
        f.crop(r).resize(size, Image.LANCZOS).save(buf, 'WEBP', quality=90, alpha_quality=100, method=4)
        zo.writestr(f'{sid}/x/{i:03d}.webp', buf.getvalue())
        total += buf.tell()
    y0 = HI_Y0
    rect = [round(r[0] / res, 2), round(y0 + r[1] / res, 2), round(r[2] / res, 2), round(y0 + r[3] / res, 2)]
    print(sid, f'进化高清人物层 {len(frames)} 帧 {size}，{total // 1024} KB')
    return {'fps': meta['fps'], 'frames': len(frames), 'rect': rect, 'scale': EVOHI_SCALE}


HI_Y0 = 176                # 和 uma3d/render_all.py 的 HI_Y[0] 一致


def write_spine(zo, sid, sdir):
    """骨骼动画版（uma3d/spine_export.py 的 <编号>.json + <编号>.png，Spine 3.8 格式、预乘透明的图集页）
    → <编号>/s/skel.json + s/page.webp（换回普通透明）。"""
    import numpy as np
    js, png = os.path.join(sdir, f'{sid}.json'), os.path.join(sdir, f'{sid}.png')
    if not (os.path.exists(js) and os.path.exists(png)):
        return False
    zo.writestr(f'{sid}/s/skel.json', open(js, 'rb').read())
    a = np.asarray(Image.open(png).convert('RGBA'), np.float32)
    al = a[..., 3:4]
    a[..., :3] = np.where(al > 0, np.clip(a[..., :3] * 255.0 / np.maximum(al, 1), 0, 255), 0)
    buf = io.BytesIO()
    Image.fromarray((a + 0.5).astype(np.uint8), 'RGBA').save(buf, 'WEBP', lossless=True, method=4)
    zo.writestr(f'{sid}/s/page.webp', buf.getvalue())
    print(sid, f'骨骼动画版：骨骼 {os.path.getsize(js) >> 10} KB，图集 {buf.tell() >> 10} KB')
    return True


def main(src, pack_path, out=None, emote_src=None, evohi_src=None, spine_src=None):
    out = out or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '影之诗赛马娘动画数据.zip')
    z = zipfile.ZipFile(pack_path)
    leaders = {str(L['id']): L for L in json.loads(z.read('pack.json'))['leaders'] if L.get('static')}
    pack = None
    if emote_src:
        from svwb_skinswap import classic
        pack = classic.Pack(pack_path)
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED) as zo:
        for sid in sorted(os.listdir(src)):
            mp = os.path.join(src, sid, 'meta.json')
            if sid not in leaders or not os.path.exists(mp):
                continue
            meta = json.load(open(mp))
            frames = [Image.open(os.path.join(src, sid, f'{i:03d}.png')).convert('RGBA') for i in range(meta['frames'])]
            i0, n = sub_loop(frames)
            if n < len(frames):
                print(sid, f'待机一圈 {len(frames)} 帧，取首尾相接的子循环：第 {i0} 帧起 {n} 帧')
                frames = frames[i0:i0 + n]
            box = pack_box(z, leaders[sid])
            if box is None:
                print(sid, '算不出官方立绘裁切框，跳过')
                continue
            r = None
            for f in frames:
                bb = f.getchannel('A').point(lambda v: 255 if v > 2 else 0).getbbox()
                if bb:
                    r = bb if r is None else (min(r[0], bb[0]), min(r[1], bb[1]), max(r[2], bb[2]), max(r[3], bb[3]))
            W, H = frames[0].size
            res = W / 1024.0                         # 渲染帧每个立绘坐标几像素（2 倍渲染是 2）
            r = (max(0, r[0] - PAD), max(0, r[1] - PAD), min(W, r[2] + PAD), min(H, r[3] + PAD))
            sc = min(IDLE_SCALE, res)
            size = (round((r[2] - r[0]) / res * sc), round((r[3] - r[1]) / res * sc))
            total = 0
            for i, f in enumerate(frames):
                buf = io.BytesIO()
                f.crop(r).resize(size, Image.LANCZOS).save(buf, 'WEBP', quality=92, alpha_quality=100, method=4)
                zo.writestr(f'{sid}/{i:03d}.webp', buf.getvalue())
                total += buf.tell()
            info = {'fps': meta['fps'], 'frames': len(frames), 'box': box, 'rect': [round(v / res, 2) for v in r], 'scale': round(sc, 3)}
            ed = os.path.join(emote_src, sid) if emote_src else None
            if ed and os.path.isdir(ed):
                view = emote_window(pack, sid, box)
                info['view'] = round(view, 1) if view else None    # 战斗模型里待机帧也只用这以上的部分（classic.static_idle）
                info['emotes'] = write_emotes(zo, sid, ed, view)
            hd = os.path.join(evohi_src, sid, 'hi') if evohi_src else None
            if hd and os.path.isdir(hd):
                eh = write_evohi(zo, sid, hd)
                if eh and eh['frames'] == ((leaders[sid].get('frame') or {}).get('evolve_frames') or eh['frames']):
                    info['evo_hi'] = eh
                elif eh:
                    print(sid, '高清人物层帧数和数据包里的进化帧对不上，不用')
            if spine_src and write_spine(zo, sid, spine_src):
                info['spine'] = True
            zo.writestr(f'{sid}/meta.json', json.dumps(info))
            print(sid, {k: v for k, v in info.items() if k != 'emotes'}, f'待机 {total // 1024} KB')
    print('写好', out, os.path.getsize(out) // 1024, 'KB')


if __name__ == '__main__':
    args = sys.argv[1:]
    emote = evohi = spine = None
    if '--spine' in args:
        i = args.index('--spine')
        spine = args[i + 1]
        del args[i:i + 2]
    if '--emote' in args:
        i = args.index('--emote')
        emote = args[i + 1]
        del args[i:i + 2]
    if '--evohi' in args:
        i = args.index('--evohi')
        evohi = args[i + 1]
        del args[i:i + 2]
    main(*args, emote_src=emote, evohi_src=evohi, spine_src=spine)
