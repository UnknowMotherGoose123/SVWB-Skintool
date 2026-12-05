"""国际服卡面异画用的原生代码补丁（直接改 GameAssembly.dll 的机器码）。

国际服没有 HybridCLR 热更新程序集（``StreamingAssets/Hotfix/Release`` 下没有 View.bytes），
国服 hotfix.py 改的那几处 C# 逻辑在国际服里编译进了 GameAssembly.dll 的原生代码。这里用机器码
补丁复刻同样的效果（对应关系见 hotfix.py 的模块说明）：

① ``ConvertStarterFullArtToNormalFullArt``：原逻辑只给初始卡组（卡包 81001/81002）的卡查
   ``StarterCardIdMapper``；改成一进函数就跳到 ``ConvertStarterToCardIdInt``（手牌本来就走它，
   不看卡包），查得到映射就换。
② 两处「是不是初始卡」的判断：把 ``call IsStarterCard`` 之后的条件跳转改成无条件/不跳，
   让普通卡也走查映射的分支。
③ ``IsHighPremiumCard``：原逻辑只按卡 ID 自己的 FoilType==2 判断；改成先过映射再判断。
   主数据里给普通卡加一行「普通卡 → 异画卡」后，手牌、场上、收藏、卡牌详情都会按异画卡加载
   Spine 动画和材质（FoilType 保持原值，合成/分解规则不受影响）。

④ 主页插画语音：``HomeView.SwitchSpine`` 里按「装备的插画 ID」加载语音包
   ``LoadSoundBank(string.Format("dx_home_{0}", specificId))``。把取 specificId 的那两条指令
   （``mov eax,[rbp+0x18]``、``lea rdx,[rsp+0x30]``）改成先过一遍 ``ConvertStarterToCardIdInt``：
   主数据给「原本没有语音的插画」加一行「原插画 → 来源插画」后，主页就会播放来源插画的语音和台词。

国际服 GameAssembly.dll 里没有 global-metadata.dat（方法名/类型名加密塞在 .data 里），所以没法按
方法名查地址；但方法体是明文机器码。因此补丁点不写死地址，而是用「方法体里不会变的一段机器码
特征」现找，再按 PE 节表换算文件偏移——游戏更新后即使代码整体搬家（RVA 变了）也能认出来；只有
方法体本身被改写才会认不出，那时界面会明确报「认不出异画补丁点」，不会乱改。
补丁只改几个位置的机器码，长度不变；每个位置都先校验原字节。备份/还原复用 hotfix.revert。
"""
import hashlib
import os
import struct

from . import gamefs

DLL = 'GameAssembly.dll'
SECTION = 'il2cpp'              # 代码所在的节（明文，和磁盘上一模一样）

CAVE_FILL = 17                  # 跳板长度（正好放进 int3 对齐填充）

# ---- 方法体里的稳定特征（?? 是通配） ----
# ① ConvertStarterToCardIdInt(int) -> int 的尾部：查不到映射就原样返回输入 ID（唯一）
SIG_CARDID = ('45 33 c9 4c 8d 44 24 40 8b d3 48 8b c8 e8 ?? ?? ?? ?? '
              '84 c0 75 ?? 8b c3 48 83 c4 20 5b c3')
CARDID_TAIL = 0x2C              # 上面那段相对函数入口的偏移（兜底用）
CARDID_HEAD = ('40 53 48 83 ec 20 8b d9 48 c7 44 24 40 00 00 00 00 '
               '33 c9 e8')

# ② ConvertStarterFullArtToNormalFullArt(int) -> int：从函数入口往后第 7 个字节开始的一整段
#   （两段静态初始化检查 + 卡包 81001/81002 判断），打过补丁也不受影响
SIG_FULLART = ('3d ?? ?? ?? ?? 00 8b d9 75 ?? 48 8d 0d ?? ?? ?? ?? e8 ?? ?? ?? ?? '
               'c6 05 ?? ?? ?? ?? 01 48 8b 0d ?? ?? ?? ?? 83 b9 e0 00 00 00 00 75 ?? '
               'e8 ?? ?? ?? ?? 80 3d ?? ?? ?? ?? 00 75 ?? 48 8d 0d ?? ?? ?? ?? '
               'e8 ?? ?? ?? ?? c6 05 ?? ?? ?? ?? 01 48 89 74 24 30 33 c9 '
               '48 89 7c 24 38')

