"""卡面异画用的游戏代码补丁（HybridCLR 热更新程序集 View.bytes）。

游戏显示高级异画的人物动画时，按卡牌 ID 拼动画路径 Prefabs/Foil/{卡ID}{0|1}。卡 ID 先经过
CardUtils.ConvertStarterFullArtToNormalFullArt：原逻辑只有初始卡组的卡（卡包 81001/81002）才查 StarterCardIdMapper
换成异画卡 ID（手牌走的 ConvertStarterToCardIdInt 则不看卡包）。补丁把前者改成直接调用后者：查得到映射就换。
原版映射表里全是初始卡组的卡，所以主数据不加映射行时，行为和原版完全一样（补丁留着也无害）；
主数据给普通卡加一行“普通卡 → 异画卡”后，手牌、场上、收藏、卡牌详情都会加载异画的人物动画。

主页插画的语音包按“装备的插画 ID”加载（HomeView.SwitchSpine：LoadSoundBank("dx_home_" + ID)）。另一处补丁让这个 ID
也先经过 ConvertStarterToCardIdInt：主数据给原本没有语音的插画加一行“原插画 → 来源插画”，就会加载来源插画的语音包。
两组补丁分开判断、分开打（只用到其中一种时另一种不改）。

热更新有多份副本（安装包自带 / 游戏下载后拷出的补丁目录），游戏按版本号选一份加载，所以每份都改。
文件前 10 字节异或 0x5A，没有校验。帧率工具的补丁会把整块元数据搬到文件末尾，所以改元数据（方法入口）的那一处
每次都按文件当前生效的元数据定位、还原（_premium_fix_edits），不能只信记录里的偏移。
"""
import os
import struct

from . import gamefs      # 游戏目录的读写（手机版走 Shizuku）

KEY = 0x5A
NKEY = 10
TYPE_NS, TYPE_NAME = 'Wizard2.View', 'CardUtils'
TARGET = 'ConvertStarterFullArtToNormalFullArt'
CALLEE = 'ConvertStarterToCardIdInt'
ORIG_FIRST_CALL = 'IsStarterCard'


class HotfixError(Exception):
    pass


def _plain(raw):
    b = bytearray(raw)
    if b[:2] != b'MZ':
        for i in range(min(NKEY, len(b))):
            b[i] ^= KEY
    return b


def _encode_like(orig_raw, plain_bytes):
    """原文件若带 0x5A 头加密（非 'MZ'），写回时把前 NKEY 字节重新异或回去。"""
    b = bytearray(plain_bytes)
    if orig_raw[:2] != b'MZ' and b[:2] == b'MZ':
        for i in range(min(NKEY, len(b))):
            b[i] ^= KEY
    return bytes(b)


class _Asm:
    """只读出补丁要用的部分：节表、元数据流、TypeDef/MethodDef 表。"""

    def __init__(self, plain):
        r = self.raw = plain
        if r[:2] != b'MZ':
            raise HotfixError('文件头不对（不是程序集）')
        pe = struct.unpack_from('<I', r, 0x3C)[0]
        if r[pe:pe + 4] != b'PE\0\0':
            raise HotfixError('PE 头不对')
        nsec = struct.unpack_from('<H', r, pe + 6)[0]
        opt_size = struct.unpack_from('<H', r, pe + 20)[0]
        opt = pe + 24
        self.pe = pe
        self.opt = opt
        self.sect_align = struct.unpack_from('<I', r, opt + 32)[0]
        self.file_align = struct.unpack_from('<I', r, opt + 36)[0]
        dd = opt + (96 if struct.unpack_from('<H', r, opt)[0] == 0x10B else 112)
        self.sections = []
        self.sec_hdrs = []                     # (节名, 节头在文件里的偏移, VirtualSize, VA, SizeOfRawData, PointerToRawData)
        for i in range(nsec):
            h = opt + opt_size + 40 * i
            vsz, va, rsz, rptr = struct.unpack_from('<IIII', r, h + 8)
            self.sections.append((va, max(vsz, rsz), rptr))
            self.sec_hdrs.append((bytes(r[h:h + 8]).rstrip(b'\0').decode('latin1'), h, vsz, va, rsz, rptr))
        cli_rva = struct.unpack_from('<I', r, dd + 14 * 8)[0]
        if not cli_rva:
            raise HotfixError('不是 .NET 程序集')
        cli = self.off(cli_rva)
        self.cli = cli
        self.md_rva, self.md_size = struct.unpack_from('<II', r, cli + 8)
        self.md = self.off(self.md_rva)
        if r[self.md:self.md + 4] != b'BSJB':
            raise HotfixError('元数据签名不对')
        vlen = struct.unpack_from('<I', r, self.md + 12)[0]
        p = self.md + 16 + vlen + 2
        n = struct.unpack_from('<H', r, p)[0]
        p += 2
        self.streams = {}
        for _ in range(n):
            o, size = struct.unpack_from('<II', r, p)
            e = r.index(b'\0', p + 8)
            self.streams[r[p + 8:e].decode()] = o
            p = (e + 1 + 3) // 4 * 4
        if '#~' not in self.streams or '#Strings' not in self.streams:
            raise HotfixError('缺少元数据流')
        self._tables()

    def off(self, rva):
        for va, size, rptr in self.sections:
            if va <= rva < va + size:
                return rptr + rva - va
        raise HotfixError('RVA %x 不在任何节里' % rva)

    def user_string(self, idx):
        """#US 堆里的字符串（ldstr 的操作数 0x70xxxxxx 的低 24 位）。"""
        if '#US' not in self.streams:
            return None
        p = self.md + self.streams['#US'] + idx
        b0 = self.raw[p]
        if b0 & 0x80 == 0:
            n, p = b0, p + 1
        elif b0 & 0xC0 == 0x80:
            n, p = ((b0 & 0x3F) << 8) | self.raw[p + 1], p + 2
        else:
            n, p = struct.unpack_from('>I', self.raw, p)[0] & 0x1FFFFFFF, p + 4
        return bytes(self.raw[p:p + n - 1]).decode('utf-16le', 'replace') if n else ''

    def string(self, idx):
        base = self.md + self.streams['#Strings']
        e = self.raw.index(b'\0', base + idx)
        return self.raw[base + idx:e].decode('utf-8', 'replace')

    def _tables(self):
        r = self.raw
        t = self.md + self.streams['#~']
        heap = r[t + 6]
        valid = struct.unpack_from('<Q', r, t + 8)[0]
        rows = [0] * 64
        p = t + 24
        for i in range(64):
            if valid >> i & 1:
                rows[i] = struct.unpack_from('<I', r, p)[0]
                p += 4
        if heap & 0x40:
            p += 4
        sidx = 4 if heap & 1 else 2
        gidx = 4 if heap & 2 else 2
        bidx = 4 if heap & 4 else 2

        def simple(tb):
            return 2 if rows[tb] < 0x10000 else 4

        def coded(bits, tbs):
            return 2 if max(rows[x] for x in tbs) < (1 << (16 - bits)) else 4
        tdor = coded(2, (0x02, 0x01, 0x1B))
        sizes = {0x00: 2 + sidx + 3 * gidx, 0x01: coded(2, (0x00, 0x1A, 0x23, 0x01)) + 2 * sidx,
                 0x02: 4 + 2 * sidx + tdor + simple(0x04) + simple(0x06), 0x03: simple(0x04),
                 0x04: 2 + sidx + bidx, 0x05: simple(0x06), 0x06: 8 + sidx + bidx + simple(0x08)}
        if rows[0x03] or rows[0x05]:
            raise HotfixError('元数据是未优化格式，不支持')
        start = {}
        for tb in range(7):
            start[tb] = p
            p += rows[tb] * sizes[tb]
        rd = lambda pos, n: struct.unpack_from('<H' if n == 2 else '<I', r, pos)[0]
        self.types = []
        for i in range(rows[0x02]):
            q = start[0x02] + i * sizes[0x02] + 4
            name, ns = rd(q, sidx), rd(q + sidx, sidx)
            ml = rd(q + 2 * sidx + tdor + simple(0x04), simple(0x06))
            self.types.append((self.string(ns), self.string(name), ml))
        self.n_methods = rows[0x06]
        self.m_start, self.m_size, self.sidx = start[0x06], sizes[0x06], sidx

    def method(self, row):
        """MethodDef 第 row 行：(名字, RVA)。"""
        q = self.m_start + (row - 1) * self.m_size
        nm = struct.unpack_from('<H' if self.sidx == 2 else '<I', self.raw, q + 8)[0]
        return self.string(nm), struct.unpack_from('<I', self.raw, q)[0]

    def methods_of(self, ns, name):
        for i, (tns, tn, ml) in enumerate(self.types):
            if (tns, tn) == (ns, name):
                hi = self.types[i + 1][2] if i + 1 < len(self.types) else self.n_methods + 1
                return {row: self.method(row) for row in range(ml, hi)}
        return {}

    def code(self, rva):
        """方法体 IL 的 (文件偏移, 长度)。"""
        o = self.off(rva)
        h = self.raw[o]
        if h & 3 == 2:
            return o + 1, h >> 2
        if h & 3 != 3:
            raise HotfixError('方法头格式不认识')
        hs = (struct.unpack_from('<H', self.raw, o)[0] >> 12) * 4
        return o + hs, struct.unpack_from('<I', self.raw, o + 4)[0]


HAND_TYPE_PREFIX = '<SetSpineObjectAsync>d__'      # 手牌 HandCardView.SetSpineObjectAsync 的状态机


def _points(a):
    """所有补丁点：([(名字, 偏移, 原版字节或 None, 补丁字节, 当前字节)], cursor_va)；认不出抛 HotfixError。
    1. CardUtils.ConvertStarterFullArtToNormalFullArt（场上、收藏、卡牌详情）：整个函数体改成调用 ConvertStarterToCardIdInt；
    2. 手牌 SetSpineObjectAsync 里 `if (IsStarterCard(id)) id = ConvertStarterToCardIdInt(id)`：
       把 brfalse.s 改成 pop; nop，不管是不是初始卡组的卡都查映射表（查不到原样返回）。"""
    ms = a.methods_of(TYPE_NS, TYPE_NAME)
    tgt = [rva for row, (nm, rva) in ms.items() if nm == TARGET]
    cal = [row for row, (nm, rva) in ms.items() if nm == CALLEE]
    starter = {0x06000000 | row for row, (nm, rva) in ms.items() if nm == ORIG_FIRST_CALL}
    if len(tgt) != 1 or len(cal) != 1 or not tgt[0] or not starter:
        raise HotfixError('找不到要改的函数（游戏代码可能更新了）')
    callee = 0x06000000 | cal[0]
    out = []
    off, n = a.code(tgt[0])
    cur = bytes(a.raw[off:off + n])
    new = b'\x00' * (n - 7) + b'\x02\x28' + struct.pack('<I', callee) + b'\x2a'
    if n < 7:
        raise HotfixError('函数太短')
    tok = struct.unpack_from('<I', cur, 2)[0] if cur[:2] == b'\x02\x28' else 0
    if cur != new and tok not in starter:
        raise HotfixError('函数内容和预期不一样（游戏代码可能更新了）')
    out.append(('全画幅卡转换', off, None if cur == new else cur, new, cur))

    # 手牌：在各个 <SetSpineObjectAsync>d__N.MoveNext 里找  call IsStarterCard; brfalse.s X; ldarg.0; ldarg.0; ldfld _; call ConvertStarterToCardIdInt
    found = []
    for i, (tns, tn, ml) in enumerate(a.types):
        if not tn.startswith(HAND_TYPE_PREFIX):
            continue
        hi = a.types[i + 1][2] if i + 1 < len(a.types) else a.n_methods + 1
        for row in range(ml, hi):
            nm, rva = a.method(row)
            if nm != 'MoveNext' or not rva:
                continue
            off, n = a.code(rva)
            body = bytes(a.raw[off:off + n])
            for k in range(n - 21):
                if body[k] != 0x28 or struct.unpack_from('<I', body, k + 1)[0] not in starter:
                    continue
                if body[k + 7:k + 10] != b'\x02\x02\x7b' or body[k + 14] != 0x28 or \
                        struct.unpack_from('<I', body, k + 15)[0] != callee:
                    continue
                br = body[k + 5:k + 7]
                if br[0] == 0x2C or br == b'\x26\x00':
                    found.append((off + k + 5, None if br == b'\x26\x00' else br, br))
    if len(found) != 1:
        raise HotfixError(f'手牌那段代码找到 {len(found)} 处，和预期不一样（游戏代码可能更新了）')
    off, orig, cur = found[0]
    out.append(('手牌人物动画', off, orig, b'\x26\x00', cur))
    prem_pts, end_va = _premium_points(a, ms, callee, 0)
    out += prem_pts
    return out, end_va


