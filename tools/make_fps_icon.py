"""生成帧率工具的图标 fps_icon.ico（深色圆角方块 + 金色「120」+ 底部速度条）。"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

S = 512


def font(size):
    for name in ('arialbd.ttf', 'segoeuib.ttf', 'arial.ttf'):
        try:
            return ImageFont.truetype(os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts', name), size)
        except Exception:
            continue
    return ImageFont.load_default()


def main(out):
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    bg = Image.new('RGBA', (S, S))
    px = bg.load()
    for y in range(S):
        for x in range(S):
            t = (x + y) / (2 * S)
            px[x, y] = (int(34 - 20 * t), int(28 - 14 * t), int(66 - 36 * t), 255)
    mask = Image.new('L', (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], int(S * 0.2), fill=255)
    img.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(img)
    f = font(int(S * 0.40))
    text = '120'
    box = d.textbbox((0, 0), text, font=f)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((S - w) / 2 - box[0], S * 0.40 - h / 2 - box[1]), text, font=f, fill=(240, 195, 90, 255))
    # 速度条
    y0, y1 = int(S * 0.70), int(S * 0.80)
    x0, x1 = int(S * 0.16), int(S * 0.84)
    d.rounded_rectangle([x0, y0, x1, y1], (y1 - y0) // 2, fill=(60, 54, 110, 255))
    d.rounded_rectangle([x0, y0, x0 + int((x1 - x0) * 0.82), y1], (y1 - y0) // 2, fill=(240, 195, 90, 255))
    img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print('icon ->', out)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fps_icon.ico'))