# ③ IsHighPremiumCard(int) -> bool：从函数入口往后第 7 个字节开始的一整段
SIG_PREMIUM = ('d9 85 c9 74 ?? 33 c9 e8 ?? ?? ?? ?? 48 85 c0 74 ?? 33 d2 48 8b c8 '
               'e8 ?? ?? ?? ?? 48 85 c0 74 ?? 45 33 c0 8b d3 48 8b c8 e8 ?? ?? ?? ?? '
               '48 85 c0 74 ?? 83 78 24 02 0f 94 c0 48 83 c4 20 5b c3')

# ④ 主页插画语音：HomeView.SwitchSpine 里 LoadSoundBank(string.Format("dx_home_{0}", specificId))
#    取 specificId（mov eax,[rbp+0x18]）→ box 成 object → 调 String::Format 的那一小段
SIG_HOME = ('8b 45 18 48 8d 54 24 30 48 8b 0d ?? ?? ?? ?? 89 44 24 30 e8 ?? ?? ?? ?? '
            '48 8b 0d ?? ?? ?? ?? 45 33 c0 48 8b d0 e8 ?? ?? ?? ??')
# 已经打过主页语音补丁的样子：头 8 字节被换成了 jmp + 3 个 nop
SIG_HOME_PATCHED = ('e9 ?? ?? ?? ?? 90 90 90 48 8b 0d ?? ?? ?? ?? 89 44 24 30 e8 ?? ?? ?? ?? '
                    '48 8b 0d ?? ?? ?? ?? 45 33 c0 48 8b d0 e8 ?? ?? ?? ??')
HOME_ORIG = b'\x8b\x45\x18\x48\x8d\x54\x24\x30'   # 原来这两条指令：取 ID、lea 参数缓冲
HOME_SITE = len(HOME_ORIG)                        # 补丁盖住的长度（8 字节）
HOME_CAVE1 = 17                                   # 跳板①：取 ID → 过映射 → 写参数 → 跳跳板②
HOME_CAVE2 = 10                                   # 跳板②：lea 参数缓冲 → 跳回原代码

# ② 两处「是不是初始卡」的守卫（特征包含前面的 test al,al，命中的偏移 +2 才是条件跳转）
SIG_SITE_A = '83 b9 e0 00 00 00 00 48 89 7c 24 38'
SIG_SITE_B = ('8b 7b 18 48 8b 0d ?? ?? ?? ?? 83 b9 e0 00 00 00 00 75 ?? '
              'e8 ?? ?? ?? ?? 33 d2 8b cf e8 ?? ?? ?? ?? 89 43 18')

# 跳板空洞：il2cpp 节里 >=17 字节的 int3 对齐填充，后面紧跟一个函数的 prologue
CAVE_AFTER = ('48 89 5c 24', '48 89 74 24', '48 89 7c 24', '48 83 ec',
              '40 53', '40 55', '40 56', '40 57', '4c 8b dc')

LOCATE_ERR = '这一版 GameAssembly.dll 里认不出异画补丁点（游戏更新过？）'


class HotfixError(Exception):
    pass


# ---------------------------------------------------------------- PE / 特征搜索
def _tokens(spec):
    return [None if t in ('??', '?') else int(t, 16) for t in spec.split()]


def _prepare(spec):
    """"45 33 ?? c9" -> (最长固定段作搜索锚, 锚相对偏移, 其余固定字节的校验表)。"""
    toks = _tokens(spec)
    best = (0, 0, 0)
    i, n = 0, len(toks)
    while i < n:
        if toks[i] is None:
            i += 1
            continue
        j = i
        while j < n and toks[j] is not None:
            j += 1
        if j - i > best[0]:
            best = (j - i, i, j)
        i = j
    _, s, e = best
    if not best[0]:
        raise HotfixError('内部错误：空的字节特征')
    needle = bytes(toks[s:e])
    checks = [(k, bytes([toks[k]]))
              for k in range(n) if toks[k] is not None and not s <= k < e]
    return needle, s, checks