FIELD_VIEW_NS, FIELD_VIEW_NAME = 'Wizard2.View', 'FieldCardViewBase'
FIELD_UPDATE_FRAME = 'UpdateCardFrame'
MASTER_BY_STYLE = 'TryFindCardStyleMasterByStyleId'
RES_BY_CARD_STYLE = 'TryFindCardStyleResourceByCardIdAndStyleId'
STYLE_GUARD = b'\x02\x16\x30\x05\x03\x14\x51\x16\x2a'   # if (styleId <= 0) { res = null; return false; }


def _gold_frame_points(a, cursor_va=0):
    """暗金卡框战场修复：
    1. FieldCardViewBase.UpdateCardFrame 原来调用 TryFindCardStyleMasterByStyleId(styleId)（只按 StyleId 查，
       开启暗金卡框往 CardStyleResource 补了 StyleId=0/-1 行之后，战场上所有未装备风格的非暗金随从/护符全部变暗金框）；
       利用函数后半段两次重复加载 this._frameId（12B）实际等价于已在 loc.2 的局部变量（ldloc.2 仅 2B）省出 10B，
       原地（0 额外代码段空间、不改 RVA）改为调用 CardUtils.TryFindCardStyleResourceByCardIdAndStyleId(cardId, styleId, out res, false)。
    2. .text 末尾有 >= 36 字节空余时，再顺手给 CardUtils.TryFindCardStyleMasterByStyleId 加上 styleId <= 0 守卫。"""
    text = _text_sec(a)
    if not text:
        raise HotfixError('找不到代码段')
    _name, hoff, vsz, va, rsz, rptr = text
    ms_cu = a.methods_of(TYPE_NS, TYPE_NAME)
    mbs_rows = [(row, rva) for row, (nm, rva) in ms_cu.items() if nm == MASTER_BY_STYLE and rva]
    rcs_rows = [(row, rva) for row, (nm, rva) in ms_cu.items() if nm == RES_BY_CARD_STYLE and rva]
    ms_fv = a.methods_of(FIELD_VIEW_NS, FIELD_VIEW_NAME)
    fuf_rows = [(row, rva) for row, (nm, rva) in ms_fv.items() if nm == FIELD_UPDATE_FRAME and rva]
    if len(mbs_rows) != 1 or len(rcs_rows) != 1 or len(fuf_rows) != 1:
        raise HotfixError('找不到战场卡框刷新函数（游戏代码可能更新了）')

    mbs_row, mbs_rva = mbs_rows[0]
    mbs_tok = 0x06000000 | mbs_row
    rcs_tok = 0x06000000 | rcs_rows[0][0]
    fuf_row, fuf_rva = fuf_rows[0]

    pts = []
    cur_end = max(vsz, cursor_va)
    cur_vsz = struct.unpack_from('<I', a.raw, hoff + 8)[0]
    orig_vsz = vsz

    # --- 1) FieldCardViewBase::UpdateCardFrame (in-place: maxStack 2 -> 4, tail 93B)
    # 兼容两种函数布局：162B（旧版，res=loc.3, frame=loc.2, tail@0x45）与 153B（新版，res=loc.2, frame=loc.1, tail@0x3c）
    fo = a.off(fuf_rva)
    fh = a.raw[fo]
    if fh & 3 != 3:
        raise HotfixError('战场卡框函数头格式不认识')
    flags, maxs, codesz, _lsig = struct.unpack_from('<HHII', a.raw, fo)
    foff, fn = a.code(fuf_rva)
    fbody = bytes(a.raw[foff:foff + fn])
    if fn == 162 and codesz == 162 and fbody[:2] == b'\x02\x28' and fbody[6:10] == b'\x13\x04\x12\x04' and fbody[10] == 0x28:
        unsafe_tok, tail_off, res_loc, frame_loc = fbody[11:15], 0x45, 3, 2
    elif (fn == 153 and codesz == 153 and fbody[:2] == b'\x02\x28'
          and fbody[0x1a:0x1c] == b'\x02\x28' and fbody[0x20:0x25] == b'\x13\x04\x12\x04\x28'):
        unsafe_tok, tail_off, res_loc, frame_loc = fbody[0x25:0x29], 0x3c, 2, 1
    else:
        raise HotfixError('战场卡框函数结构和预期不一样（游戏代码可能更新了）')
    ld_res, st_frame, ld_frame = bytes([6 + res_loc]), bytes([10 + frame_loc]), bytes([6 + frame_loc])
    # 校验关键偏移（原版或已打补丁版）并构造 93 字节替换区（tail_off..end）
    orig_tail_head = b'\x2d\x11\x06\x12' + bytes([res_loc]) + b'\x28' + struct.pack('<I', mbs_tok) + b'\x2c\x07' + ld_res + b'\x6f'
    new_tail_head = (b'\x2d\x19\x12\x04\x28' + unsafe_tok + b'\x06\x12' + bytes([res_loc]) + b'\x16\x28'
                     + struct.pack('<I', rcs_tok) + b'\x2c\x07' + ld_res + b'\x6f')
    tail = fbody[tail_off:]
    f_mine = tail[:len(new_tail_head)] == new_tail_head and tail[-2:] == b'\x00\x00'
    if f_mine:
        new_tail = tail
        orig_tail = None
    else:
        if (tail[:len(orig_tail_head)] != orig_tail_head
                or tail[26:28] != b'\x33\x0e' or tail[40:42] != b'\x2e\x13'
                or tail[49:56] != b'\x02' + tail[19:25]
                or tail[61:67] != tail[19:25]):
            raise HotfixError('战场卡框函数后半段和预期不一样（游戏代码可能更新了）')
        get_frame_tok = tail[14:18]
        fld_frame = tail[21:25]
        fld_high = tail[30:34]
        fn_ishigh = tail[35:40]
        fn_mesh = tail[56:61]
        tail_rest = tail[71:]                   # 71..93 (22B): if(!_isLowQuality) UpdateCardFrameMaterial; else Low;
        new_tail = (new_tail_head + get_frame_tok + st_frame
                    + b'\x02\x7b' + fld_frame + ld_frame + b'\x33\x0e'
                    + b'\x02\x7b' + fld_high + b'\x02' + fn_ishigh + b'\x2e\x0e'
                    + b'\x02' + ld_frame + b'\x7d' + fld_frame
                    + b'\x02' + ld_frame + fn_mesh
                    + ld_frame + b'\x16\x31\x01\x2a'
                    + tail_rest + b'\x00\x00')
        if len(new_tail) != len(tail):
            raise HotfixError('战场卡框补丁长度计算错误')
        orig_tail = tail
    new_maxs = max(maxs, 4)
    pts.append(('战场暗金卡框校验：maxStack', fo + 2,
                None if maxs >= 4 else struct.pack('<H', maxs),
                struct.pack('<H', new_maxs), struct.pack('<H', maxs)))
    pts.append(('战场暗金卡框校验：IL', foff + tail_off,
                orig_tail, new_tail, tail))

    # --- 2) CardUtils::TryFindCardStyleMasterByStyleId (guard styleId <= 0 when .text cave fits)
    moff, mn = a.code(mbs_rva)
    mbody = bytes(a.raw[moff:moff + mn])
    m_mine = mbody[:len(STYLE_GUARD)] == STYLE_GUARD
    m_rva_off = a.m_start + (mbs_row - 1) * a.m_size
    if m_mine:
        m_new_blob = bytes(a.raw[moff - 1:moff + mn])
        m_body_rva, m_blob_off = mbs_rva, moff - 1
        pts.append(('StyleId 哨兵拦截：新函数', m_blob_off, None, m_new_blob, m_new_blob))
        pts.append(('StyleId 哨兵拦截：函数入口', m_rva_off, None, struct.pack('<I', m_body_rva), struct.pack('<I', m_body_rva)))
    elif mn == 31 and mbody[:2] == b'\x02\x28' and mbody[6:8] == b'\x10\x00' and mbody[-6:] == b'\x2c\x02\x17\x2a\x16\x2a':
        m_new_il = STYLE_GUARD + mbody[:-6] + b'\x2a'
        m_new_blob = bytes([(len(m_new_il) << 2) | 2]) + m_new_il
        try:
            m_body_rva, m_blob_off, cur_end = _alloc_cave(a, cur_end, len(m_new_blob))
            m_cur_blob = bytes(a.raw[m_blob_off:m_blob_off + len(m_new_blob)])
            if m_cur_blob in (b'\x00' * len(m_new_blob), m_new_blob):
                pts.append(('StyleId 哨兵拦截：新函数', m_blob_off,
                            None if m_cur_blob == m_new_blob else b'\x00' * len(m_new_blob), m_new_blob, m_cur_blob))
                pts.append(('StyleId 哨兵拦截：函数入口', m_rva_off,
                            struct.pack('<I', mbs_rva), struct.pack('<I', m_body_rva),
                            struct.pack('<I', struct.unpack_from('<I', a.raw, m_rva_off)[0])))
                new_vsz = max(orig_vsz, cur_end)
                pts.append(('暗金卡框补丁：代码段长度', hoff + 8,
                            None if cur_vsz >= new_vsz else struct.pack('<I', orig_vsz),
                            struct.pack('<I', new_vsz), struct.pack('<I', cur_vsz)))
        except HotfixError:
            pass
    return pts, cur_end


PREMIUM = 'IsHighPremiumCard'
# 原版 CardUtils.IsHighPremiumCard(int cardId)（30 字节）：
#   ldarg.0; brtrue.s +2; ldc.i4.0; ret; call MasterData.get_Instance; callvirt get_CardMaster; ldarg.0;
#   callvirt FindByCardId; callvirt get_FoilType; ldc.i4.2; ceq; ret
PREMIUM_HEAD = b'\x02\x2d\x02\x16\x2a\x28'
PREMIUM_TAIL = b'\x18\xfe\x01\x2a'


def _text_sec(a):
    return next((s for s in a.sec_hdrs if s[0] == '.text'), None)


def _alloc_cave(a, cursor_va, size):
    """在 .text 节末尾找一块 4 字节对齐的空余（>= size 字节），返回 (body_rva, body_off, new_cursor_va)。"""
    text = _text_sec(a)
    if not text:
        raise HotfixError('找不到代码段')
    _nm, _hoff, vsz, va, rsz, rptr = text
    start_va = max(vsz, cursor_va)
    body_rva = va + (start_va + 3) // 4 * 4
    end = body_rva - va + size
    if end > rsz:
        raise HotfixError('代码段末尾没有空余放新的函数')
    body_off = rptr + body_rva - va
    return body_rva, body_off, end


def _sec_of_rva(a, rva):
    """rva 落在哪个节（按 PE 节表，含 VirtualSize 与 raw 取的较大者）。"""
    for nm, hoff, vsz, va, rsz, rptr in a.sec_hdrs:
        if va <= rva < va + max(vsz, rsz):
            return nm, hoff, vsz, va, rsz, rptr
    return None


