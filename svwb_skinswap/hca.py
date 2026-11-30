"""CRI HCA 音频解码（纯 Python + numpy），移植自 vgmstream 的 clHCA（ISC 许可，Copyright (c) vgmstream contributors）。

只用于把初代影之诗的语音（acb 里内嵌的 HCA，cipher 56）解成 PCM。
"""
import re
import struct

import numpy as np

from .hca_tables import (HCACOMMON_CRC_MASK_TABLE as CRC_T, ATH_BASE_CURVE, HCADECODER_INVERT_TABLE as INVERT_T,
                        HCADEQUANTIZER_SCALING_TABLE_FLOAT as SCALING_T, HCADEQUANTIZER_RANGE_TABLE_FLOAT as RANGE_T,
                        HCATBDECODER_MAX_BIT_TABLE as MAXBIT_T, HCATBDECODER_READ_BIT_TABLE as READBIT_T,
                        HCATBDECODER_READ_VAL_TABLE as READVAL_T, HCADECODER_SCALE_CONVERSION_TABLE as SCALECONV_T,
                        HCADECODER_INTENSITY_RATIO_TABLE as INTENSITY_T, SIN_TABLES, COS_TABLES,
                        HCAIMDCT_WINDOW_FLOAT as WINDOW)

SUB = 8          # 每帧子帧数
N = 128          # 每子帧采样数
DISCRETE, PRIMARY, SECONDARY = 0, 1, 2
MASK = 0x7F7F7F7F


class HCAError(Exception):
    pass


def crc16(data):
    s = 0
    for b in data:
        s = ((s << 8) & 0xFFFF) ^ CRC_T[(s >> 8) ^ b]
    return s


def cipher_table(ctype, key):
    t = list(range(256))
    if ctype == 56 and key == 0:
        ctype = 0
    if ctype == 1:
        v = 0
        for i in range(1, 255):
            v = (v * 13 + 11) & 0xFF
            if v in (0, 0xFF):
                v = (v * 13 + 11) & 0xFF
            t[i] = v
    elif ctype == 56:
        if key:
            key -= 1
        kc = [(key >> (8 * i)) & 0xFF for i in range(7)]
        seed = [kc[1], kc[1] ^ kc[6], kc[2] ^ kc[3], kc[2], kc[2] ^ kc[1], kc[3] ^ kc[4], kc[3], kc[3] ^ kc[2],
                kc[4] ^ kc[5], kc[4], kc[4] ^ kc[3], kc[5] ^ kc[6], kc[5], kc[5] ^ kc[4], kc[6] ^ kc[1], kc[6]]

        def mk(k):
            mul = ((k & 1) << 3) | 5
            add = (k & 0xE) | 1
            k >>= 4
            r = []
            for _ in range(16):
                k = (k * mul + add) & 0xF
                r.append(k)
            return r
        base_r = mk(kc[0])
        base = []
        for r in range(16):
            base_c = mk(seed[r])
            base += [(base_r[r] << 4) | c for c in base_c]
        pos, x = 1, 0
        for _ in range(256):
            x = (x + 17) & 0xFF
            if base[x] not in (0, 0xFF):
                t[pos] = base[x]
                pos += 1
        t[0], t[255] = 0, 255
    elif ctype != 0:
        raise HCAError(f'不支持的加密方式 {ctype}')
    return bytes(t)


class Bits:
    __slots__ = ('v', 'n', 'pos')

    def __init__(self, data):
        self.v = int.from_bytes(data, 'big')
        self.n = len(data) * 8
        self.pos = 0

    def peek(self, k):
        if k == 0 or self.pos + k > self.n:
            return 0
        return (self.v >> (self.n - self.pos - k)) & ((1 << k) - 1)

    def read(self, k):
        r = self.peek(k)
        self.pos += k
        return r