def _find_all(raw, spec):
    needle, off0, checks = _prepare(spec)
    end = len(raw)
    out = []
    i = raw.find(needle)
    while i >= 0:
        base = i - off0           # 特征起始位置
        if base >= 0 and all(raw[base + o:base + o + len(b)] == b
                             and base + o + len(b) <= end for o, b in checks):
            out.append(base)
        i = raw.find(needle, i + 1)
    return out


def _one(raw, spec, what):
    hits = _find_all(raw, spec)
    if len(hits) != 1:
        raise HotfixError('认不出%s（特征命中 %d 处，游戏可能更新了）' % (what, len(hits)))
    return hits[0]


class _Pe:
    """只要能算 RVA <-> 文件偏移就够了。"""

    def __init__(self, raw):
        self.raw = raw
        self.sections = self._sections(raw)

    @staticmethod
    def _sections(raw):
        try:
            if len(raw) < 0x40 or raw[:2] != b'MZ':
                raise ValueError
            e = struct.unpack_from('<I', raw, 0x3C)[0]
            if raw[e:e + 4] != b'PE\0\0':
                raise ValueError
            n = struct.unpack_from('<H', raw, e + 6)[0]
            opt = e + 24
            magic = struct.unpack_from('<H', raw, opt)[0]
            if magic not in (0x10B, 0x20B):
                raise ValueError
            dd = opt + (112 if magic == 0x20B else 96)
            out = []
            for i in range(n):
                o = dd + 128 + i * 40
                name = raw[o:o + 8].rstrip(b'\0').decode('latin1', 'replace')
                vsize, vaddr, rsize, rawptr = struct.unpack_from('<IIII', raw, o + 8)
                out.append((name, vaddr, vsize, rawptr, rsize))
            if not out:
                raise ValueError
            return out
        except (ValueError, struct.error):
            raise HotfixError('%s 不是能认出来的 PE 文件（游戏文件可能不完整）' % DLL)

    def off(self, rva):
        for name, vaddr, vsize, rawptr, rsize in self.sections:
            if vaddr <= rva < vaddr + max(vsize, rsize):
                return rawptr + (rva - vaddr)
        raise HotfixError('补丁点 %#x 不在任何节里（游戏文件可能被改过）' % rva)

    def rva(self, off):
        for name, vaddr, vsize, rawptr, rsize in self.sections:
            if rawptr <= off < rawptr + rsize:
                return vaddr + (off - rawptr)
        raise HotfixError('文件偏移 %#x 不属于任何节（游戏文件可能被改过）' % off)

    def code_span(self):
        for sec in self.sections:
            if sec[0] == SECTION:
                return sec[3], sec[3] + sec[4]
        raise HotfixError('%s 里没有 %s 节（认不出这一版游戏）' % (DLL, SECTION))


# ---------------------------------------------------------------- 定位
def _locate_cardid(raw):
    """① 的目标函数 ConvertStarterToCardIdInt：尾部特征唯一，往前找函数入口。"""
    tail = _one(raw, SIG_CARDID, '「普通卡→异画卡 ID」函数')
    near = [o for o in _find_all(raw, CARDID_HEAD) if 0 < tail - o <= 0x100]
    off = max(near) if near else tail - CARDID_TAIL
    if off < 0 or raw[off:off + 1] != b'\x40':
        raise HotfixError('认不出「普通卡→异画卡 ID」函数入口（游戏可能更新了）')
    return off


def _locate_fullart(raw):
    """② 的目标函数 ConvertStarterFullArtToNormalFullArt（特征从入口 +7 开始）。"""
    return _one(raw, SIG_FULLART, '「完整卡图→普通卡图」函数') - 7


def _locate_premium(raw):
    """③ 的目标函数 IsHighPremiumCard（特征从入口 +7 开始）。"""
    return _one(raw, SIG_PREMIUM, '「异画卡判断」函数') - 7


def _locate_site(raw, spec, what):
    """② 的条件跳转：特征包含前面的 test al,al 两个字节。"""
    return _one(raw, spec, what) - 2


