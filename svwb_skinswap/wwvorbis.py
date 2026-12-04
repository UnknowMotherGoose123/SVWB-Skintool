"""Wwise Vorbis（wem，格式码 0xFFFF）解码成 PCM。
做法照 ww2ogg（hcs64，BSD 许可）：按 aoTuV 6.03 的打包码本（data/packed_codebooks_aoTuV_603.bin）把精简过的 setup 头重建成
标准 Vorbis 头，音频包补回包类型/窗口标志位，再交给 PyAV（FFmpeg）自带的 Vorbis 解码器。
用途：普通换皮时来源语音包比目标大、放不进原文件，解码后降采样率重编成 ADPCM 放进去（core._fit_item）。
"""
import os
import struct
import sys

_CB = None


def _codebooks():
    global _CB
    if _CB is None:
        cands = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'packed_codebooks_aoTuV_603.bin')]
        if getattr(sys, '_MEIPASS', None):
            cands.append(os.path.join(sys._MEIPASS, 'svwb_skinswap', 'data', 'packed_codebooks_aoTuV_603.bin'))
        p = next((c for c in cands if os.path.isfile(c)), None)
        if p is None:
            raise RuntimeError('缺少 Vorbis 码本文件 packed_codebooks_aoTuV_603.bin')
        b = open(p, 'rb').read()
        off = struct.unpack_from('<I', b, len(b) - 4)[0]
        n = (len(b) - off) // 4
        offs = struct.unpack_from(f'<{n}I', b, off)
        _CB = [b[offs[i]:offs[i + 1]] for i in range(n - 1)]
    return _CB


def available():
    try:
        _codebooks()
        import av  # noqa: F401
        return True
    except Exception:
        return False


def ilog(v):
    r = 0
    while v:
        r += 1
        v >>= 1
    return r


class BitReader:
    """LSB 先的位读取（Vorbis 位流的顺序）。"""

    def __init__(self, data, pos=0):
        self.d = data
        self.bit = pos * 8

    def read(self, n):
        v = 0
        for i in range(n):
            byte = self.d[self.bit >> 3]
            v |= ((byte >> (self.bit & 7)) & 1) << i
            self.bit += 1
        return v