def _imdct_matrix():
    """HCA 的 DCT-IV（预旋转蝶形 + 旋转因子）是线性变换，先算出 128×128 矩阵。"""
    half = N // 2
    M = np.zeros((N, N))
    for col in range(N):
        spec = [0.0] * N
        spec[col] = 1.0
        temp = [0.0] * N
        # 预旋转蝶形
        t1, t2 = spec, temp
        c1, c2 = 1, half
        for _ in range(7):
            src = 0
            d1 = 0
            d2 = c2
            for _j in range(c1):
                for _k in range(c2):
                    a, b = t1[src], t1[src + 1]
                    src += 2
                    t2[d1] = a + b
                    t2[d2] = a - b
                    d1 += 1
                    d2 += 1
                d1 += c2
                d2 += c2
            t1, t2 = t2, t1
            c1 <<= 1
            c2 >>= 1
        # 此时 t1 是 temp（7 次交换后结果在 temp）
        res_in, res_out = (temp, spec) if t1 is temp else (spec, temp)
        c1, c2 = half, 1
        s_in, s_out = res_in, res_out
        for i in range(7):
            st, ct = SIN_TABLES[i], COS_TABLES[i]
            ti = 0
            d1 = 0
            d2 = c2 * 2 - 1
            s1 = 0
            s2 = c2
            for _j in range(c1):
                for _k in range(c2):
                    a, b = s_in[s1], s_in[s2]
                    s1 += 1
                    s2 += 1
                    sn, cs = st[ti], ct[ti]
                    ti += 1
                    s_out[d1] = a * sn - b * cs
                    s_out[d2] = a * cs + b * sn
                    d1 += 1
                    d2 -= 1
                s1 += c2
                s2 += c2
                d1 += c2
                d2 += c2 * 3
            s_in, s_out = s_out, s_in
            c1 >>= 1
            c2 <<= 1
        M[:, col] = s_in
    return M


_M = None


def find_hca(blob):
    """在 acb/awb 里找内嵌的 HCA：返回 [(偏移, 长度)]。"""
    out = []
    for m in re.finditer(rb'[\x48\xC8][\x43\xC3][\x41\xC1]\x00', blob):
        off = m.start()
        if off + 8 > len(blob):
            continue
        ver, hsize = struct.unpack('>HH', blob[off + 4:off + 8])
        if ver not in (0x0101, 0x0102, 0x0103, 0x0200, 0x0300) or hsize < 0x20 or off + hsize > len(blob):
            continue
        if crc16(blob[off:off + hsize]):
            continue
        try:
            h = HCA(blob[off:off + hsize], 0, header_only=True)
        except HCAError:
            continue
        out.append((off, hsize + h.frame_count * h.frame_size))
    return out


