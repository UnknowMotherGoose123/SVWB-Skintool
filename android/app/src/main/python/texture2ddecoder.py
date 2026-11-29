"""手机版的 texture2ddecoder 兼容模块（原库没有安卓版）：接口和原库一致，底层是 libsvtex.so。
ASTC 解码 UnityPy 走的是 astc_encoder，这里不需要。"""
from _svtex import crunch as _crunch, decode as _dec


def decode_etc1(data, w, h): return _dec(1, data, w, h)
def decode_etc2(data, w, h): return _dec(2, data, w, h)
def decode_etc2a1(data, w, h): return _dec(3, data, w, h)
def decode_etc2a8(data, w, h): return _dec(4, data, w, h)
def decode_eacr(data, w, h): return _dec(5, data, w, h)
def decode_eacr_signed(data, w, h): return _dec(6, data, w, h)
def decode_eacrg(data, w, h): return _dec(7, data, w, h)
def decode_eacrg_signed(data, w, h): return _dec(8, data, w, h)
def decode_pvrtc(data, w, h, is2bpp=False): return _dec(9, data, w, h, 1 if is2bpp else 0)
def decode_atc_rgb4(data, w, h): return _dec(10, data, w, h)
def decode_atc_rgba8(data, w, h): return _dec(11, data, w, h)
def decode_bc1(data, w, h): return _dec(12, data, w, h)
def decode_bc3(data, w, h): return _dec(13, data, w, h)
def decode_bc4(data, w, h): return _dec(14, data, w, h)
def decode_bc5(data, w, h): return _dec(15, data, w, h)
def decode_bc6(data, w, h): return _dec(16, data, w, h)
def decode_bc7(data, w, h): return _dec(17, data, w, h)


def unpack_crunch(data, level=0): return _crunch(False, data, level)
def unpack_unity_crunch(data, level=0): return _crunch(True, data, level)
