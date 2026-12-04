"""把一代主战者边框（ui_md_encampment_* / ui_tx_encampment_*）烘培为二代可直接使用的圆形主战者框与遮罩，
输出 svwb_skinswap/data/classic_frames.zip。

用法：
    python tools/build_classic_frames.py <一代边框.zip路径>
"""
import io
import os
import re
import sys
import zipfile

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_ZIP = os.path.join(ROOT, 'svwb_skinswap', 'data', 'classic_frames.zip')

SV2_W, SV2_H = 500, 480
SV2_RX, SV2_RY = 206.0, 195.0


def _parse_obj(txt: str):
    vs, vts, faces = [], [], []
    for line in txt.splitlines():
        if line.startswith('v '):
            _, x, y, _ = line.split()[:4]
            vs.append((-float(x), float(y)))
        elif line.startswith('vt '):
            _, u, v = line.split()[:3]
            vts.append((float(u), float(v)))
        elif line.startswith('f '):
            pts = line.split()[1:]
            idx = []
            for p in pts:
                parts = p.split('/')
                vi = int(parts[0]) - 1
                ti = int(parts[1]) - 1 if len(parts) > 1 and parts[1] else vi
                idx.append((vi, ti))
            for i in range(1, len(idx) - 1):
                faces.append((idx[0], idx[i], idx[i + 1]))
    return np.array(vs, np.float32), np.array(vts, np.float32), faces


def _rasterize(vs, vts, faces, tex_im: Image.Image, size=1024, world_half=2.85) -> Image.Image:
    tex = np.array(tex_im.convert('RGBA'), dtype=np.uint8)
    th, tw = tex.shape[:2]
    out = np.zeros((size, size, 4), dtype=np.uint8)
    px = (vs[:, 0] / world_half * 0.5 + 0.5) * (size - 1)
    py = (0.5 - vs[:, 1] / world_half * 0.5) * (size - 1)
    for (v0, t0), (v1, t1), (v2, t2) in faces:
        x0, y0 = px[v0], py[v0]
        x1, y1 = px[v1], py[v1]
        x2, y2 = px[v2], py[v2]
        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denom) < 1e-6:
            continue
        minx = max(0, int(np.floor(min(x0, x1, x2))))
        maxx = min(size - 1, int(np.ceil(max(x0, x1, x2))))
        miny = max(0, int(np.floor(min(y0, y1, y2))))
        maxy = min(size - 1, int(np.ceil(max(y0, y1, y2))))
        if maxx < minx or maxy < miny:
            continue
        xs = np.arange(minx, maxx + 1, dtype=np.float32)[None, :]
        ys = np.arange(miny, maxy + 1, dtype=np.float32)[:, None]
        w0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / denom
        w1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / denom
        w2 = 1.0 - w0 - w1
        mask = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not np.any(mask):
            continue
        u = w0 * vts[t0, 0] + w1 * vts[t1, 0] + w2 * vts[t2, 0]
        v = w0 * vts[t0, 1] + w1 * vts[t1, 1] + w2 * vts[t2, 1]
        tx = np.clip(np.round(u * (tw - 1)), 0, tw - 1).astype(np.int32)
        ty = np.clip(np.round((1.0 - v) * (th - 1)), 0, th - 1).astype(np.int32)
        sub = out[miny:maxy + 1, minx:maxx + 1]
        sampled = tex[ty, tx]
        m = mask & (sampled[..., 3] > 0)
        if not np.any(m):
            continue
        sa = sampled[m, 3:4].astype(np.float32) / 255.0
        da = sub[m, 3:4].astype(np.float32) / 255.0
        out_a = sa + da * (1.0 - sa)
        safe_a = np.where(out_a > 1e-5, out_a, 1.0)
        out_rgb = (sampled[m, :3].astype(np.float32) * sa + sub[m, :3].astype(np.float32) * da * (1.0 - sa)) / safe_a
        sub[m, :3] = np.clip(np.round(out_rgb), 0, 255).astype(np.uint8)
        sub[m, 3:4] = np.clip(np.round(out_a * 255.0), 0, 255).astype(np.uint8)
    return Image.fromarray(out, 'RGBA')


