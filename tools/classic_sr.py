"""Real-ESRGAN（realesr-animevideov3，官方权重）PyTorch 推理：把 classic_upscale.py prep 导出的图集放大 2 倍。
    <装了 torch 的 python> tools/classic_sr.py <权重.pth> <工作目录>
读 <工作目录>/in/*.png（RGB），写 <工作目录>/out/*.png（2 倍大小）。已经有输出的跳过（可中断后接着跑）。
模型是 SRVGGNetCompact（4 倍）：先放大 4 倍再用 Lanczos 缩回 2 倍（和官方 --outscale 2 一样）。
按块推理（fp16，块之间留重叠），2048 的图也不会爆显存。权重只按参数读（weights_only），不执行文件里的代码。
"""
import os
import sys
import time

import numpy as np
import torch
from PIL import Image
from torch import nn
from torch.nn import functional as F


class SRVGGNetCompact(nn.Module):
    """Real-ESRGAN 的紧凑模型（结构照官方 realesrgan/archs/srvgg_arch.py）。"""

    def __init__(self, num_in_ch=3, num_out_ch=3, num_feat=64, num_conv=16, upscale=4):
        super().__init__()
        self.upscale = upscale
        self.body = nn.ModuleList()
        self.body.append(nn.Conv2d(num_in_ch, num_feat, 3, 1, 1))
        self.body.append(nn.PReLU(num_parameters=num_feat))
        for _ in range(num_conv):
            self.body.append(nn.Conv2d(num_feat, num_feat, 3, 1, 1))
            self.body.append(nn.PReLU(num_parameters=num_feat))
        self.body.append(nn.Conv2d(num_feat, num_out_ch * upscale * upscale, 3, 1, 1))
        self.upsampler = nn.PixelShuffle(upscale)

    def forward(self, x):
        out = x
        for layer in self.body:
            out = layer(out)
        out = self.upsampler(out)
        return out + F.interpolate(x, scale_factor=self.upscale, mode='nearest')


def load(weights, dev):
    m = SRVGGNetCompact()
    sd = torch.load(weights, map_location='cpu', weights_only=True)
    sd = sd.get('params', sd.get('params_ema', sd))
    m.load_state_dict(sd, strict=True)
    m.eval().to(dev)
    if dev.type == 'cuda':
        m.half()
    return m


@torch.no_grad()
def upscale(model, img, dev, tile=512, pad=16, scale=4, out_scale=2):
    """模型放大 scale 倍，每块在显卡上直接缩到 out_scale 倍（抗锯齿双三次）再拼：4096 的图放大 4 倍要 16384²，
    整张放内存里要好几 GB，按块缩完再拼只要 out_scale 倍大小的内存。"""
    x = torch.from_numpy(np.asarray(img, np.float32) / 255.0).permute(2, 0, 1)[None]
    _, _, H, W = x.shape
    k = out_scale
    out = np.zeros((H * k, W * k, 3), np.uint8)
    for y0 in range(0, H, tile):
        for x0 in range(0, W, tile):
            y1, x1 = min(y0 + tile, H), min(x0 + tile, W)
            py0, px0, py1, px1 = max(y0 - pad, 0), max(x0 - pad, 0), min(y1 + pad, H), min(x1 + pad, W)
            t = x[:, :, py0:py1, px0:px1].to(dev)
            if dev.type == 'cuda':
                t = t.half()
            r = model(t).float()
            if k != scale:
                r = F.interpolate(r, scale_factor=k / scale, mode='bicubic', antialias=True, align_corners=False)
            oy, ox = (y0 - py0) * k, (x0 - px0) * k
            blk = r[0, :, oy:oy + (y1 - y0) * k, ox:ox + (x1 - x0) * k].clamp(0, 1)
            out[y0 * k:y1 * k, x0 * k:x1 * k] = (blk.permute(1, 2, 0).cpu().numpy() * 255.0 + 0.5).astype(np.uint8)
    return Image.fromarray(out, 'RGB')


def main(weights, work):
    dev = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    print('设备', dev, torch.cuda.get_device_name(0) if dev.type == 'cuda' else '', flush=True)
    model = load(weights, dev)
    src, dst = os.path.join(work, 'in'), os.path.join(work, 'out')
    os.makedirs(dst, exist_ok=True)
    names = sorted(n for n in os.listdir(src) if n.endswith('.png'))
    t0 = time.time()
    for i, n in enumerate(names):
        p = os.path.join(dst, n)
        if os.path.exists(p):
            continue
        im = Image.open(os.path.join(src, n)).convert('RGB')
        big = upscale(model, im, dev)
        big.save(p + '.tmp.png')
        os.replace(p + '.tmp.png', p)
        print(f'{i + 1}/{len(names)} {n} {im.size} → {big.size}  {time.time() - t0:.0f}s', flush=True)
    print('完成', len(names))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