def _alloc_cave_any(a, size):
    """在 .text 之外的节的 raw 尾部空隙里放新 IL（抬高该节 VirtualSize 让它被映射进内存）。
    新版游戏 .text 末尾已经填满，_alloc_cave 用不了，只能借 .rsrc 这类节的尾部 padding。
    返回 (body_rva, body_off, 节头偏移, 新 VirtualSize)；找不到返回 None。"""
    secs = sorted(a.sec_hdrs, key=lambda s: s[3])
    for i, (nm, hoff, vsz, va, rsz, rptr) in enumerate(secs):
        if nm in ('.text', '.reloc') or not rsz:
            continue
        nxt = secs[i + 1][3] if i + 1 < len(secs) else va + max(vsz, rsz)
        span = min(rsz, nxt - va)                     # 这一节能装进内存的最大字节
        body = (vsz + 3) // 4 * 4
        if body + size > span:
            continue
        body_off = rptr + body
        if any(a.raw[body_off:body_off + size]):
            continue
        return va + body, body_off, hoff, body + size
    return None


def _premium_points(a, ms, callee, cursor_va=0):
    """高级异画判断：IsHighPremiumCard(id) 改成先 id = ConvertStarterToCardIdInt(id) 再按原逻辑判断。
    为什么：卡面异画原来靠把普通卡/闪卡的 FoilType 改成 2 让游戏走异画显示，但 FoilType 也决定能不能合成
    （CardListDataSet.SelectCraftEntries：FoilType 非 0 的卡要先拥有才列进合成），没有这张卡就合成不了。
    现在 FoilType 不改，只靠主数据的“普通卡 → 异画卡”映射，让“是不是高级异画”的判断认成异画。
    原版映射表 740 行映射前后的 FoilType==2 完全一致，所以不加映射行时和原版等价。
    新方法体比原来长 8 字节，原地放不下：优先写进 .text 节末尾的空余（老版本这里是 0）；
    新版（11.10.15.2）的 .text 已经被填满，退而在其它节（.rsrc 等）的 raw 尾部空隙里放，
    MethodDef 的 RVA 指过去，并抬高该节的 VirtualSize 让它被映射。三处都是普通字节替换，可以原样还原。"""
    rows = [(row, rva) for row, (nm, rva) in ms.items() if nm == PREMIUM]
    if len(rows) != 1:
        raise HotfixError('找不到判断高级异画的函数（游戏代码可能更新了）')
    row, rva = rows[0]
    text = _text_sec(a)
    if not text:
        raise HotfixError('找不到代码段')
    _name, hoff, vsz, va, _rsz, rptr = text
    rva_off = a.m_start + (row - 1) * a.m_size          # MethodDef 行开头 4 字节就是 RVA
    off, n = a.code(rva)
    body = bytes(a.raw[off:off + n])
    mine = body[:8] == b'\x02\x28' + struct.pack('<I', callee) + b'\x10\x00'
    orig_rva = None
    if mine:
        new_body = bytes(a.raw[off - 1:off + n])
        body_rva = rva
        cur_rva = rva
        body_off = off - 1
        sec = _sec_of_rva(a, rva) or text
        sec_hoff, sec_vsz = sec[1], sec[2]
        new_vsz = sec_vsz
    else:
        if n != 30 or body[:6] != PREMIUM_HEAD or body[-4:] != PREMIUM_TAIL:
            raise HotfixError('判断高级异画的函数和预期不一样（游戏代码可能更新了）')
        orig_il = body[5:]
        il = b'\x02\x28' + struct.pack('<I', callee) + b'\x10\x00' + b'\x02\x2d\x02\x16\x2a' + orig_il
        new_body = bytes([(len(il) << 2) | 2]) + il
        orig_rva = struct.unpack_from('<I', a.raw, rva_off)[0]
        cur_rva = rva
        try:
            body_rva, body_off, end = _alloc_cave(a, cursor_va, len(new_body))
            sec_hoff, sec_vsz, new_vsz = hoff, vsz, max(vsz, end)
        except HotfixError:
            al = _alloc_cave_any(a, len(new_body))
            if not al:
                raise
            body_rva, body_off, sec_hoff, new_vsz = al
            sec_vsz = struct.unpack_from('<I', a.raw, sec_hoff + 8)[0]
    cur_body = bytes(a.raw[body_off:body_off + len(new_body)])
    if not mine and cur_body not in (b'\x00' * len(new_body), new_body):
        raise HotfixError('准备放新函数的空位已被占用')
    new_vsz = max(new_vsz, sec_vsz)
    cur_vsz = struct.unpack_from('<I', a.raw, sec_hoff + 8)[0]
    pts = [('高级异画判断：新函数', body_off, None if cur_body == new_body else b'\x00' * len(new_body), new_body, cur_body),
           ('高级异画判断：代码段长度', sec_hoff + 8, None if cur_vsz >= new_vsz else struct.pack('<I', sec_vsz),
            struct.pack('<I', new_vsz), struct.pack('<I', cur_vsz)),
           ('高级异画判断：函数入口', rva_off, None if mine else struct.pack('<I', orig_rva),
            struct.pack('<I', body_rva), struct.pack('<I', cur_rva))]
    return pts, (new_vsz if sec_hoff != hoff else max(vsz, cursor_va))


import re  # noqa: E402

# 原版 IsHighPremiumCard 的完整方法体（tiny 头 0x7A = 30 字节 IL），中间是 4 个调用的 token
_PREMIUM_ORIG_RE = re.compile(rb'\x7a\x02\x2d\x02\x16\x2a\x28.{4}\x6f.{4}\x02\x6f.{4}\x6f.{4}\x18\xfe\x01\x2a', re.S)


def _premium_row(a):
    ms = a.methods_of(TYPE_NS, TYPE_NAME)
    rows = [(row, rva) for row, (nm, rva) in ms.items() if nm == PREMIUM]
    return rows[0] if len(rows) == 1 else (None, None)


def _body_ok(a, rva):
    """rva 处是不是一个能解析的方法体（不是被清零的空余区）。"""
    try:
        off, n = a.code(rva)
    except HotfixError:
        return False
    return 0 < n and off + n <= len(a.raw) and a.raw[off + n - 1] == 0x2A


def _find_orig_premium(a, row, il_tail=None):
    """在代码段里找原版 IsHighPremiumCard 的方法体，返回它的 RVA（找不到或不唯一返回 None）。
    il_tail：已知的原方法体 IL 去掉开头 5 字节（从我们写的新方法体里取），有它就精确匹配。"""
    text = next((s for s in a.sec_hdrs if s[0] == '.text'), None)
    if not text:
        return None
    name, hoff, vsz, va, rsz, rptr = text
    seg = bytes(a.raw[rptr:rptr + rsz])
    if il_tail is not None:
        pat = b'\x7a\x02\x2d\x02\x16\x2a' + il_tail
        hits = [m.start() for m in re.finditer(re.escape(pat), seg)]
    else:
        hits = [m.start() for m in _PREMIUM_ORIG_RE.finditer(seg)]
    if len(hits) > 1:
        # 方法体按 MethodDef 顺序排：取前后两个方法之间的那个
        lo = max((a.method(r)[1] for r in range(max(1, row - 8), row) if a.method(r)[1]), default=0)
        hi = min((a.method(r)[1] for r in range(row + 1, min(a.n_methods, row + 8) + 1) if a.method(r)[1]),
                 default=1 << 32)
        hits = [h for h in hits if lo < va + h < hi]
    return va + hits[0] if len(hits) == 1 else None


def _find_orig_in_text(a, row, pat_re):
    """在 .text 代码段里按正则匹配原版方法体，优先取邻近 MethodDef RVA 区间内的唯一命中。"""
    text = _text_sec(a)
    if not text:
        return None
    _nm, _hoff, _vsz, va, rsz, rptr = text
    seg = bytes(a.raw[rptr:rptr + rsz])
    hits = [m.start() for m in pat_re.finditer(seg)]
    if len(hits) > 1:
        lo = max((a.method(r)[1] for r in range(max(1, row - 8), row) if a.method(r)[1]), default=0)
        hi = min((a.method(r)[1] for r in range(row + 1, min(a.n_methods, row + 8) + 1) if a.method(r)[1]),
                 default=1 << 32)
        hits = [h for h in hits if lo < va + h < hi]
    return va + hits[0] if len(hits) == 1 else None


def _moved_gold_fix_edits(a, unpatch=False):
    """按当前生效元数据检查/还原 StyleId 守卫搬进 .text 末尾的函数（FieldCardViewBase.UpdateCardFrame 为原地补丁，按记录还原）。"""
    text = _text_sec(a)
    if not text:
        return []
    ms_cu = a.methods_of(TYPE_NS, TYPE_NAME)
    mbs = [(row, rva) for row, (nm, rva) in ms_cu.items() if nm == MASTER_BY_STYLE and rva]
    edits = []
    if len(mbs) == 1:
        m_row, m_rva = mbs[0]
        m_rva_off = a.m_start + (m_row - 1) * a.m_size
        if not _body_ok(a, m_rva):
            orig_rva = _find_orig_in_text(a, m_row, re.compile(rb'\x7e\x02\x28.{4}\x10\x00.{21}\x16\x2a', re.S))
            if orig_rva:
                edits.append((m_rva_off, struct.pack('<I', orig_rva)))
        elif unpatch:
            moff, mn = a.code(m_rva)
            mbody = bytes(a.raw[moff:moff + mn])
            if mbody[:len(STYLE_GUARD)] == STYLE_GUARD:
                orig_prefix = mbody[len(STYLE_GUARD):-1]
                orig_rva = _find_orig_in_text(a, m_row, re.compile(rb'\x7e' + re.escape(orig_prefix) + rb'\x2c\x02\x17\x2a\x16\x2a', re.S))
                if orig_rva:
                    edits.append((m_rva_off, struct.pack('<I', orig_rva)))
                    edits.append((moff - 1, b'\x00' * (1 + mn)))
    return edits


def _premium_fix_edits(a, unpatch=False):
    """按文件里**当前生效**的元数据（120 帧补丁会把整块元数据搬到文件末尾）处理高级异画与暗金框补丁：
    - 入口指向的方法体已经坏了：把入口指回原版方法体；
    - unpatch=True 且入口指向我们写的新函数：入口指回原版，新函数清零，代码段长度改回去。
    返回 [(偏移, 新字节)]，不用改返回 []。"""
    row, rva = _premium_row(a)
    edits = []
    text = _text_sec(a)
    if row and rva and text:
        _name, hoff, vsz, va, _rsz, _rptr = text
        rva_off = a.m_start + (row - 1) * a.m_size          # MethodDef 行开头 4 字节就是 RVA
        callee = _callee(a)
        if not _body_ok(a, rva):
            orig = _find_orig_premium(a, row)
            if orig:
                edits.append((rva_off, struct.pack('<I', orig)))
        elif unpatch and callee is not None:
            off, n = a.code(rva)
            body = bytes(a.raw[off:off + n])
            if body[:8] == b'\x02\x28' + struct.pack('<I', callee) + b'\x10\x00':
                orig = _find_orig_premium(a, row, body[13:])
                if orig:
                    edits.append((rva_off, struct.pack('<I', orig)))
                    edits.append((off - 1, b'\x00' * (n + 1)))
    edits += _moved_gold_fix_edits(a, unpatch=unpatch)
    if unpatch and text and edits:
        _name, hoff, vsz, va, _rsz, rptr = text
        buf = bytearray(a.raw[rptr:rptr + vsz])
        for o, data in edits:
            if rptr <= o < rptr + vsz:
                buf[o - rptr:o - rptr + len(data)] = data
        end = len(buf)
        while end > 0 and buf[end - 1] == 0:
            end -= 1
        if end < vsz:
            edits.append((hoff + 8, struct.pack('<I', end)))
    return edits


# ------------------------------------------------------------------ 普卡显示为闪卡（按场景生效）
FOIL_SCENES = ('battle', 'deck', 'collection')
FOIL_MAGIC_BEG = b'SVWBFOIL1'
FOIL_MAGIC_END = b'LIOWBVS1'

