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
        self.md = self.off(struct.unpack_from('<I', r, cli + 8)[0])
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
    """所有补丁点：[(名字, 偏移, 原版字节或 None, 补丁字节, 当前字节)]；认不出抛 HotfixError。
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
    out += _premium_points(a, ms, callee)
    return out


PREMIUM = 'IsHighPremiumCard'
# 原版 CardUtils.IsHighPremiumCard(int cardId)（30 字节）：
#   ldarg.0; brtrue.s +2; ldc.i4.0; ret; call MasterData.get_Instance; callvirt get_CardMaster; ldarg.0;
#   callvirt FindByCardId; callvirt get_FoilType; ldc.i4.2; ceq; ret
PREMIUM_HEAD = b'\x02\x2d\x02\x16\x2a\x28'
PREMIUM_TAIL = b'\x18\xfe\x01\x2a'


def _premium_points(a, ms, callee):
    """高级异画判断：IsHighPremiumCard(id) 改成先 id = ConvertStarterToCardIdInt(id) 再按原逻辑判断。
    为什么：卡面异画原来靠把普通卡/闪卡的 FoilType 改成 2 让游戏走异画显示，但 FoilType 也决定能不能合成
    （CardListDataSet.SelectCraftEntries：FoilType 非 0 的卡要先拥有才列进合成），没有这张卡就合成不了。
    现在 FoilType 不改，只靠主数据的“普通卡 → 异画卡”映射，让“是不是高级异画”的判断认成异画。
    原版映射表 740 行映射前后的 FoilType==2 完全一致，所以不加映射行时和原版等价。
    新方法体比原来长 8 字节，原地放不下：写进 .text 节末尾的空余（文件里本来是 0），
    MethodDef 的 RVA 指过去，.text 的 VirtualSize 加上它的长度。三处都是普通的字节替换，可以原样还原。"""
    rows = [(row, rva) for row, (nm, rva) in ms.items() if nm == PREMIUM]
    if len(rows) != 1:
        raise HotfixError('找不到判断高级异画的函数（游戏代码可能更新了）')
    row, rva = rows[0]
    text = next((s for s in a.sec_hdrs if s[0] == '.text'), None)
    if not text:
        raise HotfixError('找不到代码段')
    name, hoff, vsz, va, rsz, rptr = text
    rva_off = a.m_start + (row - 1) * a.m_size          # MethodDef 行开头 4 字节就是 RVA
    off, n = a.code(rva)
    body = bytes(a.raw[off:off + n])
    # 已经打过：RVA 指向的方法体就是我们写的（开头 ldarg.0; call Convert; starg.s 0）
    mine = body[:8] == b'\x02\x28' + struct.pack('<I', callee) + b'\x10\x00'
    if mine:
        orig_il = body[13:]                              # 新方法体后半段就是原方法体去掉开头 5 字节
        new_body = bytes(a.raw[off - 1:off + n])
        body_rva = rva
        cur_rva = rva
        # 新方法体起点 = 原来的 .text 末尾；VirtualSize 原值 = 新方法体的 RVA - VA
        orig_vsz = body_rva - va
    else:
        if n != 30 or body[:6] != PREMIUM_HEAD or body[-4:] != PREMIUM_TAIL:
            raise HotfixError('判断高级异画的函数和预期不一样（游戏代码可能更新了）')
        orig_il = body[5:]
        body_rva = va + (vsz + 3) // 4 * 4
        cur_rva = rva
        orig_vsz = vsz
        il = b'\x02\x28' + struct.pack('<I', callee) + b'\x10\x00' + b'\x02\x2d\x02\x16\x2a' + orig_il
        new_body = bytes([(len(il) << 2) | 2]) + il
    end = body_rva - va + len(new_body)
    if end > rsz:
        raise HotfixError('代码段末尾没有空余放新的函数')
    body_off = rptr + body_rva - va
    cur_body = bytes(a.raw[body_off:body_off + len(new_body)])
    if not mine and cur_body not in (b'\x00' * len(new_body), new_body):
        raise HotfixError('代码段末尾的空余已被占用')
    new_vsz = max(orig_vsz, end)
    cur_vsz = struct.unpack_from('<I', a.raw, hoff + 8)[0]
    orig_rva = struct.unpack_from('<I', a.raw, rva_off)[0] if not mine else None
    pts = [('高级异画判断：新函数', body_off, None if cur_body == new_body else b'\x00' * len(new_body), new_body, cur_body),
           ('高级异画判断：代码段长度', hoff + 8, None if cur_vsz == new_vsz else struct.pack('<I', orig_vsz),
            struct.pack('<I', new_vsz), struct.pack('<I', cur_vsz)),
           ('高级异画判断：函数入口', rva_off, None if mine else struct.pack('<I', orig_rva),
            struct.pack('<I', body_rva), struct.pack('<I', cur_rva))]
    return pts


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


def _premium_fix_edits(a, unpatch=False):
    """按文件里**当前生效**的元数据（120 帧补丁会把整块元数据搬到文件末尾）处理高级异画补丁：
    - 入口指向的方法体已经坏了（旧版还原时只改了搬走前的那份元数据，新函数却被清零了 → 游戏打开牌组/手牌卡死）：
      把入口指回原版方法体；
    - unpatch=True 且入口指向我们写的新函数：入口指回原版，新函数清零，代码段长度改回去。
    返回 [(偏移, 新字节)]，不用改返回 []。"""
    row, rva = _premium_row(a)
    if not row or not rva:
        return []
    rva_off = a.m_start + (row - 1) * a.m_size
    text = next((s for s in a.sec_hdrs if s[0] == '.text'), None)
    if not text:
        return []
    name, hoff, vsz, va, rsz, rptr = text
    callee = _callee(a)
    if not _body_ok(a, rva):
        orig = _find_orig_premium(a, row)
        return [(rva_off, struct.pack('<I', orig))] if orig else []
    if not unpatch or callee is None:
        return []
    off, n = a.code(rva)
    body = bytes(a.raw[off:off + n])
    if body[:8] != b'\x02\x28' + struct.pack('<I', callee) + b'\x10\x00':
        return []
    orig = _find_orig_premium(a, row, body[13:])
    if not orig:
        return []
    edits = [(rva_off, struct.pack('<I', orig)), (off - 1, b'\x00' * (n + 1))]
    if vsz == rva - va + n + 1:                 # 代码段长度是打补丁时加长的，正好到新函数末尾
        edits.append((hoff + 8, struct.pack('<I', rva - va)))
    return edits


def repair(data_dir):
    """检查所有副本，高级异画判断的入口坏了就指回原版。返回修好的副本路径列表。"""
    fixed = []
    for p in copies(data_dir):
        try:
            raw = gamefs.FS.read(p)
            edits = _premium_fix_edits(_Asm(_plain(raw)))
        except Exception:
            continue
        if edits:
            _write_at(p, edits)
            fixed.append(p)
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
    'home': 主页语音补丁 'orig'|'patched'|'unknown', 'home_point': (偏移, 原版字节, 补丁字节) 或 None}。"""
    a = _Asm(_plain(raw))
    out = {}
    try:
        pts = _points(a)
        out.update(state=_state(pts), points=[(off, orig, new) for _, off, orig, new, _ in pts])
    except HotfixError as ex:
        out.update(state='unknown', why=str(ex), points=[])
    callee = _callee(a)
    hp = _home_point(a, callee) if callee else None
    if hp:
        out.update(home=_state([hp]), home_point=(hp[1], hp[2], hp[3]))
    else:
        out.update(home='unknown', home_point=None)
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
            info = {'state': 'unknown', 'why': str(ex), 'points': [], 'home': 'unknown', 'home_point': None}
        out.append({'path': p, **info})
    return out