class BitWriter:
    def __init__(self):
        self.v = 0
        self.n = 0

    def write(self, v, n):
        self.v |= (v & ((1 << n) - 1)) << self.n
        self.n += n

    def bytes(self):
        return self.v.to_bytes((self.n + 7) // 8, 'little')


def _quantvals(entries, dims):
    bits = ilog(entries)
    vals = entries >> ((bits - 1) * (dims - 1) // dims)
    while True:
        acc = acc1 = 1
        for _ in range(dims):
            acc *= vals
            acc1 *= vals + 1
        if acc <= entries < acc1:
            return vals
        vals = vals - 1 if acc > entries else vals + 1


def _rebuild_codebook(cid, w):
    cb = _codebooks()[cid]
    r = BitReader(cb)
    dims, entries = r.read(4), r.read(14)
    w.write(0x564342, 24)
    w.write(dims, 16)
    w.write(entries, 24)
    ordered = r.read(1)
    w.write(ordered, 1)
    if ordered:
        w.write(r.read(5), 5)
        cur = 0
        while cur < entries:
            nb = ilog(entries - cur)
            num = r.read(nb)
            w.write(num, nb)
            cur += num
    else:
        cll, sparse = r.read(3), r.read(1)
        if cll == 0 or cll > 5:
            raise ValueError('码本数据不对（codeword length length）')
        w.write(sparse, 1)
        for _ in range(entries):
            present = 1
            if sparse:
                present = r.read(1)
                w.write(present, 1)
            if present:
                w.write(r.read(cll), 5)
    lookup = r.read(1)
    w.write(lookup, 4)
    if lookup == 1:
        mn, mx, vl, seq = r.read(32), r.read(32), r.read(4), r.read(1)
        w.write(mn, 32)
        w.write(mx, 32)
        w.write(vl, 4)
        w.write(seq, 1)
        for _ in range(_quantvals(entries, dims)):
            w.write(r.read(vl + 1), vl + 1)
    elif lookup != 0:
        raise ValueError('码本数据不对（lookup type）')


def _parse_wem(wem):
    if wem[:4] != b'RIFF' or wem[8:12] != b'WAVE':
        raise ValueError('不是 RIFF/WAVE')
    p, ch = 12, {}
    while p + 8 <= len(wem):
        tag, sz = wem[p:p + 4], struct.unpack_from('<I', wem, p + 4)[0]
        ch[tag] = (p + 8, sz)
        p += 8 + sz + (sz & 1)
    fo, fs = ch[b'fmt ']
    codec, chans, rate, avg = struct.unpack_from('<HHII', wem, fo)
    if codec != 0xFFFF:
        raise ValueError(f'不是 Wwise Vorbis（格式码 {codec:#x}）')
    if b'vorb' in ch:
        vo, vs = ch[b'vorb']
    elif fs == 0x42:
        vo, vs = fo + 0x18, -1
    else:
        raise ValueError(f'不认识的 fmt 大小 {fs:#x}')
    if vs not in (-1, 0x2A):
        raise ValueError(f'不支持的 vorb 大小 {vs:#x}')
    samples = struct.unpack_from('<I', wem, vo)[0]
    mod_signal = struct.unpack_from('<I', wem, vo + 4)[0]
    mod_packets = mod_signal not in (0x4A, 0x4B, 0x69, 0x70)
    setup_off, audio_off = struct.unpack_from('<II', wem, vo + 0x10)
    bs0, bs1 = wem[vo + 0x28], wem[vo + 0x29]
    do, ds = ch[b'data']
    return dict(chans=chans, rate=rate, avg=avg, samples=samples, mod=mod_packets, setup=do + setup_off,
                audio=do + audio_off, end=do + ds, bs0=bs0, bs1=bs1)


def _headers(wem, info):
    """→ (识别头, 注释头, setup 头, 各模式是否长窗, 模式位数)。"""
    w = BitWriter()
    w.write(1, 8)
    for c in b'vorbis':
        w.write(c, 8)
    w.write(0, 32)
    w.write(info['chans'], 8)
    w.write(info['rate'], 32)
    w.write(0, 32)
    w.write(info['avg'] * 8, 32)
    w.write(0, 32)
    w.write(info['bs0'], 4)
    w.write(info['bs1'], 4)
    w.write(1, 1)
    ident = w.bytes()
    vendor = b'svwb wwvorbis'
    comment = b'\x03vorbis' + struct.pack('<I', len(vendor)) + vendor + struct.pack('<I', 0) + b'\x01'
    # setup：包头 2 字节长度（新格式没有 granule）
    size = struct.unpack_from('<H', wem, info['setup'])[0]
    r = BitReader(wem, info['setup'] + 2)
    w = BitWriter()
    w.write(5, 8)
    for c in b'vorbis':
        w.write(c, 8)
    n = r.read(8)
    w.write(n, 8)
    ncb = n + 1
    for _ in range(ncb):
        _rebuild_codebook(r.read(10), w)
    w.write(0, 6)
    w.write(0, 16)
    # floor
    n = r.read(6)
    w.write(n, 6)
    for _ in range(n + 1):
        w.write(1, 16)
        parts = r.read(5)
        w.write(parts, 5)
        cls, mx = [], -1
        for _ in range(parts):
            c = r.read(4)
            w.write(c, 4)
            cls.append(c)
            mx = max(mx, c)
        dims = []
        for _ in range(mx + 1):
            d = r.read(3)
            w.write(d, 3)
            dims.append(d + 1)
            sub = r.read(2)
            w.write(sub, 2)
            if sub:
                w.write(r.read(8), 8)
            for _ in range(1 << sub):
                w.write(r.read(8), 8)
        w.write(r.read(2), 2)
        rb = r.read(4)
        w.write(rb, 4)
        for c in cls:
            for _ in range(dims[c]):
                w.write(r.read(rb), rb)
    # residue
    n = r.read(6)
    w.write(n, 6)
    for _ in range(n + 1):
        t = r.read(2)
        w.write(t, 16)
        for bits in (24, 24, 24):
            w.write(r.read(bits), bits)
        ncls = r.read(6)
        w.write(ncls, 6)
        w.write(r.read(8), 8)
        cascade = []
        for _ in range(ncls + 1):
            low = r.read(3)
            w.write(low, 3)
            flag = r.read(1)
            w.write(flag, 1)
            high = 0
            if flag:
                high = r.read(5)
                w.write(high, 5)
            cascade.append(high * 8 + low)
        for c in cascade:
            for k in range(8):
                if c & (1 << k):
                    w.write(r.read(8), 8)
    # mapping
    n = r.read(6)
    w.write(n, 6)
    cb = ilog(info['chans'] - 1)
    for _ in range(n + 1):
        w.write(0, 16)
        submaps = 1
        f = r.read(1)
        w.write(f, 1)
        if f:
            s = r.read(4)
            w.write(s, 4)
            submaps = s + 1
        f = r.read(1)
        w.write(f, 1)
        if f:
            steps = r.read(8)
            w.write(steps, 8)
            for _ in range(steps + 1):
                w.write(r.read(cb), cb)
                w.write(r.read(cb), cb)
        w.write(r.read(2), 2)
        if submaps > 1:
            for _ in range(info['chans']):
                w.write(r.read(4), 4)
        for _ in range(submaps):
            for bits in (8, 8, 8):
                w.write(r.read(bits), bits)
    # mode
    n = r.read(6)
    w.write(n, 6)
    flags = []
    for _ in range(n + 1):
        bf = r.read(1)
        w.write(bf, 1)
        flags.append(bf)
        w.write(0, 16)
        w.write(0, 16)
        w.write(r.read(8), 8)
    w.write(1, 1)
    if (r.bit + 7) // 8 - (info['setup'] + 2) != size:
        raise ValueError('setup 头长度对不上（码本或格式不对）')
    return ident, comment, w.bytes(), flags, ilog(n)


def _packets(wem, info, flags, mode_bits):
    """音频包：补回 Vorbis 标准的包类型位、长窗口的前后窗口标志。"""
    out = []
    p, end = info['audio'], info['end']
    prev_long = 0
    while p + 2 <= end:
        size = struct.unpack_from('<H', wem, p)[0]
        body = p + 2
        nxt = body + size
        if size == 0 or nxt > end:
            break
        pkt = wem[body:nxt]
        if not info['mod']:
            out.append(bytes(pkt))
        else:
            first = pkt[0]
            mode = first & ((1 << mode_bits) - 1)
            rem = first >> mode_bits
            val, nb = 0, 1                                   # 包类型 0（音频）
            val |= mode << nb
            nb += mode_bits
            if flags[mode]:
                nflag = 0
                if nxt + 2 <= end:
                    ns = struct.unpack_from('<H', wem, nxt)[0]
                    if ns > 0 and nxt + 2 < end:
                        nflag = flags[wem[nxt + 2] & ((1 << mode_bits) - 1)]
                val |= prev_long << nb
                val |= nflag << (nb + 1)
                nb += 2
            prev_long = flags[mode]
            val |= rem << nb
            nb += 8 - mode_bits
            rest = int.from_bytes(pkt[1:], 'little')
            total = nb + 8 * (len(pkt) - 1)
            out.append((val | (rest << nb)).to_bytes((total + 7) // 8, 'little'))
        p = nxt
    return out


def _xiph(headers):
    def lace(n):
        return b'\xff' * (n // 255) + bytes([n % 255])
    return b'\x02' + lace(len(headers[0])) + lace(len(headers[1])) + b''.join(headers)


def decode(wem):
    """wem → (采样率, float32 数组 (采样数, 声道数))。"""
    import av
    import numpy as np
    info = _parse_wem(wem)
    ident, comment, setup, flags, mode_bits = _headers(wem, info)
    ctx = av.CodecContext.create('vorbis', 'r')
    ctx.extradata = _xiph([ident, comment, setup])
    chunks = []

    def take(frames):
        for f in frames:
            a = f.to_ndarray()
            if a.ndim == 2 and f.format.is_planar:
                a = a.T
            elif a.ndim == 2:
                a = a.reshape(-1, info['chans'])
            chunks.append(a.astype(np.float32))
    for pk in _packets(wem, info, flags, mode_bits):
        take(ctx.decode(av.Packet(pk)))
    take(ctx.decode(None))
    pcm = np.concatenate(chunks) if chunks else np.zeros((0, info['chans']), np.float32)
    if info['samples'] and len(pcm) > info['samples']:
        pcm = pcm[:info['samples']]
    return info['rate'], pcm