def _locate_home(raw):
    """④ 主页插画语音的补丁点（特征本身就是补丁点开头；打过补丁的话头部是 jmp）。
    返回 (文件偏移, 是否已打补丁)。"""
    hits = _find_all(raw, SIG_HOME)
    if len(hits) == 1:
        return hits[0], False
    hits2 = _find_all(raw, SIG_HOME_PATCHED)
    if len(hits2) == 1:
        return hits2[0], True
    raise HotfixError('认不出主页插画语音的补丁点（特征命中 %d / %d 处，游戏可能更新了）'
                      % (len(hits), len(hits2)))


def _find_caves(raw, pe, count=1):
    """在 il2cpp 节里找 count 个 >=17 字节的 int3 对齐填充（后面紧跟函数开头），放跳板用。"""
    start, end = pe.code_span()
    fill = b'\xcc' * CAVE_FILL
    heads = [b''.join(bytes([v]) for v in _tokens(s)) for s in CAVE_AFTER]
    out = []
    i = raw.find(fill, start, end)
    while i >= 0 and len(out) < count:
        j = i
        while j < end and raw[j] == 0xCC:
            j += 1
        after = raw[j:j + 4]
        if j - i >= CAVE_FILL and any(after.startswith(h) for h in heads):
            out.append(i)
            i = raw.find(fill, j, end)
        else:
            i = raw.find(fill, i + 1, end)
    if len(out) < count:
        raise HotfixError('代码里找不到放跳板的空洞（游戏可能更新了）')
    return out


def _find_cave(raw, pe):
    return _find_caves(raw, pe, 1)[0]


def _looks_like_cave(raw, off, legacy=None):
    """③ 的跳板。legacy=None 两种都认；True 只认旧写法（mov ebx,eax，跳回 +12，会跳过卡号为 0 的检查）；
    False 只认新写法（mov ecx,eax，跳回 +6）。"""
    mid = raw[off + 10:off + 12]
    ok_mid = {None: (b'\x8b\xd8', b'\x8b\xc8'), True: (b'\x8b\xd8',), False: (b'\x8b\xc8',)}[legacy]
    return (raw[off:off + 1] == b'\x53' and
            raw[off + 1:off + 2] == b'\xe8' and
            raw[off + 6:off + 10] == b'\x48\x83\xec\x20' and
            mid in ok_mid and
            raw[off + 12:off + 13] == b'\xe9')


def _looks_like_home1(raw, off):
    """主页语音跳板①：mov ecx,[rbp+0x18]; call ...; mov [rsp+0x30],eax; jmp ..."""
    return (raw[off:off + 3] == b'\x8b\x4d\x18' and
            raw[off + 3:off + 4] == b'\xe8' and
            raw[off + 8:off + 12] == b'\x89\x44\x24\x30' and
            raw[off + 12:off + 13] == b'\xe9')


def _looks_like_home2(raw, off):
    """主页语音跳板②：lea rdx,[rsp+0x30]; jmp ..."""
    return (raw[off:off + 5] == b'\x48\x8d\x54\x24\x30' and
            raw[off + 5:off + 6] == b'\xe9')


# ---------------------------------------------------------------- 补丁字节
def _jmp_from(src_rva, dst_rva):
    """jmp 近跳 + 2 个 nop（7 字节，盖住原来的函数开头）。"""
    return b'\xe9' + struct.pack('<i', dst_rva - (src_rva + 5)) + b'\x90\x90'


def _patch_cave(cave_rva, cardid_rva, resume_rva):
    """洞穴里的跳板（17 字节，正好放进空洞）：
        push rbx                        ; 等价于原函数的 prologue
        call ConvertStarterToCardIdInt  ; 普通卡 ID -> 异画卡 ID（查不到原样返回）
        sub rsp, 0x20                   ; 等价于原函数的 prologue
        mov ecx, eax                    ; 换过的 ID 放回参数寄存器
        jmp  原函数 +6                   ; 从 mov ebx,ecx 接着跑：原版「卡号为 0 直接返回 false」的检查照常执行
    2026-12-04 之前跳的是 +12（mov ebx,eax 后直接查表），把卡号为 0 的检查跳过了：对战里对手的暗牌卡号是 0，
    FindByCardId(0) 抛 KeyNotFoundException，一匹配到人就报错退回主页。
    """
    return (b'\x53' +
            b'\xe8' + struct.pack('<i', cardid_rva - (cave_rva + 1 + 5)) +
            b'\x48\x83\xec\x20' +
            b'\x8b\xc8' +
            b'\xe9' + struct.pack('<i', resume_rva - (cave_rva + 12 + 5)))