def _extract_contour(rgba_np: np.ndarray, n_ang=720):
    h, w = rgba_np.shape[:2]
    alpha = rgba_np[..., 3]
    ys, xs = np.nonzero(alpha > 30)
    cx = 0.5 * (xs.min() + xs.max())
    cy = 0.5 * (ys.min() + ys.max())
    yy, xx = np.mgrid[0:h, 0:w]
    near = (alpha < 20) & (((xx - cx) ** 2 + (yy - cy) ** 2) < (0.28 * min(w, h)) ** 2)
    if np.any(near):
        hy, hx = np.nonzero(near)
        cx, cy = float(hx.mean()), float(hy.mean())

    thetas = np.linspace(-np.pi, np.pi, n_ang, endpoint=False)
    rs = np.linspace(w * 0.14, w * 0.48, 260)
    cos_t, sin_t = np.cos(thetas)[:, None], np.sin(thetas)[:, None]
    sx = np.clip(np.round(cx + rs[None, :] * cos_t), 0, w - 1).astype(np.int32)
    sy = np.clip(np.round(cy + rs[None, :] * sin_t), 0, h - 1).astype(np.int32)
    a_ray = alpha[sy, sx] > 60
    r_in = np.empty(n_ang, dtype=np.float32)
    r_out = np.empty(n_ang, dtype=np.float32)
    for i in range(n_ang):
        hits = np.nonzero(a_ray[i])[0]
        if len(hits):
            r_in[i] = rs[hits[0]]
            r_out[i] = rs[hits[-1]]
        else:
            r_in[i] = w * 0.34
            r_out[i] = w * 0.40

    # Rolling 78th-percentile envelope prevents localized inward jewels/bells from denting the structural rim
    pad = 12
    r_pad = np.concatenate([r_in[-pad:], r_in, r_in[:pad]])
    env_in = np.array([np.percentile(r_pad[i:i + 2 * pad + 1], 76) for i in range(n_ang)], dtype=np.float32)
    fk = np.fft.rfft(env_in)
    fk[9:] = 0
    r_smooth = np.fft.irfft(fk, n=n_ang).astype(np.float32)

    fk_o = np.fft.rfft(r_out)
    fk_o[9:] = 0
    ro_smooth = np.fft.irfft(fk_o, n=n_ang).astype(np.float32)
    return cx, cy, r_smooth, ro_smooth


def _bilinear_sample(arr: np.ndarray, sx: np.ndarray, sy: np.ndarray) -> np.ndarray:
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


def warp_to_sv2_circle(src_im: Image.Image) -> Image.Image:
    """把任意形状的一代边框沿径向轮廓重绘贴合到二代圆形战斗框（500x480）。"""
    src = np.array(src_im.convert('RGBA'), dtype=np.uint8)
    cx_s, cy_s, r_in_t, r_out_t = _extract_contour(src)
    n_ang = len(r_in_t)

    thetas_t = np.linspace(-np.pi, np.pi, n_ang, endpoint=False)
    thick = np.maximum(24.0, r_out_t - r_in_t)
    avail = np.where(np.abs(np.cos(thetas_t)) > 0.7, 245.0 - SV2_RX, 235.0 - SV2_RY)
    # Source is 1024x1024 so ring thickness is roughly ~76..130px; target radial band ~36..44px
    rad_scale = float(np.clip(np.percentile(avail / thick, 10) * 1.12, 0.28, 0.56))

    yy, xx = np.mgrid[0:SV2_H, 0:SV2_W].astype(np.float32)
    dx = xx - (SV2_W * 0.5)
    dy = yy - (SV2_H * 0.5)
    rp = np.hypot(dx, dy)
    theta = np.arctan2(dy, dx)

    r_sv2 = (SV2_RX * SV2_RY) / np.sqrt((SV2_RY * np.cos(theta)) ** 2 + (SV2_RX * np.sin(theta)) ** 2)
    idx_f = (theta + np.pi) / (2.0 * np.pi) * n_ang
    i0 = np.floor(idx_f).astype(np.int32) % n_ang
    i1 = (i0 + 1) % n_ang
    w_i = idx_f - np.floor(idx_f)
    r_in_px = r_in_t[i0] * (1.0 - w_i) + r_in_t[i1] * w_i

    delta = (rp - r_sv2) / rad_scale
    r_src = r_in_px + delta
    sx = cx_s + r_src * np.cos(theta)
    sy = cy_s + r_src * np.sin(theta)
    out = _bilinear_sample(src, sx, sy)

    # Keep small inward jewels/stars intact (~12px inside rim), fade inner hole cleanly so portrait never gets blocked
    inner_fade = np.clip((rp - (r_sv2 - 14.0)) / 4.0, 0.0, 1.0)
    out[..., 3] = np.round(out[..., 3].astype(np.float32) * inner_fade).astype(np.uint8)
    return Image.fromarray(out, 'RGBA')