_IL_ARG_ONE = {
    0x0E: 1, 0x0F: 1, 0x10: 1, 0x11: 1, 0x12: 1, 0x13: 1, 0x1F: 1,
    0x20: 4, 0x21: 8, 0x22: 4, 0x23: 8, 0x27: 4, 0x28: 4, 0x29: 4,
    0x6F: 4, 0x70: 4, 0x71: 4, 0x72: 4, 0x73: 4, 0x74: 4, 0x75: 4,
    0x79: 4, 0x7B: 4, 0x7C: 4, 0x7D: 4, 0x7E: 4, 0x7F: 4,
    0x80: 4, 0x81: 4, 0x8C: 4, 0x8D: 4, 0x8F: 4,
    0xA3: 4, 0xA4: 4, 0xA5: 4, 0xC2: 4, 0xC6: 4, 0xD0: 4, 0xDD: 4, 0xDE: 1,
}
_IL_SHORT_BR = set(range(0x2B, 0x38)) | {0xDE}
_IL_LONG_BR = set(range(0x38, 0x45)) | {0xDD}
_IL_ARG_FE = {0x09: 2, 0x0A: 2, 0x0B: 2, 0x0C: 2, 0x0D: 2, 0x0E: 2,
              0x06: 4, 0x07: 4, 0x15: 4, 0x16: 4, 0x19: 1, 0x1C: 4}


def _align(x, n):
    return (x + n - 1) // n * n


def _decode_il(code):
    """ECMA-335 IL 解码：返回 [(offset, bytes, kind, target_or_targets), ...]。"""
    insns = []
    i, n = 0, len(code)
    while i < n:
        op = code[i]
        if op == 0xFE:
            ln = 2 + _IL_ARG_FE.get(code[i + 1], 0)
            insns.append((i, code[i:i + ln], 'fe', None))
            i += ln
        elif op == 0x45:
            cnt = struct.unpack_from('<I', code, i + 1)[0]
            ln = 5 + 4 * cnt
            base = i + ln
            targs = [base + struct.unpack_from('<i', code, i + 5 + 4 * k)[0] for k in range(cnt)]
            insns.append((i, code[i:i + ln], 'switch', targs))
            i += ln
        elif op in _IL_SHORT_BR:
            rel = struct.unpack_from('<b', code, i + 1)[0]
            insns.append((i, code[i:i + 2], 'short', i + 2 + rel))
            i += 2
        elif op in _IL_LONG_BR:
            rel = struct.unpack_from('<i', code, i + 1)[0]
            insns.append((i, code[i:i + 5], 'long', i + 5 + rel))
            i += 5
        else:
            ln = 1 + _IL_ARG_ONE.get(op, 0)
            insns.append((i, code[i:i + ln], 'op', None))
            i += ln
    if i != n:
        raise HotfixError(f'IL 解码长度不匹配（{i} != {n}）')
    return insns


def _parse_method_blob(a, rva):
    """解析 MethodDef 指向的方法体，返回 dict(maxs, lsig, code, eh_clauses, eh_is_fat, is_tiny)。"""
    ho = a.off(rva)
    h0 = a.raw[ho]
    if h0 & 3 == 2:
        csz = h0 >> 2
        return {'is_tiny': True, 'maxs': 8, 'lsig': 0,
                'code': bytes(a.raw[ho + 1:ho + 1 + csz]), 'eh': [], 'eh_fat': False}
    if h0 & 3 != 3:
        raise HotfixError('方法头格式不认识')
    flags, maxs, csz, lsig = struct.unpack_from('<HHII', a.raw, ho)
    hs = (flags >> 12) * 4
    co = ho + hs
    code = bytes(a.raw[co:co + csz])
    eh = []
    eh_fat = False
    if flags & 8:
        eo = _align(co + csz, 4)
        ef0 = a.raw[eo]
        eh_fat = bool(ef0 & 0x40)
        if eh_fat:
            esz = struct.unpack_from('<I', a.raw, eo)[0] >> 8
            for k in range(4, esz, 24):
                fl, to, tl, ho_, hl, ft = struct.unpack_from('<IIIIII', a.raw, eo + k)
                eh.append((fl, to, tl, ho_, hl, ft))
        else:
            esz = a.raw[eo + 1]
            for k in range(4, esz, 12):
                fl, to, tl, ho_, hl, ft = struct.unpack_from('<HIHBBI', a.raw, eo + k)
                eh.append((fl, to, tl, ho_, hl, ft))
    return {'is_tiny': False, 'maxs': maxs, 'lsig': lsig, 'code': code,
            'eh': eh, 'eh_fat': eh_fat, 'init_locals': bool(flags & 0x10)}


def _pack_method_blob(maxs, lsig, code, eh=(), init_locals=True):
    """把 IL 和异常处理表打包成合法的 Tiny 或 4-byte aligned Fat 方法体。"""
    if not eh and len(code) < 64 and not lsig and maxs <= 8:
        return bytes([(len(code) << 2) | 2]) + code
    flags = 0x3003 | (0x0010 if init_locals else 0) | (0x0008 if eh else 0)
    hdr = struct.pack('<HHII', flags, max(maxs, 4), len(code), lsig)
    if not eh:
        return hdr + code
    pad = b'\x00' * ((4 - (len(code) % 4)) % 4)
    need_fat = any(tl > 255 or hl > 255 or to > 65535 or ho_ > 65535
                   for _, to, tl, ho_, hl, _ in eh)
    if need_fat:
        esz = 4 + 24 * len(eh)
        ebody = b''.join(struct.pack('<IIIIII', fl, to, tl, ho_, hl, ft) for fl, to, tl, ho_, hl, ft in eh)
        eh_hdr = struct.pack('<I', 0x41 | (esz << 8))
    else:
        esz = 4 + 12 * len(eh)
        ebody = b''.join(struct.pack('<HIHBBI', fl, to, tl, ho_, hl, ft) for fl, to, tl, ho_, hl, ft in eh)
        eh_hdr = struct.pack('<BBH', 0x01, esz, 0)
    return hdr + code + pad + eh_hdr + ebody


def _rewrite_il(a, rva, insertions):
    """在指定原 IL 偏移处前插字节块，自动重算短/长分支、switch 与 EH 表，返回打包好的新方法体字节。
    insertions: {orig_off: bytes_to_insert}（不能落在任何分支或 EH 的边界内部，也不能作为分支落地目标）。"""
    m = _parse_method_blob(a, rva)
    insns = _decode_il(m['code'])
    ins_map = dict(insertions)
    targets = set()
    for _o, _b, kind, targ in insns:
        if kind in ('short', 'long'):
            targets.add(targ)
        elif kind == 'switch':
            targets.update(targ)
    for ioff in ins_map:
        if ioff in targets:
            raise HotfixError(f'IL 插入点 +{ioff} 被分支直接命中')

    # 用段模式重算：先记录每条指令当前长度（短跳超范围会自动升级为长跳）
    use_long = {o: False for o, _, kind, _ in insns if kind == 'short'}
    for _ in range(16):
        off_map = {}
        cur = 0
        for o, raw_b, kind, _ in insns:
            if o in ins_map:
                cur += len(ins_map[o])
            off_map[o] = cur
            if kind == 'short' and use_long[o]:
                cur += 5
            else:
                cur += len(raw_b)
        off_map[len(m['code'])] = cur
        expanded = False
        for o, raw_b, kind, targ in insns:
            if kind == 'short' and not use_long[o]:
                rel = off_map[targ] - (off_map[o] + 2)
                if not (-128 <= rel <= 127):
                    use_long[o] = True
                    expanded = True
        if not expanded:
            break
    else:
        raise HotfixError('IL 分支升级未收敛')

    # 写出新 IL 流
    out = bytearray()
    for o, raw_b, kind, targ in insns:
        if o in ins_map:
            out += ins_map[o]
        if kind == 'short':
            if use_long[o]:
                op2 = 0xDD if raw_b[0] == 0xDE else raw_b[0] + 0x0D
                rel = off_map[targ] - (off_map[o] + 5)
                out += bytes([op2]) + struct.pack('<i', rel)
            else:
                rel = off_map[targ] - (off_map[o] + 2)
                out += bytes([raw_b[0]]) + struct.pack('<b', rel)
        elif kind == 'long':
            rel = off_map[targ] - (off_map[o] + 5)
            out += bytes([raw_b[0]]) + struct.pack('<i', rel)
        elif kind == 'switch':
            base = off_map[o] + len(raw_b)
            out += raw_b[:5]
            for tg in targ:
                out += struct.pack('<i', off_map[tg] - base)
        else:
            out += raw_b

    # 重算 EH 表偏移
    new_eh = []
    for fl, to, tl, ho_, hl, ft in m['eh']:
        nto = off_map[to]
        ntl = off_map[to + tl] - nto
        nho = off_map[ho_]
        nhl = off_map[ho_ + hl] - nho
        nft = off_map[ft] if fl == 1 else ft
        new_eh.append((fl, nto, ntl, nho, nhl, nft))
    return _pack_method_blob(m['maxs'], m['lsig'], bytes(out), new_eh, m.get('init_locals', True))


def _find_unique_method(a, ns, tn, fn, pred=None):
    hits = [(r, rva) for r, (nm, rva) in a.methods_of(ns, tn).items() if nm == fn and rva]
    if pred:
        hits = [(r, rva) for r, rva in hits if pred(r, rva)]
    if len(hits) != 1:
        raise HotfixError(f'找不到唯一的 {tn}.{fn}（找到 {len(hits)} 个）')
    return hits[0]


def _method_tok(a, ns, tn, fn):
    r, _ = _find_unique_method(a, ns, tn, fn)
    return 0x06000000 | r


def _all_method_toks(a, ns, tn, fn):
    return {0x06000000 | r for r, (nm, _rva) in a.methods_of(ns, tn).items() if nm == fn}


def _find_set_premium_insertions(a, rva, set_prem_tok):
    """HandCardViewCreator / DeckEdit / CardDetail 里调用 HandCardView.SetPremium 前压栈 cardId 后的插入点。"""
    off, n = a.code(rva)
    insns = _decode_il(bytes(a.raw[off:off + n]))
    pts = []
    for idx, (o, b, _, _) in enumerate(insns):
        if b[0] in (0x28, 0x6F) and struct.unpack_from('<I', b, 1)[0] == set_prem_tok:
            if idx < 2 or insns[idx - 1][1][0] not in (0x06, 0x07, 0x08, 0x09, 0x0E, 0x16, 0x17):
                raise HotfixError('SetPremium 调用参数栈与预期不一致')
            pts.append(insns[idx - 1][0])
    if not pts:
        raise HotfixError('找不到 HandCardView.SetPremium 调用点')
    return pts


def _find_after_card_id_load(a, rva, target_call_toks, nth_unsafe=1):
    """查找调用 SetTexture/SetTextureAsync 之前第 nth_unsafe 次加载 int cardId（call UnsafeGetValue 后一条指令）的位置。"""
    off, n = a.code(rva)
    insns = _decode_il(bytes(a.raw[off:off + n]))
    pts = []
    for idx, (_o, b, _, _) in enumerate(insns):
        if b[0] in (0x28, 0x6F) and struct.unpack_from('<I', b, 1)[0] in target_call_toks:
            # 从该调用向前 15 条内搜全部 call 指令，定位压入第 1 个 arg (cardId) 的位置
            calls = []
            for j in range(max(0, idx - 15), idx):
                if insns[j][1][0] == 0x28:
                    calls.append(j)
            if len(calls) < nth_unsafe:
                raise HotfixError('SetTexture 前找不到 cardId 取值调用')
            j_hit = calls[-nth_unsafe]
            pts.append(insns[j_hit + 1][0])
    if not pts:
        raise HotfixError('找不到 SetTexture 调用点')
    return pts


