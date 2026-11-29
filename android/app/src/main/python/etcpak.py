"""手机版的 etcpak 兼容模块：只实现手机贴图会用到的 ETC 编码（BC 系列是电脑用的，手机版用不到）。"""
import ctypes

from _svtex import lib


def _compress(kind, data, w, h, ratio):
    if w % 4 or h % 4:
        raise ValueError('width or height not multiple of 4')
    src = ctypes.create_string_buffer(bytes(data), w * h * 4)
    out = ctypes.create_string_buffer(w * h // ratio)
    if not lib().sv_etc_compress(kind, src, w, h, out):
        raise RuntimeError('ETC compression failed')
    return out.raw


def compress_etc1_rgb(data, w, h): return _compress(1, data, w, h, 2)
def compress_etc2_rgb(data, w, h): return _compress(2, data, w, h, 2)
def compress_etc2_rgba(data, w, h): return _compress(3, data, w, h, 1)


def _missing(*a, **k):
    raise NotImplementedError('手机版没有带 BC 系列编码（手机游戏用的是 ASTC/ETC）')


compress_bc1 = compress_bc3 = compress_bc4 = compress_bc5 = compress_bc7 = _missing
compress_etc1_rgb_dither = compress_etc1_rgb
