"""让文件的 xxHash64 等于指定值：在文件尾部（最后不满 32 字节那段）里的一个 8 字节段填入算出的值。

游戏的资源索引（meta 表 a 的 c 列）记的是每个缓存文件（加密后的原始字节）的 xxh64。
图片、模型这类 AssetBundle 不核对，但语音包（Wwise）读的时候会核对，对不上整包不用。
原地写入的新内容比原文件短、后面是补零区，就在补零区里找一个 8 字节段改掉，使整个文件的 xxh64 和原来一样。

XXH64 处理尾部 8 字节段：h ^= round(0, k); h = rotl(h, 27) * P1 + P4。其后的 4 字节段、单字节和最后的混合
（avalanche）都是可逆的，所以从目标值倒推出这一段处理后应有的 h，再解出 k。
限制：这 8 字节必须落在“最后不满 32 字节”的那段里，即文件长度 % 32 至少 8，且补零区盖住这一段。
"""
import struct

M = (1 << 64) - 1
P1 = 0x9E3779B185EBCA87
P2 = 0xC2B2AE3D27D4EB4F
P3 = 0x165667B19E3779F9
P4 = 0x85EBCA77C2B2AE63
P5 = 0x27D4EB2F165667C5
INV_P1 = pow(P1, -1, 1 << 64)
INV_P2 = pow(P2, -1, 1 << 64)
INV_P3 = pow(P3, -1, 1 << 64)


class ForgeError(ValueError):
    pass


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & M


def _rotr(x, r):
    return ((x >> r) | (x << (64 - r))) & M


def _round(acc, v):
    acc = (acc + v * P2) & M
    return (_rotl(acc, 31) * P1) & M


def _merge(h, v):
    return (((h ^ _round(0, v)) * P1) + P4) & M


def _unxorshift(y, s):
    x = y
    for _ in range(64 // s + 1):
        x = y ^ (x >> s)
    return x


def _avalanche(h):
    h ^= h >> 33
    h = (h * P2) & M
    h ^= h >> 29
    h = (h * P3) & M
    h ^= h >> 32
    return h


def _unavalanche(h):
    h = _unxorshift(h, 32)
    h = (h * INV_P3) & M
    h = _unxorshift(h, 29)
    h = (h * INV_P2) & M
    return _unxorshift(h, 33)


def _head(data, seed=0):
    """处理完所有 32 字节整块、加上长度之后的 h，以及尾部起点。"""
    n = len(data)
    if n >= 32:
        v1 = (seed + P1 + P2) & M
        v2 = (seed + P2) & M
        v3 = seed & M
        v4 = (seed - P1) & M
        end = n - n % 32
        mv = memoryview(data)
        for p in range(0, end, 32):
            a, b, c, d = struct.unpack_from('<4Q', mv, p)
            v1 = _round(v1, a)
            v2 = _round(v2, b)
            v3 = _round(v3, c)
            v4 = _round(v4, d)
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & M
        for v in (v1, v2, v3, v4):
            h = _merge(h, v)
        tail = end
    else:
        h = (seed + P5) & M
        tail = 0
    return (h + n) & M, tail


def _steps(data, tail):
    """尾部的处理步骤：[(种类, 位置, 值)]，种类 8 / 4 / 1。"""
    n, p, out = len(data), tail, []
    while p + 8 <= n:
        out.append((8, p, struct.unpack_from('<Q', data, p)[0]))
        p += 8
    if p + 4 <= n:
        out.append((4, p, struct.unpack_from('<I', data, p)[0]))
        p += 4
    while p < n:
        out.append((1, p, data[p]))
        p += 1
    return out


def _fwd(h, kind, v):
    if kind == 8:
        return ((_rotl(h ^ _round(0, v), 27) * P1) + P4) & M
    if kind == 4:
        return ((_rotl(h ^ ((v * P1) & M), 23) * P2) + P3) & M
    return (_rotl(h ^ ((v * P5) & M), 11) * P1) & M


def _back(h, kind, v):
    if kind == 8:
        return _rotr(((h - P4) * INV_P1) & M, 27) ^ _round(0, v)
    if kind == 4:
        return _rotr(((h - P3) * INV_P2) & M, 23) ^ ((v * P1) & M)
    return _rotr((h * INV_P1) & M, 11) ^ ((v * P5) & M)


def xxh64(data, seed=0):
    """纯 Python 的 XXH64（自检用）。"""
    h, tail = _head(data, seed)
    for kind, _p, v in _steps(data, tail):
        h = _fwd(h, kind, v)
    return _avalanche(h)


def lanes(n):
    """长度为 n 的文件里，可以用来伪造的 8 字节段的起点。"""
    tail = n - n % 32 if n >= 32 else 0
    return list(range(tail, n - 7, 8))


def _claw_dll():
    """多线程爪碰撞搜索（native/xxclaw.c 编出来的库：电脑版 xxclaw.dll，手机版 APK 里的 libxxclaw.so）；加载不了返回 None。"""
    global _CLAW
    if _CLAW is not None:
        return _CLAW or None
    _CLAW = False
    try:
        import ctypes
        import os
        import sys
        here = os.path.dirname(os.path.abspath(__file__))
        cands = [os.path.join(here, 'native', 'xxclaw.dll')]
        if getattr(sys, '_MEIPASS', None):
            cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'native', 'xxclaw.dll'))
        if hasattr(sys, 'getandroidapilevel') or 'ANDROID_ROOT' in os.environ:
            # 手机版：APK 里的原生库（android/app/src/main/jniLibs/arm64-v8a/libxxclaw.so，xxclaw.c 用 NDK 编的），
            # 按名字加载即可（2026-12-05 加，原来手机上没有这个组件，特殊长度的语音包只能保留原语音）
            cands = ['libxxclaw.so']
        for p in cands:
            if p == 'libxxclaw.so' or os.path.isfile(p):
                d = ctypes.CDLL(p)
                u64 = ctypes.c_uint64
                d.xxclaw.argtypes = [u64, u64, u64, u64, u64, ctypes.c_int, ctypes.POINTER(u64), ctypes.POINTER(u64)]
                d.xxclaw.restype = ctypes.c_int
                _CLAW = d
                break
    except Exception:
        _CLAW = False
    return _CLAW or None