def _build_gp_body(a):
    """构造安全版 CardUtils.GetPremiumCardId(int cardId) 的 Tiny 方法体及自身行号：
    if (cardId > 0 && MasterData.Instance.CardMaster.FindByCardId(cardId)?.FoilType == 0)
        return Model.CardId.GetPremiumCardId(cardId);
    return cardId;"""
    gp_row, gp_rva = _find_unique_method(a, TYPE_NS, TYPE_NAME, 'GetPremiumCardId')
    gt_row, gt_rva = _find_unique_method(a, TYPE_NS, TYPE_NAME, 'GetPremiumType')
    gt_off, gt_n = a.code(gt_rva)
    gt = bytes(a.raw[gt_off:gt_off + gt_n])
    if (gt_n != 28 or gt[0] != 0x28 or gt[5] != 0x6F or gt[10:13] != b'\x0F\x00\x28'
            or gt[17] != 0x6F or gt[22] != 0x6F or gt[27] != 0x2A):
        raise HotfixError('CardUtils.GetPremiumType 结构与预期不一致')
    m_inst, m_cm, m_find, m_foil = gt[1:5], gt[6:10], gt[18:22], gt[23:27]
    gp_off, gp_n = a.code(gp_rva)
    gp_orig = bytes(a.raw[gp_off:gp_off + gp_n])
    if gp_n == 7 and gp_orig[:2] == b'\x02\x28' and gp_orig[6] == 0x2A:
        model_gp = gp_orig[2:6]
    elif gp_n == 44 and gp_orig[:6] == b'\x02\x16\x30\x02\x02\x2A':
        model_gp = gp_orig[-5:-1]
    else:
        raise HotfixError('CardUtils.GetPremiumCardId 结构与预期不一致')
    il = (b'\x02\x16\x30\x02\x02\x2A'
          + b'\x28' + m_inst + b'\x6F' + m_cm + b'\x02\x6F' + m_find
          + b'\x25\x2D\x03\x26\x02\x2A'
          + b'\x6F' + m_foil + b'\x2C\x02\x02\x2A'
          + b'\x02\x28' + model_gp + b'\x2A')
    blob = _pack_method_blob(2, 0, il, (), False)
    return gp_row, gp_rva, blob


def _find_foil_footer(a):
    """若当前 View.bytes 已打过普卡闪卡补丁，解析写入在 .reloc 末尾区域的元信息：
    返回 {'blob_off', 'blob_len', 'scene_mask', 'entries': [(row, orig_rva, new_rva)], 'at_sec_end': bool} 或 None。"""
    if not a.sec_hdrs:
        return None
    _nm, _hoff, vsz, _va, rsz, rptr = a.sec_hdrs[-1]
    seg_end = rptr + min(len(a.raw) - rptr, max(vsz, rsz))
    # 常见情况 1：刚写完还没开 120 帧，或者先开 120 帧后打的补丁 -> 尾标签正好落在 rptr + vsz 处
    tail_pos = rptr + vsz - (len(FOIL_MAGIC_END) + 4)
    if tail_pos >= rptr and bytes(a.raw[tail_pos:tail_pos + len(FOIL_MAGIC_END)]) == FOIL_MAGIC_END:
        total_len = struct.unpack_from('<I', a.raw, tail_pos + len(FOIL_MAGIC_END))[0]
        blob_off = rptr + vsz - total_len
        if blob_off >= rptr:
            fpos = bytes(a.raw[blob_off:rptr + vsz]).rfind(FOIL_MAGIC_BEG)
            if fpos >= 0:
                meta_off = blob_off + fpos + len(FOIL_MAGIC_BEG)
                sz2, orig_vsz, mask, cnt = struct.unpack_from('<IIHH', a.raw, meta_off)
                if sz2 == total_len and cnt <= 32:
                    entries = [struct.unpack_from('<III', a.raw, meta_off + 12 + 12 * i) for i in range(cnt)]
                    return {'blob_off': blob_off, 'blob_len': total_len, 'orig_vsz': orig_vsz,
                            'scene_mask': mask, 'entries': entries, 'at_sec_end': True}
    # 情况 2：打了闪卡后又开过 120 帧（120 帧元数据加在后面），搜索 .reloc 节内唯一魔数
    pos = bytes(a.raw[rptr:seg_end]).find(FOIL_MAGIC_BEG)
    if pos >= 0:
        meta_off = rptr + pos + len(FOIL_MAGIC_BEG)
        if meta_off + 12 <= seg_end:
            total_len, orig_vsz, mask, cnt = struct.unpack_from('<IIHH', a.raw, meta_off)
            end_tag_off = meta_off + 12 + 12 * cnt
            if cnt <= 32 and end_tag_off + len(FOIL_MAGIC_END) + 4 <= seg_end:
                if bytes(a.raw[end_tag_off:end_tag_off + len(FOIL_MAGIC_END)]) == FOIL_MAGIC_END:
                    sz_end = struct.unpack_from('<I', a.raw, end_tag_off + len(FOIL_MAGIC_END))[0]
                    if sz_end == total_len:
                        blob_off = end_tag_off + len(FOIL_MAGIC_END) + 4 - total_len
                        if blob_off >= rptr:
                            entries = [struct.unpack_from('<III', a.raw, meta_off + 12 + 12 * i) for i in range(cnt)]
                            return {'blob_off': blob_off, 'blob_len': total_len, 'orig_vsz': orig_vsz,
                                    'scene_mask': mask, 'entries': entries, 'at_sec_end': False}
    return None


def _foil_scenes_from_mask(mask):
    return [sc for i, sc in enumerate(FOIL_SCENES) if (mask >> i) & 1]


def _foil_mask_from_scenes(scenes):
    s = set(scenes or ())
    m = 0
    for i, sc in enumerate(FOIL_SCENES):
        if sc in s:
            m |= (1 << i)
    return m


def _foil_unpatch_raw(raw):
    """从 raw（明文 PE bytearray）中干净脱除已安装的普卡闪卡补丁：恢复 MethodDef RVA，清零扩展块，能缩回就缩回。"""
    a = _Asm(raw)
    info = _find_foil_footer(a)
    if not info:
        return bytes(raw), False
    for row, orig_rva, new_rva in info['entries']:
        if 1 <= row <= a.n_methods:
            q = a.m_start + (row - 1) * a.m_size
            cur_rva = struct.unpack_from('<I', raw, q)[0]
            if cur_rva == new_rva or not _body_ok(a, cur_rva):
                struct.pack_into('<I', raw, q, orig_rva)
    boff, blen = info['blob_off'], info['blob_len']
    last_nm, hoff, vsz, va, rsz, rptr = a.sec_hdrs[-1]
    raw[boff:boff + blen] = b'\x00' * blen
    if info['at_sec_end']:
        pe_end = rptr + rsz
        trailer = bytes(raw[pe_end:])
        new_vsz = info['orig_vsz']
        new_rsz = _align(new_vsz, a.file_align)
        out = bytearray(raw[:rptr + new_rsz])
        if len(out) < rptr + new_rsz:
            out += b'\x00' * (rptr + new_rsz - len(out))
        out += trailer
        struct.pack_into('<I', out, hoff + 8, new_vsz)
        struct.pack_into('<I', out, hoff + 16, new_rsz)
        struct.pack_into('<I', out, a.opt + 56, _align(va + new_vsz, a.sect_align))
        return bytes(out), True
    return bytes(raw), True


