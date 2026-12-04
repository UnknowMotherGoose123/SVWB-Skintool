"""一代主战者数据包超分（Real-ESRGAN realesr-animevideov3，放大 2 倍）：
  1) python tools/classic_upscale.py prep <数据包> <工作目录>
       导出要放大的图到 <工作目录>/in/<名字>.png（透明区域先用周围颜色填满，免得超分后边缘发黑），透明度单独存 alpha/：
       - 模型图集：<编号>.png（2026-12-01 起 4096 的也放大成 8192：一代手机版本来就只放了半分辨率，
         二代显示得更大所以糊；放进二代原文件时放不下工具会自动缩回去，缩回去也比原图清楚）
       - 立绘：<编号>__base/win/lose/profile.png（对战开场、卡组横幅、匹配界面等静态图都从这几张裁，1024 → 2048）
  2) 超分：<装了 torch 的 python> tools/classic_sr.py <权重.pth> <工作目录>（或官方 realesrgan-ncnn-vulkan，-s 2）
  3) python tools/classic_upscale.py pack <数据包> <工作目录> <新数据包>
       超分后的颜色 + 放大 2 倍的透明度合成，替换进数据包另存一份（图集坐标按比例算，骨骼和图集文本不用改）
"""
import io
import json
import os
import sys
import zipfile

import numpy as np
from PIL import Image, ImageFilter

MAX_SRC = 4096
PORTRAITS = ('base', 'win', 'lose', 'profile')


def bleed(img):
    """透明像素的颜色用周围不透明像素的颜色填上（多级模糊，按透明度加权）。"""
    a = np.asarray(img, np.float32)
    al = a[..., 3:4] / 255.0
    out = a[..., :3].copy()
    known = al[..., 0] > 0.02
    pm = a[..., :3] * al
    for r in (1, 2, 4, 8, 16, 32, 64, 128):
        if known.all():
            break
        blur = lambda x: np.asarray(Image.fromarray(x).filter(ImageFilter.GaussianBlur(r)), np.float32)  # noqa: E731
        num = np.stack([blur(np.uint8(np.clip(pm[..., c], 0, 255))) for c in range(3)], -1)
        den = blur(np.uint8(np.clip(al[..., 0] * 255, 0, 255)))[..., None] / 255.0
        ok = (den[..., 0] > 0.01) & ~known
        out[ok] = (num[ok] / den[ok])
        known = known | ok
    return Image.fromarray(np.uint8(np.clip(out, 0, 255)), 'RGB')


def items(meta):
    """(输出名字, 数据包里的文件) 列表。"""
    for L in meta['leaders']:
        k = str(L['id'])
        yield k, L['files']['tex']
        for p in PORTRAITS:
            if p in L['files']:
                yield f'{k}__{p}', L['files'][p]


def prep(pack_path, work):
    z = zipfile.ZipFile(pack_path)
    meta = json.loads(z.read('pack.json'))
    os.makedirs(os.path.join(work, 'in'), exist_ok=True)
    os.makedirs(os.path.join(work, 'alpha'), exist_ok=True)
    n = 0
    for name, f in items(meta):
        p = os.path.join(work, 'in', name + '.png')
        if os.path.exists(p):
            n += 1
            continue
        im = Image.open(io.BytesIO(z.read(f))).convert('RGBA')
        if max(im.size) > MAX_SRC:
            continue
        bleed(im).save(p)
        im.getchannel('A').save(os.path.join(work, 'alpha', name + '.png'))
        n += 1
        print(name, im.size, flush=True)
    print('要超分的图：', n, '张')


def webp(img, q=95):
    bio = io.BytesIO()
    img.save(bio, 'WEBP', quality=q, method=5, alpha_quality=100)
    return bio.getvalue()


def pack(pack_path, work, out_path):
    z = zipfile.ZipFile(pack_path)
    meta = json.loads(z.read('pack.json'))
    done = {}
    by_leader = {str(L['id']): L for L in meta['leaders']}
    for name, f in items(meta):
        p = os.path.join(work, 'out', name + '.png')
        if not os.path.exists(p):
            continue
        rgb = Image.open(p).convert('RGB')
        a = Image.open(os.path.join(work, 'alpha', name + '.png')).convert('L')
        if a.size[0] * 2 != rgb.size[0] or a.size[1] * 2 != rgb.size[1]:
            print(name, '尺寸不对，跳过', a.size, rgb.size)
            continue
        img = rgb.copy()
        img.putalpha(a.resize(rgb.size, Image.LANCZOS))
        done[f] = webp(img)
        L = by_leader[name.split('__')[0]]
        if '__' in name:
            L.setdefault('upscaled_img', []).append(name.split('__')[1])
        else:
            L['upscaled'] = 2
        print(name, a.size, '→', rgb.size, flush=True)
    meta['upscaled'] = 'Real-ESRGAN realesr-animevideov3 ×2（图集和立绘）'
    tmp = out_path + '.tmp'
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_STORED, allowZip64=True) as zo:
        for info in z.infolist():
            if info.filename == 'pack.json':
                continue
            zo.writestr(info, done[info.filename] if info.filename in done else z.read(info))
        zo.writestr('pack.json', json.dumps(meta, ensure_ascii=False, indent=1))
    os.replace(tmp, out_path)
    print(f'完成：{len(done)} 张图换成超分版 → {out_path}（{os.path.getsize(out_path) / 1e6:.0f} MB）')


if __name__ == '__main__':
    if sys.argv[1] == 'prep':
        prep(sys.argv[2], sys.argv[3])
    else:
        pack(sys.argv[2], sys.argv[3], sys.argv[4])
