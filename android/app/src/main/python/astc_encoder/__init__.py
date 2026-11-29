"""手机版的 astc_encoder 兼容模块（只实现 UnityPy 用到的那部分接口）：底层是 libsvtex.so 里的 Arm astcenc。

和原库的区别：
- 只支持 LDR、8 位 RGBA（游戏贴图都是这种），HDR 会报错；
- UnityPy 编码时要求 quality=100（穷举），手机上一张大图要几分钟，这里最高按 MAX_QUALITY 编码。
"""
import ctypes
import enum
import os

from _svtex import lib

MAX_QUALITY = 60.0          # astcenc 的 medium 档：画质和 thorough 差别很小，速度快一个数量级


class ASTCType(enum.IntEnum):
    U8 = 0
    F16 = 1
    F32 = 2


class ASTCProfile(enum.IntEnum):
    LDR_SRGB = 0
    LDR = 1
    HDR_RGB_LDR_A = 2
    HDR = 3


class ASTCConfigFlags(enum.IntFlag):
    MAP_NORMAL = 1 << 0
    USE_DECODE_UNORM8 = 1 << 1
    USE_ALPHA_WEIGHT = 1 << 2
    USE_PERCEPTUAL = 1 << 3
    DECOMPRESS_ONLY = 1 << 4
    SELF_DECOMPRESS_ONLY = 1 << 5
    MAP_RGBM = 1 << 6


class ASTCSwizzle:
    def __init__(self, r=0, g=1, b=2, a=3):
        self.r, self.g, self.b, self.a = r, g, b, a

    @classmethod
    def from_str(cls, s):
        if s.upper() != 'RGBA':
            raise NotImplementedError('手机版只支持 RGBA 通道顺序')
        return cls()


class ASTCImage:
    def __init__(self, data_type, dim_x, dim_y, dim_z=1, data=None):
        if data_type != ASTCType.U8:
            raise NotImplementedError('手机版只支持 8 位贴图')
        self.data_type, self.dim_x, self.dim_y, self.dim_z = data_type, dim_x, dim_y, dim_z
        self.data = data


class ASTCConfig:
    def __init__(self, profile, block_x, block_y, block_z=1, quality=60.0, flags=0):
        if profile in (ASTCProfile.HDR, ASTCProfile.HDR_RGB_LDR_A):
            raise NotImplementedError('手机版不支持 HDR 的 ASTC 贴图')
        self.profile, self.block_x, self.block_y, self.block_z = profile, block_x, block_y, block_z
        self.quality, self.flags = quality, flags


class ASTCContext:
    def __init__(self, config, threads=None):
        self.config = config
        self.threads = threads or min(8, os.cpu_count() or 4)

    def _size(self, w, h):
        c = self.config
        return ((w + c.block_x - 1) // c.block_x) * ((h + c.block_y - 1) // c.block_y) * 16

    def compress(self, image, swizzle=None):
        c = self.config
        w, h = image.dim_x, image.dim_y
        n = self._size(w, h)
        out = ctypes.create_string_buffer(n)
        e = lib().sv_astc_compress(bytes(image.data), w, h, c.block_x, c.block_y,
                                   min(float(c.quality), MAX_QUALITY), self.threads, out, n)
        if e:
            raise RuntimeError(f'ASTC 编码失败（astcenc 错误 {e}）')
        return out.raw

    def decompress(self, data, image, swizzle=None):
        c = self.config
        w, h = image.dim_x, image.dim_y
        out = ctypes.create_string_buffer(w * h * 4)
        data = bytes(data)
        e = lib().sv_astc_decompress(data, len(data), w, h, c.block_x, c.block_y, out)
        if e:
            raise RuntimeError(f'ASTC 解码失败（astcenc 错误 {e}）')
        image.data = out.raw
        return image