def _legacy_entry(new_entry):
    """旧写法的入口补丁：jmp + 两个 nop（把第 7 个字节 mov ebx,ecx 的 8b 也盖掉了）。"""
    return new_entry[:5] + b'\x90\x90'


def _legacy_cave(new_cave):
    """旧写法的跳板：mov ebx,eax，跳回 +12（比新写法的 +6 远 6 个字节）。"""
    rel = struct.unpack_from('<i', new_cave, 13)[0] + 6
    return new_cave[:10] + b'\x8b\xd8' + b'\xe9' + struct.pack('<i', rel)


def _jmp8(src_rva, dst_rva):
    """jmp 近跳 + 3 个 nop（8 字节，盖住主页语音补丁点那两条指令）。"""
    return b'\xe9' + struct.pack('<i', dst_rva - (src_rva + 5)) + b'\x90\x90\x90'


def _patch_home_cave1(cave_rva, cardid_rva, cave2_rva):
    """主页语音跳板①（17 字节）：
        mov ecx, [rbp+0x18]              ; specificId
        call ConvertStarterToCardIdInt   ; 过一遍「原插画 → 来源插画」映射（查不到原样返回）
        mov [rsp+0x30], eax              ; 原来的 box 参数
        jmp 跳板②
    """
    return (b'\x8b\x4d\x18' +
            b'\xe8' + struct.pack('<i', cardid_rva - (cave_rva + 3 + 5)) +
            b'\x89\x44\x24\x30' +
            b'\xe9' + struct.pack('<i', cave2_rva - (cave_rva + 12 + 5)))


def _patch_home_cave2(cave_rva, back_rva):
    """主页语音跳板②（10 字节）：lea rdx,[rsp+0x30]; jmp 回原代码。"""
    return (b'\x48\x8d\x54\x24\x30' +
            b'\xe9' + struct.pack('<i', back_rva - (cave_rva + 5 + 5)))


# ---------------------------------------------------------------- 补丁点
def _add(pts, raw, name, off, orig, new, legacy=None):
    """legacy：本工具旧版写过的字节（当成「还没打新补丁」，重新打时直接覆盖）。"""
    if off < 0 or len(raw) < off + len(new):
        raise HotfixError('「%s」的补丁点超出文件范围（游戏文件可能不完整）' % name)
    cur = raw[off:off + len(new)]
    if cur != orig and cur != new and cur != legacy:
        raise HotfixError('「%s」的字节特征对不上（游戏可能更新了）' % name)
    pts.append({'name': name, 'off': off, 'orig': orig, 'new': new, 'legacy': legacy})


def _points(raw):
    """按当前文件内容找补丁点（不写死地址）。

    返回 (异画补丁点, 异画认不出的原因, 主页语音补丁点, 主页语音认不出的原因)。
    两组分开找：一组认不出不影响另一组。"""
    try:
        pe = _Pe(raw)
    except HotfixError as ex:
        return [], str(ex), [], str(ex)
    try:
        card = _card_points(raw, pe)
        card_why = ''
    except HotfixError as ex:
        card, card_why = [], str(ex)
    try:
        home = _home_points(raw, pe)
        home_why = ''
    except HotfixError as ex:
        home, home_why = [], str(ex)
    return card, card_why, home, home_why


