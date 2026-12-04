"""打包一代主战者数据包的最后一步：找每位主战者脸的位置，写进 pack.json。
    python tools/classic_face.py <数据包.svpack> <spine-core 4.2 的 iife 文件>

写两样：
  L['face']          全身立绘 base 里的脸框 [x0, y0, x1, y1, 相关度]（像素，y 向下）：卡组横幅、匹配立绘等静态图按它裁
  L['frame']['face'] 骨骼（转 4.2、未摆放）待机首帧里的脸框 [x0, y0, x1, y1, 相关度]（骨骼单位，y 向上）：
                     战斗模型、对战开场按它摆放（骨骼里叫 head 的插槽有的连头发帽子特效一起算，有的根本不是头）
找法都是用主战者自带的脸部特写 thumb 做模板匹配（classic.face_box / _ncc_map）。骨骼的脸是把待机首帧画出来再找。
要先跑过 build_classic_pack.py --frames（要用它算的全身框）。
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from svwb_skinswap import classic  # noqa: E402

RENDER = 512          # 上半身画成这么大来找脸


def raster(tris, page, view, W, H):
    """三角形画到 W×H（view = 骨骼坐标 x0, y0, x1, y1，y 向上），page 是预乘的 float RGBA。返回预乘 RGBA。"""
    x0, y0, x1, y1 = view
    out = np.zeros((H, W, 4), np.float32)
    sx, sy = W / (x1 - x0), H / (y1 - y0)
    ph, pw = page.shape[:2]
    for t in tris:
        P = np.array([[(t[1 + k * 4] - x0) * sx, (y1 - t[2 + k * 4]) * sy] for k in range(3)])
        UV = np.array([[t[3 + k * 4] * pw, t[4 + k * 4] * ph] for k in range(3)])
        a, blend = t[13], t[14]
        bx0, by0 = np.floor(P.min(0)).astype(int)
        bx1, by1 = np.ceil(P.max(0)).astype(int)
        bx0, by0, bx1, by1 = max(bx0, 0), max(by0, 0), min(bx1, W), min(by1, H)
        if bx1 <= bx0 or by1 <= by0:
            continue
        M = np.array([[P[1, 0] - P[0, 0], P[2, 0] - P[0, 0]], [P[1, 1] - P[0, 1], P[2, 1] - P[0, 1]]])
        if abs(np.linalg.det(M)) < 1e-9:
            continue
        Mi = np.linalg.inv(M)
        yy, xx = np.mgrid[by0:by1, bx0:bx1]
        px, py = xx + 0.5 - P[0, 0], yy + 0.5 - P[0, 1]
        l1 = Mi[0, 0] * px + Mi[0, 1] * py
        l2 = Mi[1, 0] * px + Mi[1, 1] * py
        m = (l1 >= -1e-4) & (l2 >= -1e-4) & (l1 + l2 <= 1 + 1e-4)
        if not m.any():
            continue
        u = UV[0, 0] + l1 * (UV[1, 0] - UV[0, 0]) + l2 * (UV[2, 0] - UV[0, 0])
        v = UV[0, 1] + l1 * (UV[1, 1] - UV[0, 1]) + l2 * (UV[2, 1] - UV[0, 1])
        src = page[np.clip(v.astype(int), 0, ph - 1), np.clip(u.astype(int), 0, pw - 1)] * a
        dst = out[by0:by1, bx0:bx1]
        if blend == 1:                    # 叠加：不改透明度
            new = dst + np.concatenate([src[..., :3], np.zeros_like(src[..., 3:])], -1)
        else:
            new = src + dst * (1 - src[..., 3:4])
        out[by0:by1, bx0:bx1] = np.where(m[..., None], new, dst)
    return np.clip(out, 0, 1)


def face_search(im, thumb, work=384):
    """骨骼画面里找脸：和 classic.face_box 一样，脸框边长限定在画面宽的 9%～52%。"""
    k = work / im.width

    def gray(x):
        c = Image.new('RGBA', x.size, (128, 128, 128, 255))
        c.alpha_composite(x.convert('RGBA'))
        return np.asarray(c.convert('L'), np.float64)
    F = gray(im.resize((work, round(im.height * k)), Image.BILINEAR))
    tw, th = thumb.size
    tin = thumb.crop((int(.2 * tw), int(.2 * th), int(.8 * tw), int(.8 * th)))
    best = None
    for n in sorted({int(round(x)) for x in np.geomspace(34, 200, 36)}):
        if n >= min(F.shape):
            continue
        m = classic._ncc_map(F, gray(tin.resize((n, n), Image.BILINEAR)))
        iy, ix = np.unravel_index(np.argmax(m), m.shape)
        if best is None or m[iy, ix] > best[4]:
            best = [ix / k, iy / k, (ix + n) / k, (iy + n) / k, float(m[iy, ix])]
    return best if best and best[4] > 0.5 else None


def skeleton_face(tris, page, thumb):
    """骨骼待机首帧里的脸框（骨骼坐标，y 向上）+ 相关度，找不到返回 None。
    先按全部三角形低分辨率画一遍得到人物的透明范围，再画人物上半身（顶部往下约一半身高）找脸。"""
    v = np.array([[t[1 + j * 4], t[2 + j * 4]] for t in tris for j in range(3)])
    if not len(v):
        return None
    bx0, by0, bx1, by1 = v[:, 0].min(), v[:, 1].min(), v[:, 0].max(), v[:, 1].max()
    bs = max(bx1 - bx0, by1 - by0, 1.0)
    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
    bview = (cx - bs / 2, cy - bs / 2, cx + bs / 2, cy + bs / 2)
    lo = raster(tris, page, bview, 256, 256)[..., 3]
    ys, xs = np.where(lo > 0.2)
    if not len(xs):
        return None
    u = bs / 256
    ax0, ax1 = bview[0] + xs.min() * u, bview[0] + (xs.max() + 1) * u
    ay1, ay0 = bview[3] - ys.min() * u, bview[3] - (ys.max() + 1) * u
    side = max(min(ax1 - ax0, (ay1 - ay0) * 0.6), (ay1 - ay0) * 0.45, 1.0)
    cx = (ax0 + ax1) / 2
    view = (cx - side / 2, ay1 - side, cx + side / 2, ay1)
    img = raster(tris, page, view, RENDER, RENDER)
    a = img[..., 3:4]
    rgba = np.concatenate([np.clip(img[..., :3] / np.maximum(a, 1e-6), 0, 1), a], -1)
    r = face_search(Image.fromarray((rgba * 255).astype(np.uint8), 'RGBA'), thumb)
    if not r:
        return None
    sc = side / RENDER
    return [round(float(view[0] + r[0] * sc), 1), round(float(view[3] - r[3] * sc), 1),
            round(float(view[0] + r[2] * sc), 1), round(float(view[3] - r[1] * sc), 1), round(r[4], 3)]


def main(pack_path, spine_core_js):
    zin = zipfile.ZipFile(pack_path)
    meta = json.loads(zin.read('pack.json'))
    img = lambda n: Image.open(io.BytesIO(zin.read(n))).convert('RGBA')  # noqa: E731
    tmp = tempfile.mkdtemp(prefix='svface_')
    try:
        items = []
        for L in meta['leaders']:
            f = L['files']
            if 'thumb' not in f:
                continue
            if 'base' in f:
                r = classic.face_box(img(f['base']), img(f['thumb']))
                if r:
                    L['face'] = r
                else:
                    L.pop('face', None)
            d = classic.convert_skeleton(json.loads(zin.read(f['skel']).decode('utf-8-sig')), ('JP', 'US'))
            classic.hide_background(d, keep_bg=False)
            j, a = os.path.join(tmp, f"{L['id']}.json"), os.path.join(tmp, f"{L['id']}.atlas")
            open(j, 'w', encoding='utf-8').write(classic.dumps(d))
            open(a, 'wb').write(zin.read(f['atlas']))
            items.append({'id': str(L['id']), 'skel': j, 'atlas': a, 'anim': 'idle'})
        lst, res = os.path.join(tmp, 'list.json'), os.path.join(tmp, 'tris.json')
        json.dump(items, open(lst, 'w', encoding='utf-8'))
        js = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'classic_tris.js')
        subprocess.run(['node', js, spine_core_js, lst, res], check=True, capture_output=True)
        tris = json.load(open(res, encoding='utf-8'))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    miss = []
    for L in meta['leaders']:
        t = tris.get(str(L['id'])) or {}
        fr = L.setdefault('frame', {})
        fr.pop('face', None)
        if not t.get('tris'):
            continue
        page = img(L['files']['tex'])
        if page.width > 2048 or page.height > 2048:
            page = page.resize((min(page.width, 2048), min(page.height, 2048)), Image.BILINEAR)
        p = np.asarray(page, np.float32) / 255
        p = p.copy()
        p[..., :3] *= p[..., 3:4]
        r = skeleton_face(t['tris'], p, img(L['files']['thumb']))
        if r:
            fr['face'] = r
        else:
            miss.append(f"{L['id']} {classic.leader_name(L)}")
        print(L['id'], classic.leader_name(L), '立绘', L.get('face'), '骨骼', r, flush=True)
    out = pack_path + '.tmp'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED, allowZip64=True) as zo:
        for info in zin.infolist():
            if info.filename != 'pack.json':
                zo.writestr(info, zin.read(info))
        zo.writestr('pack.json', json.dumps(meta, ensure_ascii=False, indent=1))
    zin.close()
    os.replace(out, pack_path)
    print('骨骼里没找到脸（摆放用原来的头部框）：', len(miss), miss)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