def _foil_apply_raw(raw, scenes):
    """把指定 scenes 的普卡闪卡补丁写入明文 PE bytearray，返回 (new_raw, changed)。"""
    norm = tuple(sc for sc in FOIL_SCENES if sc in set(scenes or ()))
    a = _Asm(raw)
    cur_info = _find_foil_footer(a)
    if cur_info and tuple(_foil_scenes_from_mask(cur_info['scene_mask'])) == norm:
        # 校验当前所有记录的 MethodDef RVA 是否依然完好指向新函数
        ok = all(struct.unpack_from('<I', a.raw, a.m_start + (row - 1) * a.m_size)[0] == new_rva
                 and _body_ok(a, new_rva) for row, _o, new_rva in cur_info['entries'])
        if ok:
            return bytes(raw), False
    if cur_info:
        raw_clean, _ = _foil_unpatch_raw(bytearray(raw))
        raw = bytearray(raw_clean)
        a = _Asm(raw)
    if not norm:
        return bytes(raw), bool(cur_info)

    gp_row, gp_rva, gp_blob = _build_gp_body(a)
    gp_tok_le = struct.pack('<I', 0x06000000 | gp_row)
    call_gp = b'\x28' + gp_tok_le  # stack: [..., int cardId] -> [..., int premiumCardId]

    new_bodies = [(gp_row, gp_rva, gp_blob)]
    sel = set(norm)

    if 'battle' in sel:
        # 1) BattleViewUtil::GetTextureCardId(int? cardId, bool isNormalCard)
        bvu_row, bvu_rva = _find_unique_method(a, TYPE_NS, 'BattleViewUtil', 'GetTextureCardId')
        bo, bn = a.code(bvu_rva)
        bbody = bytes(a.raw[bo:bo + bn])
        if bbody[-8:-6] != b'\x0F\x00' or bbody[-6] != 0x28 or bbody[-1] != 0x2A:
            raise HotfixError('BattleViewUtil.GetTextureCardId 结构与预期不一致')
        unsafe_tok = bbody[-5:-1]
        bvu_il = b'\x0F\x00\x28' + unsafe_tok + call_gp + b'\x2A'
        new_bodies.append((bvu_row, bvu_rva, _pack_method_blob(2, 0, bvu_il, (), False)))
        # 2) HandCardViewCreator::GetOrCreateHandCard (x2) & GetOrCreateHandCardEvolve
        hcv_sp = _method_tok(a, TYPE_NS, 'HandCardView', 'SetPremium')
        for mname in ('GetOrCreateHandCard', 'GetOrCreateHandCardEvolve'):
            for row, (nm, rva) in a.methods_of(TYPE_NS, 'HandCardViewCreator').items():
                if nm == mname and rva:
                    ins = _find_set_premium_insertions(a, rva, hcv_sp)
                    new_bodies.append((row, rva, _rewrite_il(a, rva, {p: call_gp for p in ins})))
        # 3) ShowDeckCardVfx::.ctor：己方牌堆闪卡数置为 40，触发局内最高档全金卡组落牌 & 牌堆常驻金光环特效
        sd_row, sd_rva = _find_unique_method(a, TYPE_NS, 'ShowDeckCardVfx', '.ctor')
        ally_ud_tok = _method_tok(a, TYPE_NS, 'BattleView', 'get_AllyUserData')
        sdo, sdn = a.code(sd_rva)
        sd_ins = _decode_il(bytes(a.raw[sdo:sdo + sdn]))
        ally_hits = [idx for idx, (_o, b, _, _) in enumerate(sd_ins)
                     if b[0] in (0x28, 0x6F) and struct.unpack_from('<I', b, 1)[0] == ally_ud_tok]
        if (len(ally_hits) != 1 or ally_hits[0] + 2 >= len(sd_ins)
                or sd_ins[ally_hits[0] + 1][1][0] != 0x7B or sd_ins[ally_hits[0] + 2][1][0] != 0x7D):
            raise HotfixError('ShowDeckCardVfx..ctor 结构与预期不一致')
        stfld_off = sd_ins[ally_hits[0] + 2][0]
        new_bodies.append((sd_row, sd_rva, _rewrite_il(a, sd_rva, {stfld_off: b'\x26\x1F\x28'})))  # pop; ldc.i4.s 40

    if 'deck' in sel:
        hcv_sp = _method_tok(a, TYPE_NS, 'HandCardView', 'SetPremium')
        hcv_st = _all_method_toks(a, TYPE_NS, 'HandCardView', 'SetTexture') | _all_method_toks(a, TYPE_NS, 'HandCardView', 'SetTextureAsync')
        c2_sp = _method_tok(a, TYPE_NS, 'Card2DView', 'SetPremium')
        # 1) DeckEditCardCreator::Create（包含 HandCardView.SetPremium 的大预览重载）
        dc_row, dc_rva = _find_unique_method(
            a, TYPE_NS, 'DeckEditCardCreator', 'Create',
            lambda _r, rva: struct.pack('<I', hcv_sp) in bytes(a.raw[a.code(rva)[0]:a.code(rva)[0] + a.code(rva)[1]]))
        dc_pts = {p: call_gp for p in (_find_set_premium_insertions(a, dc_rva, hcv_sp)
                                       + _find_after_card_id_load(a, dc_rva, hcv_st, nth_unsafe=2))}
        new_bodies.append((dc_row, dc_rva, _rewrite_il(a, dc_rva, dc_pts)))
        # 2) DeckEditCardHolder::SetCardStyle
        dh_row, dh_rva = _find_unique_method(a, TYPE_NS, 'DeckEditCardHolder', 'SetCardStyle')
        dh_pts = {p: call_gp for p in (_find_set_premium_insertions(a, dh_rva, hcv_sp)
                                       + _find_after_card_id_load(a, dh_rva, hcv_st, nth_unsafe=2))}
        new_bodies.append((dh_row, dh_rva, _rewrite_il(a, dh_rva, dh_pts)))
        # 3) DeckEditCard2DHolderCreator::GetOrCreateHandCard & Initialize
        for fn in ('GetOrCreateHandCard', 'Initialize'):
            r2d, rva2d = _find_unique_method(a, TYPE_NS, 'DeckEditCard2DHolderCreator', fn)
            o2, n2 = a.code(rva2d)
            ins2 = _decode_il(bytes(a.raw[o2:o2 + n2]))
            pts2 = {ioff: call_gp for ioff, b, _, _ in ins2
                    if b[0] in (0x28, 0x6F) and struct.unpack_from('<I', b, 1)[0] == c2_sp}
            if not pts2:
                raise HotfixError(f'DeckEditCard2DHolderCreator.{fn} 中找不到 Card2DView.SetPremium')
            new_bodies.append((r2d, rva2d, _rewrite_il(a, rva2d, pts2)))

    if 'collection' in sel:
        # 1) CardUtils::GetCardMaterialPathByVariant(int cardId, ...) -> arg.0
        mv_row, mv_rva = _find_unique_method(a, TYPE_NS, TYPE_NAME, 'GetCardMaterialPathByVariant')
        new_bodies.append((mv_row, mv_rva, _rewrite_il(a, mv_rva, {0: b'\x02' + call_gp + b'\x10\x00'})))
        # 2) Card2DView::SetPremium(int cardId) -> arg.1
        c2_row, c2_rva = _find_unique_method(a, TYPE_NS, 'Card2DView', 'SetPremium')
        new_bodies.append((c2_row, c2_rva, _rewrite_il(a, c2_rva, {0: b'\x03' + call_gp + b'\x10\x01'})))
        # 3) CardDetailScreenDescPanel::SetCardInfo(int cardId, ...) -> arg.1
        sd_row, sd_rva = _find_unique_method(a, TYPE_NS, 'CardDetailScreenDescPanel', 'SetCardInfo')
        new_bodies.append((sd_row, sd_rva, _rewrite_il(a, sd_rva, {0: b'\x03' + call_gp + b'\x10\x01'})))
        # 4) CardDetailCardView::ChangeEvolve
        hcv_st = _all_method_toks(a, TYPE_NS, 'HandCardView', 'SetTexture')
        ce_row, ce_rva = _find_unique_method(a, TYPE_NS, 'CardDetailCardView', 'ChangeEvolve')
        ce_pts = {p: call_gp for p in _find_after_card_id_load(a, ce_rva, hcv_st, nth_unsafe=2)}
        new_bodies.append((ce_row, ce_rva, _rewrite_il(a, ce_rva, ce_pts)))
        # 5) CardDetailCardView::<SetCardAsync>d__N::MoveNext（有 EH 表，包含 HandCardView.SetPremium）
        hcv_sp = _method_tok(a, TYPE_NS, 'HandCardView', 'SetPremium')
        hcv_sp_pat = struct.pack('<I', hcv_sp)
        cd_sm = []
        for i, (_tns, tnm, ml) in enumerate(a.types):
            if tnm.startswith('<SetCardAsync>d__'):
                hi = a.types[i + 1][2] if i + 1 < len(a.types) else a.n_methods + 1
                for r in range(ml, hi):
                    nm, rva = a.method(r)
                    if nm == 'MoveNext' and rva:
                        o_s, n_s = a.code(rva)
                        if hcv_sp_pat in bytes(a.raw[o_s:o_s + n_s]):
                            # 进一步确认属于 CardDetailCardView（同方法内有 GetCardMaterialPathByVariant 调用）
                            mv_pat = struct.pack('<I', 0x06000000 | mv_row)
                            if mv_pat in bytes(a.raw[o_s:o_s + n_s]):
                                cd_sm.append((r, rva))
        if len(cd_sm) != 1:
            raise HotfixError(f'找不到唯一的详情页 SetCardAsync 状态机（找到 {len(cd_sm)} 个）')
        sm_row, sm_rva = cd_sm[0]
        sm_pts = {p: call_gp for p in _find_set_premium_insertions(a, sm_rva, hcv_sp)}
        new_bodies.append((sm_row, sm_rva, _rewrite_il(a, sm_rva, sm_pts)))

    # 将所有新函数体与尾部记录表打包写进 .reloc 节末尾（保留原本末尾的 NT_BUILD_STAMP）
    _last_nm, hoff, vsz, va, rsz, rptr = a.sec_hdrs[-1]
    pe_end = rptr + rsz
    if pe_end > len(raw) or len(raw) - pe_end > 4096:
        raise HotfixError('PE 结尾结构与预期不一致')
    trailer = bytes(raw[pe_end:])
    start = _align(vsz, 16)
    if start > rsz:
        raise HotfixError('最后一个节长度异常')

    buf = bytearray()
    entries = []
    for row, orig_rva, bbytes in new_bodies:
        pad_n = (_align(len(buf), 4) - len(buf))
        if pad_n:
            buf += b'\x00' * pad_n
        body_rva = va + start + len(buf)
        buf += bbytes
        entries.append((row, orig_rva, body_rva))
    buf += b'\x00' * ((_align(len(buf), 4) - len(buf)))
    footer_hdr_len = len(FOIL_MAGIC_BEG) + 12 + 12 * len(entries) + len(FOIL_MAGIC_END) + 4
    total_len = (start - vsz) + len(buf) + footer_hdr_len
    buf += FOIL_MAGIC_BEG
    buf += struct.pack('<IIHH', total_len, vsz, _foil_mask_from_scenes(norm), len(entries))
    for row, orig_rva, body_rva in entries:
        buf += struct.pack('<III', row, orig_rva, body_rva)
    buf += FOIL_MAGIC_END + struct.pack('<I', total_len)

    new_vsz = start + len(buf)
    new_rsz = _align(new_vsz, a.file_align)
    out = bytearray(raw[:rptr + start]) + buf
    out += b'\x00' * (rptr + new_rsz - len(out))
    out += trailer
    struct.pack_into('<I', out, hoff + 8, new_vsz)
    struct.pack_into('<I', out, hoff + 16, new_rsz)
    struct.pack_into('<I', out, a.opt + 56, _align(va + new_vsz, a.sect_align))

    # 在当前生效的 MethodDef 表（可能由 120 帧搬到了 .reloc，也可能在原 .text）写入新 RVA
    a2 = _Asm(out)
    for row, orig_rva, body_rva in entries:
        q = a2.m_start + (row - 1) * a2.m_size
        struct.pack_into('<I', out, q, body_rva)
    return bytes(out), True


def _foil_state(a):
    """读取当前已应用的普卡闪卡场景列表：{'foil': 'orig'|'patched'|'unknown', 'foil_scenes': [...], 'foil_why': ''}。"""
    try:
        info = _find_foil_footer(a)
        if not info:
            _build_gp_body(a)
            return {'foil': 'orig', 'foil_scenes': []}
        ok = all(struct.unpack_from('<I', a.raw, a.m_start + (row - 1) * a.m_size)[0] == new_rva
                 and _body_ok(a, new_rva) for row, _o, new_rva in info['entries'])
        if not ok:
            return {'foil': 'partial', 'foil_scenes': _foil_scenes_from_mask(info['scene_mask'])}
        return {'foil': 'patched', 'foil_scenes': _foil_scenes_from_mask(info['scene_mask'])}
    except HotfixError as ex:
        return {'foil': 'unknown', 'foil_scenes': [], 'foil_why': str(ex)}


def _foil_fix_edits(raw, unpatch=False):
    """若检测到损坏的普卡闪卡入口（或 unpatch=True 且有补丁），返回修复后的新字节，否则 None。"""
    plain = _plain(raw)
    a = _Asm(plain)
    info = _find_foil_footer(a)
    if not info:
        return None
    broken = any(not _body_ok(a, struct.unpack_from('<I', a.raw, a.m_start + (row - 1) * a.m_size)[0])
                 for row, _o, _n in info['entries'])
    if unpatch or broken:
        new_plain, changed = _foil_unpatch_raw(plain)
        if changed:
            return _encode_like(raw, new_plain)
    return None



# ------------------------------------------------------------------ 一代主战者：进化时卡牌放左上角
# 随从进化时，放大的卡牌停在哪、多大，由 BattleParameter 里按屏幕比例的几组参数决定（EvolveStartPath、EvolveCardScale…）。
# 游戏按主战者的 SkinType 选：豪华皮肤（SkinType 1）用 HighRank 那组——卡牌在左上角、约半屏高，人物特写在右；
# 其它皮肤用普通那组——卡牌在中间偏左、几乎占满屏高。一代主战者的进化是全屏特写、脸在正中，普通那组会把脸挡住。
# 补丁：BattleView.GetEvolveAspectRatioSetting / GetOpponentEvolveAspectRatioSetting 开头加一段——
#   当前（我方/对方）主战者的皮肤编号在名单里，就改用 GetHighRankEvolveAspectRatioSetting（豪华皮肤那组卡牌位置），
#   其余照原逻辑。演出流程（EvolveVfx）不变，只换卡牌的位置/大小参数；名单外的主战者完全不受影响。
# 新函数体和尾部记录写在最后一个节末尾（和普卡闪卡同样的做法），MethodDef 的 RVA 指过去；还原时指回、清零。
EVO_MAGIC_BEG = b'SVWBEVOC1'
EVO_MAGIC_END = b'1COVEBWVS'
EVO_SITES = (('GetEvolveAspectRatioSetting', 'get_AllyLeaderView'),
             ('GetOpponentEvolveAspectRatioSetting', 'get_OppoLeaderView'))
EVO_USE = 'GetHighRankEvolveAspectRatioSetting'
EVO_MAX_IDS = 4000


def norm_evo_ids(ids):
    out = set()
    for x in ids or ():
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if 0 < v < 0x7FFFFFFF:
            out.add(v)
    return tuple(sorted(out))[:EVO_MAX_IDS]


def _evo_find_footer(a):
    """已打的一代进化补丁的尾部记录：{'blob_off','blob_len','orig_vsz','entries':[(row, orig_rva, new_rva)],
    'ids': (...), 'at_sec_end'}；没有返回 None。"""
    if not a.sec_hdrs:
        return None
    _nm, _hoff, vsz, _va, rsz, rptr = a.sec_hdrs[-1]
    seg_end = rptr + min(len(a.raw) - rptr, max(vsz, rsz))
    seg = bytes(a.raw[rptr:seg_end])
    pos = seg.find(EVO_MAGIC_BEG)
    while pos >= 0:
        meta = rptr + pos + len(EVO_MAGIC_BEG)
        if meta + 12 <= seg_end:
            total_len, orig_vsz, cnt, nids = struct.unpack_from('<IIHH', a.raw, meta)
            end_tag = meta + 12 + 12 * cnt + 4 * nids
            if cnt <= 8 and end_tag + len(EVO_MAGIC_END) + 4 <= seg_end and \
                    bytes(a.raw[end_tag:end_tag + len(EVO_MAGIC_END)]) == EVO_MAGIC_END and \
                    struct.unpack_from('<I', a.raw, end_tag + len(EVO_MAGIC_END))[0] == total_len:
                fend = end_tag + len(EVO_MAGIC_END) + 4
                blob_off = fend - total_len
                if blob_off >= rptr:
                    entries = [struct.unpack_from('<III', a.raw, meta + 12 + 12 * i) for i in range(cnt)]
                    ids = struct.unpack_from('<%dI' % nids, a.raw, meta + 12 + 12 * cnt) if nids else ()
                    return {'blob_off': blob_off, 'blob_len': total_len, 'orig_vsz': orig_vsz,
                            'entries': entries, 'ids': tuple(ids), 'at_sec_end': fend == rptr + vsz}
        pos = seg.find(EVO_MAGIC_BEG, pos + 1)
    return None