def _card_points(raw, pe):
    """① ② ③：卡面异画（普通卡按映射加载异画动画）。"""
    cardid_off = _locate_cardid(raw)
    fullart_off = _locate_fullart(raw)
    premium_off = _locate_premium(raw)
    site_a_off = _locate_site(raw, SIG_SITE_A, '普通卡动画②-a')
    site_b_off = _locate_site(raw, SIG_SITE_B, '普通卡动画②-b')

    cardid_rva = pe.rva(cardid_off)
    fullart_rva = pe.rva(fullart_off)
    premium_rva = pe.rva(premium_off)
    resume_rva = premium_rva + 6        # 跳回原函数的 mov ebx,ecx（后面是卡号为 0 的检查）

    # ③ 的跳板：已经打过补丁就从入口 jmp 的目标找；没打过就在代码里找 int3 空洞
    if raw[premium_off:premium_off + 1] == b'\xe9':
        cave_rva = premium_rva + 5 + struct.unpack_from('<i', raw, premium_off + 1)[0]
        cave_off = pe.off(cave_rva)
        if not _looks_like_cave(raw, cave_off):
            raise HotfixError('异画代码③的跳板内容对不上（游戏可能更新了）')
    else:
        cave_off = _find_cave(raw, pe)
        cave_rva = pe.rva(cave_off)

    pts = []
    # ① 函数入口改成 jmp ConvertStarterToCardIdInt（两者都是 int->int，尾跳安全）
    _add(pts, raw, '普通卡动画①', fullart_off,
         b'\x40\x53\x48\x83\xec\x20\x80', _jmp_from(fullart_rva, cardid_rva))
    # ② 两处 IsStarterCard 守卫改成「永远走映射」
    _add(pts, raw, '普通卡动画②-a', site_a_off, b'\x75\x29', b'\xeb\x29')
    _add(pts, raw, '普通卡动画②-b', site_b_off, b'\x74\x24', b'\x90\x90')
    # ③ 函数入口改成 jmp 代码洞穴（只盖前 6 个字节：jmp + nop，第 7 个字节 mov ebx,ecx 保持原样，跳板会跳回这里）
    entry = _jmp_from(premium_rva, cave_rva)[:6] + b'\x8b'
    _add(pts, raw, '高级异画判断③', premium_off,
         b'\x40\x53\x48\x83\xec\x20\x8b', entry, _legacy_entry(entry))
    # ③ 跳板
    cave = _patch_cave(cave_rva, cardid_rva, resume_rva)
    _add(pts, raw, '高级异画判断③跳板', cave_off, b'\xcc' * CAVE_FILL, cave, _legacy_cave(cave))
    return pts


def _home_points(raw, pe):
    """④：主页插画语音（dx_home_{specificId} 的 ID 先过映射）。"""
    site_off, site_patched = _locate_home(raw)
    cardid_off = _locate_cardid(raw)
    site_rva = pe.rva(site_off)
    cardid_rva = pe.rva(cardid_off)

    if site_patched:
        # 已经打过补丁：从 jmp 目标找回两个跳板
        cave1_rva = site_rva + 5 + struct.unpack_from('<i', raw, site_off + 1)[0]
        cave1_off = pe.off(cave1_rva)
        if not _looks_like_home1(raw, cave1_off):
            raise HotfixError('主页插画语音的跳板内容对不上（游戏可能更新了）')
        cave2_rva = cave1_rva + 12 + 5 + struct.unpack_from('<i', raw, cave1_off + 12 + 1)[0]
        cave2_off = pe.off(cave2_rva)
        if not _looks_like_home2(raw, cave2_off):
            raise HotfixError('主页插画语音的跳板内容对不上（游戏可能更新了）')
    else:
        # 没打过补丁：按文件顺序分配 int3 空洞。
        # 卡面异画（③）用「第一个空闲空洞」；如果这次同时也要打卡面补丁，就先让出第一个，
        # 免得两组补丁撞在同一个空洞里。
        try:
            premium_off = _locate_premium(raw)
            card_state = 'patched' if raw[premium_off:premium_off + 1] == b'\xe9' else 'orig'
        except HotfixError:
            card_state = 'unknown'          # 卡面补丁这一版认不出来，不会占空洞
        if card_state == 'orig':
            cands = _find_caves(raw, pe, 3)
            cave1_off, cave2_off = cands[1], cands[2]
        else:
            cave1_off, cave2_off = _find_caves(raw, pe, 2)
        cave1_rva, cave2_rva = pe.rva(cave1_off), pe.rva(cave2_off)

    pts = []
    # 原来是 mov eax,[rbp+0x18] + lea rdx,[rsp+0x30]：改成 jmp 跳板①
    _add(pts, raw, '主页插画语音①', site_off, HOME_ORIG, _jmp8(site_rva, cave1_rva))
    # 跳板①：取 ID → 过映射 → 写回 box 参数 → 跳跳板②
    _add(pts, raw, '主页插画语音②跳板', cave1_off, b'\xcc' * HOME_CAVE1,
         _patch_home_cave1(cave1_rva, cardid_rva, cave2_rva))
    # 跳板②：lea rdx,[rsp+0x30] → 跳回原代码
    _add(pts, raw, '主页插画语音③跳板', cave2_off, b'\xcc' * HOME_CAVE2,
         _patch_home_cave2(cave2_rva, site_rva + HOME_SITE))
    return pts