def apply(data_dir, card=True, home=False):
    """给所有副本打补丁（已打过的点跳过）。card：卡面异画那两处；home：主页插画语音包那一处。
    返回 (记录 {路径: [{'off', 'orig', 'new'}]}, 认不出的副本 [(路径, 原因)])。"""
    rec, bad = {}, []
    repair(data_dir)                 # 旧版留下的坏入口（打开牌组/手牌卡死）先修好
    for st in status(data_dir):
        p = st['path']
        todo = []
        if card:
            if st['state'] == 'unknown':
                bad.append((p, st.get('why', '')))
            else:
                todo += [(off, orig, new) for off, orig, new in st['points'] if orig is not None]
        if home:
            if st.get('home_point') is None:
                bad.append((p, '找不到主页插画加载语音的那段代码（游戏代码可能更新了）'))
            elif st['home_point'][1] is not None:
                todo.append(st['home_point'])
        if todo:
            _write_at(p, [(off, new) for off, _, new in todo])
            rec[p] = [{'off': off, 'orig': orig.hex(), 'new': new.hex()} for off, orig, new in todo]
    return rec, bad


def revert(rec):
    """按记录把补丁改回原样（文件已被游戏更新覆盖的跳过）。返回还原的份数。"""
    n = 0
    for p, items in (rec or {}).items():
        if isinstance(items, dict):            # v2.1.5 早期的记录：一份一个补丁点
            items = [items]
        try:
            raw = bytearray(gamefs.FS.read(p))
            # 高级异画判断按当前生效的元数据还原（开过 120 帧时元数据被搬走了，记录里的入口偏移是旧位置）
            try:
                pre = _premium_fix_edits(_Asm(_plain(bytes(raw))), unpatch=True)
            except Exception:
                pre = []
            for off, data in pre:
                raw[off:off + len(data)] = data
            edits = [(r['off'], bytes.fromhex(r['orig'])) for r in items
                     if raw[r['off']:r['off'] + len(bytes.fromhex(r['new']))] == bytes.fromhex(r['new'])]
            if edits or pre:
                _write_at(p, pre + edits)
                n += 1
        except OSError:
            continue
    return n