def build_sv2_mask() -> Image.Image:
    """生成与重绘后二代圆形边框完全贴合的 500x480 头像遮罩（utx_encampment_mask_*）。"""
    yy, xx = np.mgrid[0:SV2_H, 0:SV2_W].astype(np.float32)
    dx = xx - (SV2_W * 0.5)
    dy = yy - (SV2_H * 0.5)
    # Slightly larger (+11px) than inner edge so character sprite hides cleanly underneath frame bezel
    rx, ry = SV2_RX + 11.0, SV2_RY + 11.0
    ell = np.sqrt((dx / rx) ** 2 + (dy / ry) ** 2)
    a = np.clip((1.015 - ell) / 0.02, 0.0, 1.0)
    out = np.zeros((SV2_H, SV2_W, 4), dtype=np.uint8)
    out[..., :3] = 255
    out[..., 3] = np.round(a * 255.0).astype(np.uint8)
    return Image.fromarray(out, 'RGBA')


def main():
    if len(sys.argv) < 2:
        print('用法: python tools/build_classic_frames.py <一代边框.zip>')
        sys.exit(1)
    src_zip = sys.argv[1]
    import UnityPy

    z = zipfile.ZipFile(src_zip)
    by_name = {f.split('/')[-1]: f for f in z.namelist()}

    def load_tex(fn):
        if fn not in by_name:
            return None
        env = UnityPy.load(z.read(by_name[fn]))
        for o in env.objects:
            if o.type.name == 'Texture2D':
                return o.read().image
        return None

    def load_mesh(fn):
        if fn not in by_name:
            return None
        env = UnityPy.load(z.read(by_name[fn]))
        for o in env.objects:
            if o.type.name == 'Mesh':
                return _parse_obj(o.read().export())
        return None

    keys = sorted({re.search(r'ui_tx_encampment_(?:(.+)_)?frame\.unity3d', fn).group(1) or ''
                   for fn in by_name if re.match(r'^ui_tx_encampment_(?:.+_)?frame\.unity3d$', fn)})
    os.makedirs(os.path.dirname(OUT_ZIP), exist_ok=True)
    tmp_zip = OUT_ZIP + '.tmp'
    with zipfile.ZipFile(tmp_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as oz:
        mask_im = build_sv2_mask()
        mbuf = io.BytesIO()
        mask_im.save(mbuf, 'PNG', optimize=True)
        oz.writestr('mask.png', mbuf.getvalue())

        for k in keys:
            pre = f'{k}_' if k else ''
            tex = load_tex(f'ui_tx_encampment_{pre}frame.unity3d') or load_tex(f'ui_md_encampment_{pre}outside.unity3d')
            mesh_out = load_mesh(f'ui_md_encampment_{pre}outside.unity3d') or load_mesh('ui_md_encampment_outside.unity3d')
            if not tex or not mesh_out:
                continue
            hi = _rasterize(mesh_out[0], mesh_out[1], mesh_out[2], tex, size=1024, world_half=2.85)
            sv2_im = warp_to_sv2_circle(hi)
            buf = io.BytesIO()
            sv2_im.save(buf, 'PNG', optimize=True)
            name = k or 'default'
            oz.writestr(f'leader/{name}.png', buf.getvalue())
            print(f'Baked leader/{name}.png ({len(buf.getvalue()) // 1024} KB)')
    os.replace(tmp_zip, OUT_ZIP)
    print(f'Done! -> {OUT_ZIP} ({os.path.getsize(OUT_ZIP) / 1048576:.2f} MB)')


if __name__ == '__main__':
    main()