# ---------------------------------------------------------------- 对外接口
def copies(data_dir):
    """要改的文件：GameAssembly.dll（data_dir 是 …_Data，DLL 在它上一级）。"""
    root = os.path.dirname(os.path.normpath(data_dir))
    p = os.path.join(root, DLL)
    try:
        return [p] if gamefs.FS.isfile(p) else []
    except OSError:
        return []


def _group_state(raw, pts):
    """一组补丁点现在的状态：patched / orig / partial / unknown（附原因）。"""
    out = []
    for pt in pts:
        cur = raw[pt['off']:pt['off'] + len(pt['new'])]
        if cur == pt['new']:
            done = True
        elif cur == pt['orig'] or (pt.get('legacy') and cur == pt['legacy']):
            done = False
        else:
            return 'unknown', '「%s」现在的字节对不上（游戏可能更新了）' % pt['name'], out
        out.append((pt['off'], pt['orig'], pt['new'], done))
    state = 'patched' if all(d for *_, d in out) else (
        'orig' if not any(d for *_, d in out) else 'partial')
    return state, '', out


def _analyze(raw):
    card, card_why, home, home_why = _points(raw)
    c_state, c_why, c_pts = _group_state(raw, card) if card else ('unknown', card_why, [])
    h_state, h_why, h_pts = _group_state(raw, home) if home else ('unknown', home_why, [])
    return {'state': c_state, 'why': c_why,
            'points': [(o, a, b) for o, a, b, _ in c_pts],
            'home': h_state, 'home_point': (h_pts[0][0] if h_pts else None),
            'home_points': [(o, a, b) for o, a, b, _ in h_pts],
            'home_why': h_why}


def status(data_dir):
    out = []
    for p in copies(data_dir):
        try:
            info = _analyze(gamefs.FS.read(p))
        except OSError as ex:
            info = {'state': 'unknown', 'why': str(ex), 'points': [],
                    'home': 'unknown', 'home_point': None,
                    'home_points': [], 'home_why': str(ex)}
        out.append({'path': p, **info})
    return out


def _write_at(path, edits):
    raw = bytearray(gamefs.FS.read(path))
    for off, data in edits:
        raw[off:off + len(data)] = data
    gamefs.FS.write_atomic(path, bytes(raw))


def _game_running(data_dir):
    """游戏是否在运行。运行时 GameAssembly.dll 被映射成模块，写这份文件会失败，
    所以替换前先给出明确提示（和 fps_intl 用同一个判断）。"""
    try:
        from .fps import game_running
        return game_running(os.path.dirname(os.path.normpath(data_dir)))
    except Exception:
        return False