_CLAW = None


def _accs(data, end):
    """处理完 [0, end) 这些 32 字节整块后的 4 个累加器。"""
    v1, v2, v3, v4 = (P1 + P2) & M, P2, 0, (-P1) & M
    mv = memoryview(data)
    for p in range(0, end, 32):
        a, b, c, d = struct.unpack_from('<4Q', mv, p)
        v1 = _round(v1, a)
        v2 = _round(v2, b)
        v3 = _round(v3, c)
        v4 = _round(v4, d)
    return v1, v2, v3, v4


def claw_start(n):
    """长度为 n 的文件用爪碰撞伪造时要改的最后一个完整 32 字节块的起点（内容必须在它之前结束）；做不到返回 None。"""
    if n < 64 or _claw_dll() is None:
        return None
    return n - n % 32 - 32


def room(n):
    """长度为 n 的文件里，内容最多能写多长（后面留出伪造校验值要改的那段）；做不到返回 None。"""
    ls = lanes(n)
    if ls:
        return ls[-1]
    return claw_start(n)


def forge_claw(data, target, free_from, threads=None, limit=0):
    """改最后一个完整 32 字节块（4 个 8 字节段，整块都在补零区里）使 xxh64(data) == target。
    文件长度除以 32 余数不到 8（尾部没有能直接解的 8 字节段）时用；DLL 里多线程搜索，一般几秒到几十秒。"""
    import os
    import ctypes
    dll = _claw_dll()
    n = len(data)
    st = claw_start(n)
    if dll is None or st is None:
        raise ForgeError('没有校验值搜索模块（xxclaw.dll）')
    if st < free_from:
        raise ForgeError(f'补零区不够：内容到 {free_from}，要改的整块从 {st} 开始')
    data = bytearray(data)
    target &= M
    prev = _accs(data, st)
    # 目标值倒推掉尾部（整块之后不满 32 字节的部分，内容不动）和长度，得到 4 次合并之后应有的 h
    want = _unavalanche(target)
    for kind, _p, v in reversed(_steps(bytes(data), st + 32)):
        want = _back(want, kind, v)
    T = (want - n) & M
    seed = int.from_bytes(os.urandom(8), 'little')
    cA = int.from_bytes(os.urandom(8), 'little')
    cB = int.from_bytes(os.urandom(8), 'little')
    x, y = ctypes.c_uint64(), ctypes.c_uint64()
    ok = dll.xxclaw(T, cA, cB, seed, limit, threads or max(1, (os.cpu_count() or 2) - 1), ctypes.byref(x), ctypes.byref(y))
    if not ok:
        raise ForgeError('校验值搜索没有找到解')
    v1, v3 = x.value, y.value
    v2 = _rotr((cA - _rotl(v1, 1)) & M, 7)
    v4 = _rotr((cB - _rotl(v3, 12)) & M, 18)
    lanes4 = []
    for v, pv in zip((v1, v2, v3, v4), prev):
        lanes4.append((((_rotr((v * INV_P1) & M, 31) - pv) & M) * INV_P2) & M)
    struct.pack_into('<4Q', data, st, *lanes4)
    return bytes(data)


def forge(data, target, free_from):
    """改 data 里 free_from 之后（补零区）的数据，使 xxh64(data) == target。返回新的 bytes。
    尾部有落在补零区里的完整 8 字节段时直接解（瞬间）；没有（文件长度除以 32 余数不到 8）时改最后一个整块，
    用爪碰撞搜索（forge_claw）。都做不到抛 ForgeError。"""
    data = bytearray(data)
    target &= M
    cands = [p for p in lanes(len(data)) if p >= free_from]
    if not cands:
        if claw_start(len(data)) is not None:
            return forge_claw(bytes(data), target, free_from)
        raise ForgeError(f'文件长度 {len(data)}（除以 32 余 {len(data) % 32}），补零区从 {free_from} 开始：尾部没有可改的 8 字节段')
    pos = cands[-1]
    h, tail = _head(data)
    steps = _steps(data, tail)
    i = next(k for k, s in enumerate(steps) if s[0] == 8 and s[1] == pos)
    for kind, _p, v in steps[:i]:
        h = _fwd(h, kind, v)
    want = _unavalanche(target)
    for kind, _p, v in reversed(steps[i + 1:]):
        want = _back(want, kind, v)
    r = _rotr(((want - P4) * INV_P1) & M, 27) ^ h            # = round(0, k)
    k = (_rotr((r * INV_P1) & M, 31) * INV_P2) & M
    struct.pack_into('<Q', data, pos, k)
    return bytes(data)


def tail_end(n):
    return n - n % 32 if n >= 32 else 0
