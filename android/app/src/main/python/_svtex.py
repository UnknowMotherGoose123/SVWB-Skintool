"""加载 libsvtex.so（贴图编解码本地库，见 android/native/svtex.cpp），给几个兼容模块共用。"""
import ctypes
import os

_lib = None


def lib():
    global _lib
    if _lib is not None:
        return _lib
    try:
        L = ctypes.CDLL('libsvtex.so')
    except OSError:
        from com.chaquo.python import Python
        d = str(Python.getPlatform().getApplication().getApplicationInfo().nativeLibraryDir)
        L = ctypes.CDLL(os.path.join(d, 'libsvtex.so'))
    c_p, c_u8p, c_u32p = ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint32)
    L.sv_decode.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_long, ctypes.c_long, c_p, ctypes.c_int]
    L.sv_decode.restype = ctypes.c_int
    L.sv_crunch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32,
                            ctypes.POINTER(c_u8p), c_u32p]
    L.sv_crunch.restype = ctypes.c_int
    L.sv_free.argtypes = [c_u8p]
    L.sv_etc_compress.argtypes = [ctypes.c_int, c_p, ctypes.c_uint32, ctypes.c_uint32, c_p]
    L.sv_etc_compress.restype = ctypes.c_int
    L.sv_astc_compress.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_float, ctypes.c_int, c_p, ctypes.c_size_t]
    L.sv_astc_compress.restype = ctypes.c_int
    L.sv_astc_decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, c_p]
    L.sv_astc_decompress.restype = ctypes.c_int
    _lib = L
    return L


def decode(kind, data, w, h, extra=0):
    """返回 w*h 个 BGRA 像素（和原版 texture2ddecoder 一样）。"""
    out = ctypes.create_string_buffer(w * h * 4)
    if not lib().sv_decode(kind, bytes(data), w, h, out, extra):
        raise RuntimeError('Decoding failed')
    return out.raw


def crunch(unity, data, level=0):
    p = ctypes.POINTER(ctypes.c_uint8)()
    n = ctypes.c_uint32(0)
    ok = lib().sv_crunch(1 if unity else 0, bytes(data), len(data), level, ctypes.byref(p), ctypes.byref(n))
    try:
        if not ok:
            raise RuntimeError('Unpacking failed')
        return ctypes.string_at(p, n.value)
    finally:
        if p:
            lib().sv_free(p)