def apply(data_dir, card=True, home=False, frame_gold=False, foil_scenes=()):
    """给 GameAssembly.dll 打异画/主页语音补丁（已打过的不动）。

    返回 (记录 {路径: [...]}, 认不出的 [(路径, 原因)], 跳过的 [])——和国服 hotfix.apply 一样三个值
    （2026-12-04 之前只返回两个，国际服用了卡面异画/主页语音时「一键替换」直接报错中断）。
    暗金卡框的战场修复和普卡显示为闪卡国际服还没有对应补丁，core 那边已经不让它们生效，这里忽略。"""
    rec, bad = {}, []
    sts = status(data_dir)
    if sts and (card or home) and _game_running(data_dir):
        raise HotfixError('游戏正在运行，请先完全退出游戏再替换'
                          '（卡面异画和主页语音的补丁要改游戏的主程序文件，运行中改不了）')
    for st in sts:
        p = st['path']
        todo = []
        if card:
            if st['state'] == 'unknown':
                bad.append((p, st.get('why', '')))
            elif st['state'] != 'patched':
                todo += st['points']
        if home:
            if st['home'] == 'unknown':
                bad.append((p, st.get('home_why') or '主页插画语音的补丁点认不出来'))
            elif st['home'] != 'patched':
                todo += st.get('home_points') or []
        if not todo:
            continue
        _write_at(p, [(off, new) for off, orig, new in todo])
        rec[p] = [{'off': off, 'orig': orig.hex(), 'new': new.hex()}
                  for off, orig, new in todo]
    return rec, bad, []


def _upgrade_rec(rec):
    """旧记录里 ③ 的 new 是旧写法；如果文件已经被原地升级成新写法（upgrade），按新写法的字节还原。"""
    out = {}
    for p, items in (rec or {}).items():
        try:
            raw = gamefs.FS.read(p)
        except OSError:
            out[p] = items
            continue
        fixed = []
        for r in items if isinstance(items, list) else [items]:
            r = dict(r) if isinstance(r, dict) else r
            if isinstance(r, dict) and 'off' in r:
                new = bytes.fromhex(r['new'])
                cur = raw[r['off']:r['off'] + len(new)]
                if cur != new:
                    if len(new) == 7 and new[0] == 0xE9 and new[5:] == b'\x90\x90' and cur == new[:6] + b'\x8b':
                        r['new'] = cur.hex()
                    elif len(new) == CAVE_FILL and _looks_like_cave(new, 0, legacy=True):
                        up = new[:10] + b'\x8b\xc8\xe9' + struct.pack('<i', struct.unpack_from('<i', new, 13)[0] - 6)
                        if cur == up:
                            r['new'] = cur.hex()
            fixed.append(r)
        out[p] = fixed
    return out


def upgrade(data_dir):
    """把旧版工具打的 ③（跳过了卡号为 0 的检查，对战里一匹配到人就报错退回主页）原地改成新写法。
    只改两处：入口第 7 个字节 90 -> 8b；跳板 mov ebx,eax -> mov ecx,eax、跳回地址 +12 -> +6。返回改过的文件。"""
    done = []
    if _game_running(data_dir):
        return done
    for p in copies(data_dir):
        try:
            raw = gamefs.FS.read(p)
            pe = _Pe(raw)
            off = _locate_premium(raw)
        except (OSError, HotfixError):
            continue
        if raw[off:off + 1] != b'\xe9' or raw[off + 5:off + 7] != b'\x90\x90':
            continue
        cave_rva = pe.rva(off) + 5 + struct.unpack_from('<i', raw, off + 1)[0]
        try:
            cave_off = pe.off(cave_rva)
        except HotfixError:
            continue
        if not _looks_like_cave(raw, cave_off, legacy=True):
            continue
        rel = struct.unpack_from('<i', raw, cave_off + 13)[0]
        if cave_rva + 17 + rel != pe.rva(off) + 12:
            continue
        _write_at(p, [(off + 6, b'\x8b'),
                      (cave_off + 10, b'\x8b\xc8\xe9' + struct.pack('<i', rel - 6))])
        done.append(p)
    return done


def revert(rec):
    """按记录还原（和 hotfix.revert 一样；旧记录对上原地升级过的字节也能还原）。"""
    from .hotfix import revert as _revert
    return _revert(_upgrade_rec(rec))


def version(data_dir):
    """给界面看的一行版本信息。"""
    for p in copies(data_dir):
        try:
            with open(p, 'rb') as fp:
                head = fp.read(8 << 20)
            return '%s %s' % (DLL, hashlib.sha1(head).hexdigest()[:16])
        except OSError:
            pass
    return ''