def _evo_entries_ok(a, info):
    return all(struct.unpack_from('<I', a.raw, a.m_start + (row - 1) * a.m_size)[0] == new_rva
               and _body_ok(a, new_rva) for row, _o, new_rva in info['entries'])


def _evo_unpatch_raw(raw):
    """去掉一代进化补丁：MethodDef RVA 指回原函数、清零新函数块，补丁块在节末尾时把节缩回去。返回 (bytes, 是否改了)。"""
    raw = bytearray(raw)
    a = _Asm(raw)
    info = _evo_find_footer(a)
    if not info:
        return bytes(raw), False
    for row, orig_rva, new_rva in info['entries']:
        if 1 <= row <= a.n_methods:
            q = a.m_start + (row - 1) * a.m_size
            cur_rva = struct.unpack_from('<I', raw, q)[0]
            if cur_rva == new_rva or not _body_ok(a, cur_rva):
                struct.pack_into('<I', raw, q, orig_rva)
    boff, blen = info['blob_off'], info['blob_len']
    _nm, hoff, _vsz, va, rsz, rptr = a.sec_hdrs[-1]
    raw[boff:boff + blen] = b'\x00' * blen
    if info['at_sec_end']:
        trailer = bytes(raw[rptr + rsz:])
        new_vsz = info['orig_vsz']
        new_rsz = _align(new_vsz, a.file_align)
        out = bytearray(raw[:rptr + new_rsz])
        if len(out) < rptr + new_rsz:
            out += b'\x00' * (rptr + new_rsz - len(out))
        out += trailer
        struct.pack_into('<I', out, hoff + 8, new_vsz)
        struct.pack_into('<I', out, hoff + 16, new_rsz)
        struct.pack_into('<I', out, a.opt + 56, _align(va + new_vsz, a.sect_align))
        return bytes(out), True
    return bytes(raw), True


def _evo_bodies(a, ids):
    """按名单生成两个新函数体：[(MethodDef 行, 原 RVA, 新方法体)]。认不出代码抛 HotfixError。"""
    ns = 'Wizard2.View'
    bv = a.methods_of(ns, 'BattleView')
    if not bv:
        raise HotfixError('找不到 BattleView（游戏代码可能更新了）')

    def one(name):
        hits = [(r, rva) for r, (nm, rva) in bv.items() if nm == name and rva]
        if len(hits) != 1:
            raise HotfixError(f'找不到唯一的 BattleView.{name}（找到 {len(hits)} 个）')
        return hits[0]
    calc_tok = _method_tok(a, ns, 'EvolveViewAspectRatioSettings', 'CalcAspectSetting')
    idnum_tok = _method_tok(a, ns, 'BattleLeaderView', 'get_IdNumber')
    use_row, use_rva = one(EVO_USE)
    calc_pat = b'\x28' + struct.pack('<I', calc_tok)
    for row, rva in ((use_row, use_rva),):
        mb = _parse_method_blob(a, rva)
        if calc_pat not in mb['code'] or mb['eh']:
            raise HotfixError(f'BattleView.{EVO_USE} 结构和预期不一样（游戏代码可能更新了）')
    use_tok = 0x06000000 | use_row
    out = []
    for site, leader in EVO_SITES:
        row, rva = one(site)
        lrow, _lrva = one(leader)
        mb = _parse_method_blob(a, rva)
        code = mb['code']
        if mb['is_tiny'] or mb['eh'] or calc_pat not in code or code[-1] != 0x2A or len(code) > 0x100:
            raise HotfixError(f'BattleView.{site} 结构和预期不一样（游戏代码可能更新了，或已经打过补丁）')
        p = bytearray()
        p += b'\x02\x28' + struct.pack('<I', 0x06000000 | lrow)   # ldarg.0; call get_XxxLeaderView
        p += b'\x25\x2D\x06'                                     # dup; brtrue.s HAS
        p += b'\x26\x38'                                         # pop; br ORIG（rel32 稍后填）
        br_orig = [len(p)]
        p += b'\x00\x00\x00\x00'
        p += b'\x28' + struct.pack('<I', idnum_tok)             # HAS: call BattleLeaderView.get_IdNumber
        beqs = []
        for v in ids:
            p += b'\x25\x20' + struct.pack('<i', v) + b'\x3B'   # dup; ldc.i4 v; beq HIT
            beqs.append(len(p))
            p += b'\x00\x00\x00\x00'
        p += b'\x26\x38'                                         # pop; br ORIG
        br_orig.append(len(p))
        p += b'\x00\x00\x00\x00'
        hit = len(p)
        p += b'\x26\x02\x03\x28' + struct.pack('<I', use_tok) + b'\x2A'   # HIT: pop; ldarg.0; ldarg.1; call; ret
        orig_at = len(p)
        for at in br_orig:
            struct.pack_into('<i', p, at, orig_at - (at + 4))
        for at in beqs:
            struct.pack_into('<i', p, at, hit - (at + 4))
        blob = _pack_method_blob(max(mb['maxs'], 4), mb['lsig'], bytes(p) + code, (), mb.get('init_locals', True))
        out.append((row, rva, blob))
    return out


def _evo_apply_raw(raw, ids):
    """把一代进化补丁（名单 ids）写进明文 PE，返回 (新字节, 是否改了)。ids 为空就是去掉补丁。"""
    norm = norm_evo_ids(ids)
    a = _Asm(bytearray(raw))
    cur = _evo_find_footer(a)
    if cur and cur['ids'] == norm and norm and _evo_entries_ok(a, cur):
        return bytes(raw), False
    changed = False
    if cur:
        raw, changed = _evo_unpatch_raw(raw)
        a = _Asm(bytearray(raw))
    if not norm:
        return bytes(raw), changed
    bodies = _evo_bodies(a, norm)
    raw = bytearray(raw)
    _nm, hoff, vsz, va, rsz, rptr = a.sec_hdrs[-1]
    pe_end = rptr + rsz
    if pe_end > len(raw) or len(raw) - pe_end > 4096:
        raise HotfixError('PE 结尾结构与预期不一致')
    trailer = bytes(raw[pe_end:])
    start = _align(vsz, 16)
    if start > rsz:
        raise HotfixError('最后一个节长度异常')
    buf = bytearray()
    entries = []
    for row, orig_rva, bbytes in bodies:
        buf += b'\x00' * (_align(len(buf), 4) - len(buf))
        entries.append((row, orig_rva, va + start + len(buf)))
        buf += bbytes
    buf += b'\x00' * (_align(len(buf), 4) - len(buf))
    footer_len = len(EVO_MAGIC_BEG) + 12 + 12 * len(entries) + 4 * len(norm) + len(EVO_MAGIC_END) + 4
    total_len = (start - vsz) + len(buf) + footer_len
    buf += EVO_MAGIC_BEG + struct.pack('<IIHH', total_len, vsz, len(entries), len(norm))
    for e in entries:
        buf += struct.pack('<III', *e)
    buf += struct.pack('<%dI' % len(norm), *norm)
    buf += EVO_MAGIC_END + struct.pack('<I', total_len)
    new_vsz = start + len(buf)
    new_rsz = _align(new_vsz, a.file_align)
    out = bytearray(raw[:rptr + start]) + buf
    out += b'\x00' * (rptr + new_rsz - len(out))
    out += trailer
    struct.pack_into('<I', out, hoff + 8, new_vsz)
    struct.pack_into('<I', out, hoff + 16, new_rsz)
    struct.pack_into('<I', out, a.opt + 56, _align(va + new_vsz, a.sect_align))
    a2 = _Asm(out)
    for row, _orig_rva, body_rva in entries:
        struct.pack_into('<I', out, a2.m_start + (row - 1) * a2.m_size, body_rva)
    if not _evo_entries_ok(_Asm(out), _evo_find_footer(_Asm(out)) or {'entries': [(0, 0, 0)]}):
        raise HotfixError('一代进化补丁写完校验没通过')
    return bytes(out), True


def _evo_state(a):
    """{'evo': 'orig'|'patched'|'partial'|'unknown', 'evo_ids': [...], 'evo_why': ''}"""
    try:
        info = _evo_find_footer(a)
        if not info:
            _evo_bodies(a, (1,))
            return {'evo': 'orig', 'evo_ids': []}
        return {'evo': 'patched' if _evo_entries_ok(a, info) else 'partial', 'evo_ids': list(info['ids'])}
    except HotfixError as ex:
        return {'evo': 'unknown', 'evo_ids': [], 'evo_why': str(ex)}


def _evo_strip(raw):
    """原始（可能带 0x5A 头）文件字节 -> 去掉一代进化补丁后的字节（没有补丁返回 None）。"""
    plain = _plain(raw)
    new_plain, changed = _evo_unpatch_raw(bytes(plain))
    return _encode_like(raw, new_plain) if changed else None


def repair(data_dir):
    """检查所有副本，高级异画或普卡闪卡的入口坏了就指回原版。返回修好的副本路径列表。"""
    fixed = []
    for p in copies(data_dir):
        try:
            raw = gamefs.FS.read(p)
            edits = _premium_fix_edits(_Asm(_plain(raw)))
            if edits:
                _write_at(p, edits)
                raw = gamefs.FS.read(p)
            evo_fixed = False
            ea = _Asm(_plain(raw))
            einfo = _evo_find_footer(ea)
            if einfo and not _evo_entries_ok(ea, einfo):
                stripped = _evo_strip(raw)
                if stripped is not None:
                    gamefs.FS.write_atomic(p, stripped)
                    raw = stripped
                    evo_fixed = True
            repaired = _foil_fix_edits(raw, unpatch=False)
            if repaired is not None:
                gamefs.FS.write_atomic(p, repaired)
            if edits or repaired is not None or evo_fixed:
                fixed.append(p)
        except Exception:
            continue
    return fixed


HOME_TYPE = ('Wizard2.View', 'HomeView')
HOME_METHOD = 'SwitchSpine'
HOME_BANK_FMT = 'dx_home_{0}'


def _home_point(a, callee):
    """主页插画语音包：HomeView.SwitchSpine 里 LoadSoundBank(string.Format("dx_home_{0}", specificId))。
    把取 specificId 的 `ldloc.0; ldfld specificId`（6 字节）换成 `ldarg.2; call ConvertStarterToCardIdInt`（6 字节），
    也就是按 StarterCardIdMapper 映射后的插画 ID 加载语音包（查不到原样返回，和原版一样）。
    原插画没有语音包、来源插画有的时候，主数据加一行“原插画 → 来源插画”，就会直接加载来源插画的语音。
    返回 (名字, 偏移, 原版字节或 None, 补丁字节, 当前字节)；认不出返回 None。"""
    ms = a.methods_of(*HOME_TYPE)
    rvas = [rva for row, (nm, rva) in ms.items() if nm == HOME_METHOD and rva]
    if len(rvas) != 1:
        return None
    off, n = a.code(rvas[0])
    body = bytes(a.raw[off:off + n])
    new = b'\x04\x28' + struct.pack('<I', callee)
    hits = []
    for k in range(n - 16):
        if body[k] != 0x72 or body[k + 4] != 0x70:
            continue
        if a.user_string(struct.unpack_from('<I', body, k + 1)[0] & 0xFFFFFF) != HOME_BANK_FMT:
            continue
        cur = body[k + 5:k + 11]
        if body[k + 11] != 0x8C or body[k + 16] != 0x28:          # box int32; call String.Format
            continue
        if cur == new:
            hits.append((off + k + 5, None, cur))
        elif cur[:2] == b'\x06\x7b':
            # 确认这个字段就是方法开头 ldarg.2 存进去的 specificId（ldloc.0; ldarg.2; stfld 同一字段）
            if b'\x06\x04\x7d' + cur[2:] in body:
                hits.append((off + k + 5, cur, cur))
    if len(hits) != 1:
        return None
    o, orig, cur = hits[0]
    return ('主页插画语音包', o, orig, new, cur)


