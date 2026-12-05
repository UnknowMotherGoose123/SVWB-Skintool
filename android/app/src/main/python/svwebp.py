"""手机版读 WebP：Chaquopy 的 Pillow 没编进 WebP（Image.open 报「cannot identify image file」），
而一代主战者数据包、一代卡背数据包、赛马娘动画数据里的图大多是 WebP（2026-12-05 用户手机日志：一代主战者
「cannot identify image file <_io.BytesIO …>」「放不进原文件，跳过」）。

做法：Pillow 自己能读 WebP 就什么都不做；不能时替换 PIL.Image.open——Pillow 认不出、而数据是 WebP 的，
交给安卓系统自带的 BitmapFactory 解码（系统原生支持 WebP，含透明），按行分段取像素拼成 Pillow 图片，
避免大图（8192 宽）一次在 Java 堆里放一整张。"""
import io

_ROWS = 256          # 每次从 Bitmap 取多少行像素（int[] 大小 = 宽 × 行数）


def _read_all(fp):
    if isinstance(fp, (bytes, bytearray)):
        return bytes(fp)
    if isinstance(fp, str):
        with open(fp, 'rb') as f:
            return f.read()
    try:
        fp.seek(0)
    except Exception:
        pass
    return fp.read()


def decode_webp(data):
    """WebP 字节 → PIL RGBA 图片（安卓 BitmapFactory 解码，不预乘透明）。"""
    from java import jarray, jclass, jint
    from PIL import Image
    BitmapFactory = jclass('android.graphics.BitmapFactory')
    opts = jclass('android.graphics.BitmapFactory$Options')()
    opts.inPremultiplied = False
    opts.inPreferredConfig = jclass('android.graphics.Bitmap$Config').ARGB_8888
    bmp = BitmapFactory.decodeByteArray(data, 0, len(data), opts)
    if bmp is None:
        raise OSError('安卓系统也解不开这张 WebP 图片')
    try:
        w, h = bmp.getWidth(), bmp.getHeight()
        out = Image.new('RGBA', (w, h))
        rows = max(1, min(_ROWS, h))
        buf = jarray(jint)(w * rows)
        y = 0
        while y < h:
            n = min(rows, h - y)
            # getPixels 返回不预乘的 ARGB int；内存里（小端）是 B G R A 四个字节
            bmp.getPixels(buf, 0, w, 0, y, w, n)
            raw = bytes(memoryview(buf).cast('B'))[:w * n * 4]
            out.paste(Image.frombytes('RGBA', (w, n), raw, 'raw', 'BGRA'), (0, y))
            y += n
        return out
    finally:
        bmp.recycle()


def install():
    """Pillow 读不了 WebP 时，给 Image.open 加上「交给安卓解码」的兜底。重复调用无害。"""
    from PIL import Image
    try:
        from PIL import features
        if features.check('webp'):
            return False
    except Exception:
        pass
    if getattr(Image.open, '_sv_webp', False):
        return True
    orig = Image.open

    def open_(fp, mode='r', formats=None):
        try:
            return orig(fp, mode, formats) if formats is not None else orig(fp, mode)
        except Exception:
            data = _read_all(fp)
            if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
                return decode_webp(data)
            if not isinstance(fp, (str, bytes, bytearray)):
                fp = io.BytesIO(data)              # 原来的文件位置已经被读走，换个新的再交给 Pillow 报原来的错
            return orig(fp, mode, formats) if formats is not None else orig(fp, mode)
    open_._sv_webp = True
    Image.open = open_
    return True