class HCA:
    def __init__(self, data, key, header_only=False):
        self.data = data
        b = Bits(data[:0x400] if len(data) > 0x400 else data)
        if (b.peek(32) & MASK) != 0x48434100:
            raise HCAError('不是 HCA')
        b.read(32)
        self.version = b.read(16)
        self.header_size = b.read(16)
        if crc16(data[:self.header_size]):
            raise HCAError('HCA 头部校验失败')
        b = Bits(data[:self.header_size])
        b.pos = 64

        def tag():
            return b.peek(32) & MASK
        if tag() != 0x666D7400:
            raise HCAError('缺 fmt')
        b.read(32)
        self.channels = b.read(8)
        self.sample_rate = b.read(24)
        self.frame_count = b.read(32)
        self.encoder_delay = b.read(16)
        self.encoder_padding = b.read(16)
        if tag() == 0x636F6D70:
            b.read(32)
            self.frame_size = b.read(16)
            self.min_res = b.read(8)
            self.max_res = b.read(8)
            self.track_count = b.read(8)
            self.channel_config = b.read(8)
            self.total_bands = b.read(8)
            self.base_bands = b.read(8)
            self.stereo_bands = b.read(8)
            self.bands_per_hfr = b.read(8)
            self.ms_stereo = b.read(8)
            b.read(8)
        elif tag() == 0x64656300:
            b.read(32)
            self.frame_size = b.read(16)
            self.min_res = b.read(8)
            self.max_res = b.read(8)
            self.total_bands = b.read(8) + 1
            self.base_bands = b.read(8) + 1
            self.track_count = b.read(4)
            self.channel_config = b.read(4)
            stereo_type = b.read(8)
            if stereo_type == 0:
                self.base_bands = self.total_bands
            self.stereo_bands = self.total_bands - self.base_bands
            self.bands_per_hfr = 0
            self.ms_stereo = 0
        else:
            raise HCAError('缺 comp/dec')
        if tag() == 0x76627200:
            b.read(32 + 32)
        if tag() == 0x61746800:
            b.read(32)
            self.ath_type = b.read(16)
        else:
            self.ath_type = 1 if self.version < 0x0200 else 0
        if tag() == 0x6C6F6F70:
            b.read(32 + 96)
        self.ciph_type = 0
        if tag() == 0x63697068:
            b.read(32)
            self.ciph_type = b.read(16)
        if self.ms_stereo:
            raise HCAError('不支持 M/S 立体声')
        if self.track_count == 0:
            self.track_count = 1
        self.hfr_groups = 0
        if self.bands_per_hfr:
            r = self.total_bands - self.base_bands - self.stereo_bands
            self.hfr_groups = -(-r // self.bands_per_hfr)
        # 声道类型
        types = [DISCRETE] * self.channels
        cpt = self.channels // self.track_count
        if self.stereo_bands > 0 and cpt > 1:
            pat = {2: [1, 2], 3: [1, 2, 0], 4: [1, 2, 1, 2] if self.channel_config == 0 else [1, 2, 0, 0],
                   5: [1, 2, 0, 1, 2] if self.channel_config <= 2 else [1, 2, 0, 0, 0],
                   6: [1, 2, 0, 0, 1, 2], 7: [1, 2, 0, 0, 1, 2, 0], 8: [1, 2, 0, 0, 1, 2, 1, 2]}.get(cpt)
            if pat:
                for t in range(self.track_count):
                    types[t * cpt:(t + 1) * cpt] = pat
        self.types = types
        self.coded = [self.base_bands + (0 if t == SECONDARY else self.stereo_bands) for t in types]
        if self.ath_type == 1:
            ath, acc = [], 0
            for i in range(N):
                acc += self.sample_rate
                idx = acc >> 13
                if idx >= 654:
                    ath += [0xFF] * (N - i)
                    break
                ath.append(ATH_BASE_CURVE[idx])
            self.ath = ath
        else:
            self.ath = [0] * N
        if header_only:
            return
        self.table = cipher_table(self.ciph_type, key)

    # ---- 单帧解包：返回每个声道 8×128 的频谱（已做噪声/高频/强度立体声重建） ----
    def _frame(self, raw, rnd):
        if raw[0] != 0xFF or raw[1] != 0xFF:
            raise HCAError('帧同步字错')
        if crc16(raw):
            raise HCAError('帧校验失败')
        data = raw.translate(self.table)
        br = Bits(data)
        br.read(16)
        noise_level = br.read(9)
        boundary = br.read(7)
        packed = (noise_level << 8) - boundary
        chs = []
        ver = self.version
        for c in range(self.channels):
            typ, cc = self.types[c], self.coded[c]
            sf = [0] * N
            delta_bits = br.read(3)
            hs = 0 if (typ == SECONDARY or self.hfr_groups == 0 or ver <= 0x0200) else self.hfr_groups
            cnt = cc + hs
            if delta_bits >= 6:
                for i in range(cnt):
                    sf[i] = br.read(6)
            elif delta_bits > 0:
                exp = (1 << delta_bits) - 1
                v = br.read(6)
                sf[0] = v
                for i in range(1, cnt):
                    d = br.read(delta_bits)
                    if d == exp:
                        v = br.read(6)
                    else:
                        t = v + d - (exp >> 1)
                        if t < 0 or t >= 64:
                            raise HCAError('比例因子越界（密钥不对？）')
                        v = t & 0x3F
                    sf[i] = v
            for i in range(hs, 0, -1):
                sf[N - 1 - hs + i] = sf[cc - 1 + i]
            inten = [0] * SUB
            if typ == SECONDARY:
                if ver <= 0x0200:
                    v = br.peek(4)
                    inten[0] = v
                    if v < 15:
                        br.pos += 4
                        for i in range(1, SUB):
                            inten[i] = br.read(4)
                else:
                    v = br.peek(4)
                    br.pos += 4
                    if v < 15:
                        db = br.read(2)
                        inten[0] = v
                        if db == 3:
                            for i in range(1, SUB):
                                inten[i] = br.read(4)
                        else:
                            bmax = (2 << db) - 1
                            bits = db + 1
                            for i in range(1, SUB):
                                d = br.read(bits)
                                if d == bmax:
                                    v = br.read(4)
                                else:
                                    v = v - (bmax >> 1) + d
                                    if v > 15 or v < 0:
                                        raise HCAError('强度越界（密钥不对？）')
                                inten[i] = v
                    else:
                        inten = [7] * SUB
            elif ver <= 0x0200:
                for i in range(self.hfr_groups):
                    sf[N - self.hfr_groups + i] = br.read(6)
            # 分辨率
            res = [0] * N
            noises, valids = [], []
            for i in range(cc):
                r = 0
                s = sf[i]
                if s > 0:
                    nl = self.ath[i] + ((packed + i) >> 8)
                    cp = nl + 1 - ((5 * s) >> 1)
                    r = 15 if cp < 0 else (INVERT_T[cp] if cp <= 65 else 0)
                    r = min(max(r, self.min_res), self.max_res)
                    (noises if r < 1 else valids).append(i)
                res[i] = r
            # noises 数组：前面放噪声下标，从末尾倒着放有效下标
            narr = [0] * N
            for k, i in enumerate(noises):
                narr[k] = i
            for k, i in enumerate(valids):
                narr[N - 1 - k] = i
            gain = [SCALING_T[sf[i]] * RANGE_T[res[i]] for i in range(cc)]
            chs.append({'sf': sf, 'res': res, 'gain': gain, 'inten': inten, 'narr': narr,
                        'nc': len(noises), 'vc': len(valids), 'spec': np.zeros((SUB, N))})
        for s in range(SUB):
            for c in range(self.channels):
                ch = chs[c]
                res, gain, row = ch['res'], ch['gain'], ch['spec'][s]
                for i in range(self.coded[c]):
                    r = res[i]
                    bits = MAXBIT_T[r]
                    code = br.read(bits)
                    if r > 7:
                        sc = (1 - ((code & 1) << 1)) * (code >> 1)
                        if sc == 0:
                            br.pos -= 1
                        q = float(sc)
                    else:
                        idx = (r << 4) + code
                        br.pos += READBIT_T[idx] - bits
                        q = READVAL_T[idx]
                    row[i] = gain[i] * q
        if br.pos + 14 > br.n:
            raise HCAError('帧读越界（密钥不对？）')
        # 变换前的重建
        for s in range(SUB):
            for c in range(self.channels):
                ch = chs[c]
                row, sf = ch['spec'][s], ch['sf']
                if self.min_res == 0 and ch['vc'] and ch['nc'] and (not self.ms_stereo or self.types[c] == PRIMARY):
                    narr, vc = ch['narr'], ch['vc']
                    for i in range(ch['nc']):
                        rnd = (0x343FD * rnd + 0x269EC3) & 0xFFFFFFFF
                        ro = (rnd >> 16) & 0x7FFF
                        ri = N - vc + ((ro * vc) >> 15)
                        ti, si = narr[i], narr[ri]
                        d = sf[ti] - sf[si] + 62
                        d = 0 if d < 0 else d
                        row[ti] = SCALECONV_T[d] * row[si]
                if self.bands_per_hfr and self.types[c] != SECONDARY:
                    start = self.stereo_bands + self.base_bands
                    hi, lo = start, start - 1
                    hfr_sf = N - self.hfr_groups
                    limit = self.hfr_groups if self.version <= 0x0200 else (self.hfr_groups >> 1)
                    for g in range(self.hfr_groups):
                        adj = -1 if g < limit else 1
                        if hi >= self.total_bands or lo < 0:
                            break
                        for _ in range(self.bands_per_hfr):
                            if hi >= self.total_bands or lo < 0:
                                break
                            d = sf[hfr_sf + g] - sf[lo] + 63
                            d = 0 if d < 0 else d
                            row[hi] = SCALECONV_T[d] * row[lo]
                            hi += 1
                            lo += adj
                    row[hi - 1] = 0.0
            if self.stereo_bands > 0:
                for c in range(self.channels - 1):
                    if self.types[c] != PRIMARY:
                        continue
                    rl = INTENSITY_T[chs[c + 1]['inten'][s]]
                    rr = 2.0 - rl
                    L, R = chs[c]['spec'][s], chs[c + 1]['spec'][s]
                    band = slice(self.base_bands, self.total_bands)
                    R[band] = L[band] * rr
                    L[band] = L[band] * rl
        return [ch['spec'] for ch in chs], rnd

    def decode(self, max_frames=None):
        """返回 float32 数组 (采样数, 声道数)，已去掉编码器延迟和尾部填充。"""
        global _M
        if _M is None:
            _M = _imdct_matrix()
        fs, hs = self.frame_size, self.header_size
        n = self.frame_count if max_frames is None else min(max_frames, self.frame_count)
        specs = [[] for _ in range(self.channels)]
        rnd = 1
        for f in range(n):
            raw = self.data[hs + f * fs: hs + (f + 1) * fs]
            if len(raw) < fs:
                break
            sp, rnd = self._frame(bytes(raw), rnd)
            for c in range(self.channels):
                specs[c].append(sp[c])
        w = np.asarray(WINDOW)
        h = N // 2
        out = []
        for c in range(self.channels):
            S = np.concatenate(specs[c]) if specs[c] else np.zeros((0, N))
            D = S @ _M.T                               # 每子帧的 DCT 结果
            prev = np.zeros((len(D), N))
            prev[:, :h] = w[::-1][:h] * D[:, h - 1::-1]          # win[127-i]*dct[63-i]
            prev[:, h:] = w[h - 1::-1] * D[:, :h]                 # win[63-i]*dct[i]
            p0 = np.vstack([np.zeros((1, N)), prev[:-1]])
            wave = np.empty_like(D)
            wave[:, :h] = w[:h] * D[:, h:] + p0[:, :h]
            wave[:, h:] = w[h:] * D[:, N - 1:h - 1:-1] - p0[:, h:]
            out.append(wave.reshape(-1))
        pcm = np.stack(out, axis=1).astype(np.float32)
        start = self.encoder_delay
        end = len(pcm) - (self.encoder_padding if max_frames is None else 0)
        return pcm[start:max(start, end)]


def awb_subkey(blob):
    """AFS2（awb，可内嵌在 acb 里）头部偏移 0x0E 的 16 位子密钥；没有返回 0。"""
    i = blob.find(b'AFS2')
    return struct.unpack('<H', blob[i + 14:i + 16])[0] if i >= 0 and i + 16 <= len(blob) else 0


def derive_key(key, subkey):
    """CRI 的子密钥合成（同 vgmstream）：key * ((subkey << 16) | (~subkey + 2))，按 64 位取模。"""
    if not subkey:
        return key
    return (key * ((subkey << 16) | ((~subkey + 2) & 0xFFFF))) & 0xFFFFFFFFFFFFFFFF


def decode_acb(blob, key):
    """acb（或 awb）里的第一条 HCA → (采样率, float32 数组)。"""
    found = find_hca(blob)
    if not found:
        raise HCAError('文件里没找到 HCA 音频')
    off, ln = found[0]
    h = HCA(blob[off:off + ln], derive_key(key, awb_subkey(blob)))
    return h.sample_rate, h.decode()


# 初代影之诗（Shadowverse）的公开 HCA 密钥，见 vgmstream 的 hca_keys.h
SHADOWVERSE_KEY = 59751358413602