def _callee(a):
    cal = [row for row, (nm, rva) in a.methods_of(TYPE_NS, TYPE_NAME).items() if nm == CALLEE]
    return 0x06000000 | cal[0] if len(cal) == 1 else None


def _state(pts):
    done = [cur == new for _, _, _, new, cur in pts]
    return 'patched' if all(done) else ('orig' if not any(done) else 'partial')


def analyze(raw):
    """返回 {'state': 卡面异画补丁 'orig'|'patched'|'partial'|'unknown', 'points': [(偏移, 原版字节, 补丁字节)], 'why',
    'home': 主页语音补丁 'orig'|'patched'|'unknown', 'home_point': (偏移, 原版字节, 补丁字节) 或 None,
    'frame_gold': 暗金卡框战场修复补丁 'orig'|'patched'|'partial'|'unknown', 'frame_gold_points': [...],
    'foil': 普卡显示闪卡补丁 'orig'|'patched'|'partial'|'unknown', 'foil_scenes': [...]}。"""
    a = _Asm(_plain(raw))
    out = {}
    end_va = 0
    try:
        pts, end_va = _points(a)
        out.update(state=_state(pts), points=[(off, orig, new) for _, off, orig, new, _ in pts])
    except HotfixError as ex:
        out.update(state='unknown', why=str(ex), points=[])
    callee = _callee(a)
    hp = _home_point(a, callee) if callee else None
    if hp:
        out.update(home=_state([hp]), home_point=(hp[1], hp[2], hp[3]))
    else:
        out.update(home='unknown', home_point=None)
    try:
        gpts, _end_va2 = _gold_frame_points(a, end_va)
        out.update(frame_gold=_state(gpts), frame_gold_points=[(off, orig, new) for _, off, orig, new, _ in gpts])
    except HotfixError as ex:
        out.update(frame_gold='unknown', frame_gold_why=str(ex), frame_gold_points=[])
    out.update(_foil_state(a))
    out.update(_evo_state(a))
    return out


def copies(data_dir):
    """所有 View.bytes 副本：安装包自带、StreamingAssets 补丁目录、LocalLow 补丁目录（老版本）；
    手机版只有游戏下载后拷出来的 files/Hotfix/Android/Release（安装包里那份改不了，游戏优先用下载的新版）。"""
    cands = [os.path.join(data_dir, 'StreamingAssets', 'Hotfix', 'Release'),
             os.path.join(data_dir, 'StreamingAssets', 'Hotfix', 'Windows', 'Release'),
             os.path.join(data_dir, 'files', 'Hotfix', 'Android', 'Release')]
    try:
        with open(os.path.join(data_dir, 'app.info'), encoding='utf-8') as fp:
            company, product = [x.strip() for x in fp.read().split('\n')[:2]]
        if company and product:
            cands.append(os.path.join(os.path.expanduser('~'), 'AppData', 'LocalLow', company, product,
                                      'Hotfix', 'Windows', 'Release'))
    except Exception:
        pass
    return [os.path.normpath(os.path.join(p, 'View.bytes')) for p in cands
            if gamefs.FS.isfile(os.path.join(p, 'View.bytes'))]


def _copy_ver(d):
    """副本目录里的热更新版本号（游戏按它决定加载哪份代码）。"""
    for nm in ('version_windows.txt', 'version_android.txt', 'version_ios.txt'):
        try:
            txt = gamefs.FS.read(os.path.join(d, nm)).decode('utf-8', 'replace').strip()
        except Exception:
            continue
        nums = re.findall(r'\d+', txt)
        if nums:
            return tuple(int(x) for x in nums[:4])
    return None


def _active_copy(paths):
    """游戏实际会加载的那份 View.bytes（补丁目录版本比安装包自带的新就用补丁目录，否则用安装包自带的）。"""
    if len(paths) <= 1:
        return paths[0] if paths else None
    norm = lambda s: s.replace('\\', '/').lower()
    base = next((p0 for p0 in paths if norm(p0).endswith('/streamingassets/hotfix/release/view.bytes')), None)
    best = base
    bestv = _copy_ver(os.path.dirname(base)) if base else None
    for p0 in paths:
        if p0 == base:
            continue
        v = _copy_ver(os.path.dirname(p0))
        if v and (not bestv or v > bestv):
            best, bestv = p0, v
    return best


def _write_at(path, edits):
    """edits：[(偏移, 字节)]，一次写回。"""
    raw = bytearray(gamefs.FS.read(path))
    for off, data in edits:
        raw[off:off + len(data)] = data
    gamefs.FS.write_atomic(path, bytes(raw))


def status(data_dir):
    out = []
    for p in copies(data_dir):
        try:
            info = analyze(gamefs.FS.read(p))
        except Exception as ex:
            info = {'state': 'unknown', 'why': str(ex), 'points': [], 'home': 'unknown', 'home_point': None,
                    'frame_gold': 'unknown', 'frame_gold_points': [], 'foil': 'unknown', 'foil_scenes': [],
                    'evo': 'unknown', 'evo_ids': []}
        out.append({'path': p, **info})
    return out


def apply(data_dir, card=True, home=False, frame_gold=False, foil_scenes=(), evo_ids=()):
    """给所有副本打补丁（已打过的点跳过）。card：卡面异画；home：主页插画语音包；frame_gold：战场暗金框校验；
    foil_scenes：普卡显示为闪卡的生效场景（'battle'|'deck'|'collection' 的子集）；
    evo_ids：进化时卡牌放左上角（借豪华皮肤那组卡牌位置）的主战者皮肤编号（一代主战者用）。
    返回 (记录 {路径: [{'off', 'orig', 'new'} | {'foil': [...]}]}, 认不出的副本 [(路径, 原因)])。"""
    rec, bad, skipped = {}, [], []
    norm_foil = tuple(sc for sc in FOIL_SCENES if sc in set(foil_scenes or ()))
    norm_evo = norm_evo_ids(evo_ids)
    repair(data_dir)                 # 旧版留下的坏入口（打开牌组/手牌卡死）先修好
    sts = status(data_dir)
    active = _active_copy([st['path'] for st in sts])
    for st in sts:
        p = st['path']
        stale = active is not None and p != active      # 旧版本副本：游戏不会加载，改不动只记日志，不算失败
        todo = []
        if card:
            if st['state'] == 'unknown':
                if stale:
                    skipped.append((p, _copy_ver(os.path.dirname(p)), st.get('why', '')))
                else:
                    bad.append((p, st.get('why', '')))
            else:
                todo += [(off, orig, new) for off, orig, new in st['points'] if orig is not None]
        if home:
            if st.get('home_point') is None:
                if stale:
                    skipped.append((p, _copy_ver(os.path.dirname(p)), '找不到主页插画加载语音的那段代码'))
                else:
                    bad.append((p, '找不到主页插画加载语音的那段代码（游戏代码可能更新了）'))
            elif st['home_point'][1] is not None:
                todo.append(st['home_point'])
        if frame_gold:
            if st.get('frame_gold') == 'unknown':
                if stale:
                    skipped.append((p, _copy_ver(os.path.dirname(p)),
                                    st.get('frame_gold_why') or '找不到战场卡框刷新代码'))
                else:
                    bad.append((p, st.get('frame_gold_why') or '找不到战场卡框刷新代码（游戏代码可能更新了）'))
            else:
                # 若此次未同时打 card 补丁，需按当前文件的实时结尾重算新函数落点（避免用 analyze 时预留给 card 的 end_va）
                if not card and st.get('state') == 'orig':
                    gpts, _ = _gold_frame_points(_Asm(_plain(gamefs.FS.read(p))), 0)
                    todo += [(off, orig, new) for _, off, orig, new, _ in gpts if orig is not None]
                else:
                    todo += [(off, orig, new) for off, orig, new in st.get('frame_gold_points') or [] if orig is not None]
        items = []
        if todo:
            _write_at(p, [(off, new) for off, _, new in todo])
            items += [{'off': off, 'orig': orig.hex(), 'new': new.hex()} for off, orig, new in todo]
        # 一代进化补丁写在最后一个节的最外层：先摘掉，等闪卡处理完再按新名单打回去
        need_evo_op = bool(norm_evo) or st.get('evo') in ('patched', 'partial')
        if need_evo_op and st.get('evo') in ('patched', 'partial'):
            try:
                stripped = _evo_strip(gamefs.FS.read(p))
                if stripped is not None:
                    gamefs.FS.write_atomic(p, stripped)
            except HotfixError as ex:
                bad.append((p, str(ex)))
        # 普卡显示闪卡：如果原本已打旧场景现在要修改/关闭，或需要新打，统一经 _foil_apply_raw 处理
        need_foil_op = bool(norm_foil) or st.get('foil') in ('patched', 'partial')
        if need_foil_op:
            if norm_foil and st.get('foil') == 'unknown':
                if stale:
                    skipped.append((p, _copy_ver(os.path.dirname(p)), '找不到普卡闪卡相关的显示代码'))
                else:
                    bad.append((p, st.get('foil_why') or '找不到普卡闪卡相关的显示代码（游戏代码可能更新了）'))
            else:
                try:
                    cur_raw = gamefs.FS.read(p)
                    new_plain, changed = _foil_apply_raw(bytearray(_plain(cur_raw)), norm_foil)
                    if changed:
                        gamefs.FS.write_atomic(p, _encode_like(cur_raw, new_plain))
                    if norm_foil:
                        items.append({'foil': list(norm_foil)})
                except HotfixError as ex:
                    bad.append((p, str(ex)))
        if norm_evo:
            if st.get('evo') == 'unknown':
                if stale:
                    skipped.append((p, _copy_ver(os.path.dirname(p)), st.get('evo_why') or '找不到进化卡牌位置的代码'))
                else:
                    bad.append((p, st.get('evo_why') or '找不到进化卡牌位置的代码（游戏代码可能更新了）'))
            else:
                try:
                    cur_raw = gamefs.FS.read(p)
                    new_plain, changed = _evo_apply_raw(bytes(_plain(cur_raw)), norm_evo)
                    if changed:
                        gamefs.FS.write_atomic(p, _encode_like(cur_raw, new_plain))
                    items.append({'evo': list(norm_evo)})
                except HotfixError as ex:
                    bad.append((p, str(ex)))
        if items:
            rec[p] = items
    return rec, bad, skipped


def revert(rec):
    """按记录把补丁改回原样（文件已被游戏更新覆盖的跳过）。返回还原的份数。"""
    n = 0
    for p, items in (rec or {}).items():
        if isinstance(items, dict):            # v2.1.5 早期的记录：一份一个补丁点
            items = [items]
        try:
            raw = bytearray(gamefs.FS.read(p))
            evo_n = 0
            try:
                stripped = _evo_strip(bytes(raw))
                if stripped is not None:
                    raw = bytearray(stripped)
                    evo_n = 1
            except Exception:
                pass
            # 高级异画判断按当前生效的元数据还原（开过 120 帧时元数据被搬走了，记录里的入口偏移是旧位置）
            try:
                pre = _premium_fix_edits(_Asm(_plain(bytes(raw))), unpatch=True)
            except Exception:
                pre = []
            for off, data in pre:
                raw[off:off + len(data)] = data
            edits = [(r['off'], bytes.fromhex(r['orig'])) for r in items
                     if isinstance(r, dict) and 'off' in r
                     and raw[r['off']:r['off'] + len(bytes.fromhex(r['new']))] == bytes.fromhex(r['new'])]
            for off, data in edits:
                raw[off:off + len(data)] = data
            foil_clean = None
            try:
                foil_clean = _foil_fix_edits(bytes(raw), unpatch=True)
            except Exception:
                foil_clean = None
            if foil_clean is not None:
                gamefs.FS.write_atomic(p, foil_clean)
                n += 1
            elif edits or pre or evo_n:
                gamefs.FS.write_atomic(p, bytes(raw))
                n += 1
        except OSError:
            continue
    return n
