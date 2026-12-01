"""影之诗WB 120 帧补丁的核心逻辑（不依赖第三方库）。换皮工具的「120 帧」开关和独立的帧率工具（svwb_fps）共用。

游戏逻辑代码（Application / View 等）是 HybridCLR 热更新程序集，每次启动从
  <游戏目录>/<xxx_Data>/StreamingAssets/Hotfix/Release/<名字>.bytes
读取（文件前 10 字节异或 0x5A），加载时没有校验。原版帧率只有两档：
  Application: OptionDefine.GetNumeric(index) -> index == 1 ? 30 : 60
  View: OtherMenuSettingQuality / OtherMenuSettingSound 的 _framerateList = {"60", "30"}
补丁把两档改成 120 / 60：
  - GetNumeric 里 30 -> 60、60 -> 120（原地改 2 个字节）
  - 两个设置菜单的文字 "60" -> "120"、"30" -> "60"。View 里原本没有 "120" 这个字符串，
    所以把整块元数据复制到最后一个节末尾，在 #US 堆最后追加 "120"，再让 CLI 头指向新位置。
恢复原版：优先用备份；没有备份时把上面的改动反着改回去。

手机版降发热（2026-11-30，有人反馈开 120 帧后手机很快发烫）：网易的画质管理器
NetEase.GameMain.QualitySettingManager.SetScreenResolution 按游戏设置里的「相机分辨率」设渲染分辨率：
50% → 596、70% → 715、80% → 894、100% → IsActiveUltraResolution() ? 0（手机原生分辨率）: 894。
IsActiveUltraResolution 写死返回 true，所以 100% 档在 2K 屏旗舰机上是按原生分辨率画，再乘 120 帧，GPU 负担翻好几倍。
手机版开 120 帧时把它改成返回 false（1 个字节 17 2A → 16 2A）：100% 档封顶 894（和 80% 档一样），
帧率仍是全程 120。关掉 120 帧时一起改回。电脑版不改（电脑版不走这套手机分辨率逻辑）。
"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import struct
import time

try:
    from . import gamefs        # 游戏目录的读写（手机版走 Shizuku）
except ImportError:             # 被当成单独脚本加载时
    import gamefs

KEY = 0x5A
NKEY = 10
TARGETS = ('Application', 'View')
DATA_DIR = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'SVWBSkinSwap', 'fps120')

GETNUM_ORIG = bytes.fromhex('02173303' '1f1e2a' '1f3c2a')     # index==1 ? 30 : 60
GETNUM_NEW = bytes.fromhex('02173303' '1f3c2a' '1f782a')      # index==1 ? 60 : 120

MENUS = ('OtherMenuSettingQuality', 'OtherMenuSettingSound')

ULTRA = ('NetEase.GameMain', 'QualitySettingManager', 'IsActiveUltraResolution')
ULTRA_NATIVE = bytes.fromhex('172a')      # 原版：return true（100% 档用手机原生分辨率）
ULTRA_CAPPED = bytes.fromhex('162a')      # 改后：return false（100% 档封顶 894）


class PatchError(Exception):
    pass


def sha1(b):
    return hashlib.sha1(b).hexdigest()


def xor_head(b):
    b = bytearray(b)
    for i in range(min(NKEY, len(b))):
        b[i] ^= KEY
    return b


def align(v, a):
    return (v + a - 1) // a * a


# ------------------------------------------------------------------ 最小的 PE/.NET 元数据读取
class Image:
    """只读出补丁要用的部分：节表、CLI 头、元数据流、TypeDef/Field/MethodDef 三张表。"""

    def __init__(self, plain):
        self.raw = bytearray(plain)
        r = self.raw
        if r[:2] != b'MZ':
            raise PatchError('文件头不对（不是程序集）')
        pe = struct.unpack_from('<I', r, 0x3C)[0]
        if r[pe:pe + 4] != b'PE\0\0':
            raise PatchError('PE 头不对')
        nsec = struct.unpack_from('<H', r, pe + 6)[0]
        opt_size = struct.unpack_from('<H', r, pe + 20)[0]
        self.opt = pe + 24
        magic = struct.unpack_from('<H', r, self.opt)[0]
        dd = self.opt + (96 if magic == 0x10B else 112)
        self.sect_align, self.file_align = struct.unpack_from('<II', r, self.opt + 32)
        self.sections = []
        so = self.opt + opt_size
        for i in range(nsec):
            h = so + 40 * i
            vsz, va, rsz, rptr = struct.unpack_from('<IIII', r, h + 8)
            self.sections.append({'hdr': h, 'vsz': vsz, 'va': va, 'rsz': rsz, 'rptr': rptr})
        cli_rva = struct.unpack_from('<I', r, dd + 14 * 8)[0]
        if not cli_rva:
            raise PatchError('不是 .NET 程序集')
        self.cli = self.off(cli_rva)
        md_rva, self.md_size = struct.unpack_from('<II', r, self.cli + 8)
        self.md = self.off(md_rva)
        self._streams()
        self._tables()

    def off(self, rva):
        for s in self.sections:
            if s['va'] <= rva < s['va'] + max(s['vsz'], s['rsz']):
                return s['rptr'] + rva - s['va']
        raise PatchError('RVA %x 不在任何节里' % rva)

    def _streams(self):
        r, md = self.raw, self.md
        if r[md:md + 4] != b'BSJB':
            raise PatchError('元数据签名不对')
        vlen = struct.unpack_from('<I', r, md + 12)[0]
        p = md + 16 + vlen + 2
        n = struct.unpack_from('<H', r, p)[0]
        p += 2
        self.streams = {}
        for _ in range(n):
            o, size = struct.unpack_from('<II', r, p)
            e = r.index(b'\0', p + 8)
            name = r[p + 8:e].decode()
            self.streams[name] = {'hdr': p, 'off': o, 'size': size}
            p = align(e + 1, 4)
        for k in ('#~', '#Strings', '#US'):
            if k not in self.streams:
                raise PatchError('缺少元数据流 ' + k)

    def string(self, idx):
        base = self.md + self.streams['#Strings']['off']
        e = self.raw.index(b'\0', base + idx)
        return self.raw[base + idx:e].decode('utf-8', 'replace')

    def _tables(self):
        r = self.raw
        t = self.md + self.streams['#~']['off']
        heap = r[t + 6]
        valid = struct.unpack_from('<Q', r, t + 8)[0]
        rows = [0] * 64
        p = t + 24
        for i in range(64):
            if valid >> i & 1:
                rows[i] = struct.unpack_from('<I', r, p)[0]
                p += 4
        if heap & 0x40:      # 额外数据（极少见）
            p += 4
        self.rows = rows
        sidx = 4 if heap & 1 else 2
        gidx = 4 if heap & 2 else 2
        bidx = 4 if heap & 4 else 2

        def simple(tb):
            return 2 if rows[tb] < 0x10000 else 4

        def coded(bits, tbs):
            return 2 if max(rows[x] for x in tbs) < (1 << (16 - bits)) else 4
        res_scope = coded(2, (0x00, 0x1A, 0x23, 0x01))
        tdor = coded(2, (0x02, 0x01, 0x1B))
        sizes = {
            0x00: 2 + sidx + 3 * gidx,                       # Module
            0x01: res_scope + 2 * sidx,                      # TypeRef
            0x02: 4 + 2 * sidx + tdor + simple(0x04) + simple(0x06),   # TypeDef
            0x03: simple(0x04),                              # FieldPtr
            0x04: 2 + sidx + bidx,                           # Field
            0x05: simple(0x06),                              # MethodPtr
            0x06: 4 + 2 + 2 + sidx + bidx + simple(0x08),    # MethodDef
        }
        if rows[0x03] or rows[0x05]:
            raise PatchError('元数据是未优化格式，不支持')
        start = {}
        for tb in range(7):
            start[tb] = p
            p += rows[tb] * sizes[tb]

        def rd(pos, n):
            return struct.unpack_from('<H' if n == 2 else '<I', r, pos)[0]
        self.types = []
        for i in range(rows[0x02]):
            q = start[0x02] + i * sizes[0x02] + 4
            name = rd(q, sidx); q += sidx
            ns = rd(q, sidx); q += sidx + tdor
            fl = rd(q, simple(0x04)); q += simple(0x04)
            ml = rd(q, simple(0x06))
            self.types.append((self.string(ns), self.string(name), fl, ml))
        self.method_rows = (start[0x06], sizes[0x06], sidx)
        self.field_rows = (start[0x04], sizes[0x04], sidx)

    def _type_index(self, ns, name):
        for i, (tns, tn, _, _) in enumerate(self.types):
            if tns == ns and tn == name:
                return i
        return None

    def _range(self, ti, col, total):
        lo = self.types[ti][col]
        hi = self.types[ti + 1][col] if ti + 1 < len(self.types) else total + 1
        return range(lo, hi)

    def method_rva(self, ns, tname, mname):
        ti = self._type_index(ns, tname)
        if ti is None:
            return []
        base, size, sidx = self.method_rows
        out = []
        for mi in self._range(ti, 3, self.rows[0x06]):
            q = base + (mi - 1) * size
            nm = struct.unpack_from('<H' if sidx == 2 else '<I', self.raw, q + 8)[0]
            if self.string(nm) == mname:
                out.append(struct.unpack_from('<I', self.raw, q)[0])
        return out

    def field_token(self, ns, tname, fname):
        ti = self._type_index(ns, tname)
        if ti is None:
            return None
        base, size, sidx = self.field_rows
        for fi in self._range(ti, 2, self.rows[0x04]):
            q = base + (fi - 1) * size
            nm = struct.unpack_from('<H' if sidx == 2 else '<I', self.raw, q + 2)[0]
            if self.string(nm) == fname:
                return 0x04000000 | fi
        return None

    def code(self, rva):
        """方法体 IL 的 (文件偏移, 长度)。"""
        o = self.off(rva)
        h = self.raw[o]
        if h & 3 == 2:
            return o + 1, h >> 2
        if h & 3 != 3:
            raise PatchError('方法头格式不认识')
        hs = (struct.unpack_from('<H', self.raw, o)[0] >> 12) * 4
        return o + hs, struct.unpack_from('<I', self.raw, o + 4)[0]

    def method_code(self, ns, tname, mname):
        rvas = self.method_rva(ns, tname, mname)
        if len(rvas) != 1 or not rvas[0]:
            raise PatchError(f'找不到 {tname}.{mname}')
        return self.code(rvas[0])

    # #US 堆
    def _us(self):
        s = self.streams['#US']
        return self.md + s['off'], s['size']

    def user_string(self, tok):
        base, size = self._us()
        p = tok & 0xFFFFFF
        if not 0 < p < size:
            return None
        n, h = _blob_len(self.raw, base + p)
        return bytes(self.raw[base + p + h:base + p + h + n - 1]).decode('utf-16-le', 'replace') if n else ''

    def find_us(self, text):
        base, size = self._us()
        r = self.raw
        p = 1
        while p < size:
            n, h = _blob_len(r, base + p)
            if n and n - 1 == len(text) * 2 and bytes(r[base + p + h:base + p + h + n - 1]).decode('utf-16-le', 'replace') == text:
                return 0x70000000 | p
            p += h + n if n else 1
        return None


def _blob_len(r, p):
    b0 = r[p]
    if b0 & 0x80 == 0:
        return b0, 1
    if b0 & 0xC0 == 0x80:
        return ((b0 & 0x3F) << 8) | r[p + 1], 2
    return struct.unpack_from('>I', r, p)[0] & 0x1FFFFFFF, 4


def _us_entry(text):
    b = text.encode('utf-16-le')
    if len(b) + 1 >= 0x80:
        raise PatchError('字符串太长')
    special = any(ord(c) > 0x7E or 0x01 <= ord(c) <= 0x08 or 0x0E <= ord(c) <= 0x1F or c in "'-" for c in text)
    return bytes([len(b) + 1]) + b + bytes([1 if special else 0])


def append_user_string(img, text):
    """把元数据整块搬到最后一个节的末尾，在 #US 堆最后追加 text。返回 (新 Image, 新 token)。"""
    r = img.raw
    md = bytearray(r[img.md:img.md + img.md_size])
    us = img.streams['#US']
    if us['size'] % 4:
        raise PatchError('#US 堆大小没有对齐')
    entry = _us_entry(text)
    entry += b'\0' * (align(len(entry), 4) - len(entry))
    ins = us['off'] + us['size']
    new_md = md[:ins] + entry + md[ins:]
    for s in img.streams.values():
        h = s['hdr'] - img.md
        if s is us:
            struct.pack_into('<I', new_md, h + 4, s['size'] + len(entry))
        elif s['off'] >= ins:
            struct.pack_into('<I', new_md, h, s['off'] + len(entry))
    tok = 0x70000000 | us['size']

    last = img.sections[-1]
    pe_end = last['rptr'] + last['rsz']
    if pe_end > len(r) or len(r) - pe_end > 4096:
        raise PatchError('文件结构不认识')
    # 下载来的热更新文件末尾带一段构建戳（NT_BUILD_STAMP:…），原样挪到新文件末尾
    trailer = bytes(r[pe_end:])
    start = align(last['vsz'], 16)
    if start > last['rsz']:
        raise PatchError('最后一个节格式不认识')
    vsz = start + len(new_md)
    rsz = align(vsz, img.file_align)
    out = bytearray(r[:last['rptr'] + start]) + new_md
    out += b'\0' * (last['rptr'] + rsz - len(out))
    out += trailer
    struct.pack_into('<I', out, last['hdr'] + 8, vsz)            # VirtualSize
    struct.pack_into('<I', out, last['hdr'] + 16, rsz)           # SizeOfRawData
    struct.pack_into('<I', out, img.opt + 56, align(last['va'] + vsz, img.sect_align))   # SizeOfImage
    struct.pack_into('<II', out, img.cli + 8, last['va'] + start, len(new_md))
    return Image(out), tok


# ------------------------------------------------------------------ 两个文件的补丁
def _menu_sites(img, tok_a, tok_b):
    """两个菜单里 `_framerateList = { A, B }` 的两个 ldstr token 位置；没找到返回 None。"""
    if not tok_a or not tok_b:
        return None
    sites = []
    for tname in MENUS:
        o, n = img.method_code('Wizard2.View', tname, '.ctor')
        fld = img.field_token('Wizard2.View', tname, '_framerateList')
        if not fld:
            raise PatchError(f'找不到 {tname}._framerateList')
        code = bytes(img.raw[o:o + n])
        pat = (b'\x72' + struct.pack('<I', tok_a) + b'\xa2\x25\x17\x72' + struct.pack('<I', tok_b)
               + b'\xa2\x7d' + struct.pack('<I', fld))
        k = code.find(pat)
        if k < 0 or code.find(pat, k + 1) >= 0:
            return None
        sites.append((o + k + 1, o + k + 9))
    return sites


def state_of(name, plain):
    """'120' / '60'（原版）/ 抛 PatchError（认不出来，游戏可能改了这部分逻辑）。"""
    img = Image(plain)
    if name == 'Application':
        o, n = img.method_code('Wizard2.Application', 'OptionDefine', 'GetNumeric')
        code = bytes(img.raw[o:o + n])
        if code == GETNUM_NEW:
            return '120'
        if code == GETNUM_ORIG:
            return '60'
        raise PatchError('Application：帧率代码和预期不一样（%s）' % code.hex())
    t60, t30, t120 = img.find_us('60'), img.find_us('30'), img.find_us('120')
    if _menu_sites(img, t120, t60):
        return '120'
    if _menu_sites(img, t60, t30):
        return '60'
    raise PatchError('View：帧率菜单和预期不一样')


def to_120(name, plain):
    img = Image(plain)
    if name == 'Application':
        o, n = img.method_code('Wizard2.Application', 'OptionDefine', 'GetNumeric')
        if bytes(img.raw[o:o + n]) != GETNUM_ORIG:
            raise PatchError('Application：帧率代码和预期不一样')
        img.raw[o:o + n] = GETNUM_NEW
        return bytes(img.raw)
    t60, t30 = img.find_us('60'), img.find_us('30')
    if not _menu_sites(img, t60, t30):
        raise PatchError('View：帧率菜单和预期不一样')
    t120 = img.find_us('120')
    if not t120:
        img, t120 = append_user_string(img, '120')
    for a, b in _menu_sites(img, t60, t30):
        struct.pack_into('<I', img.raw, a, t120)
        struct.pack_into('<I', img.raw, b, t60)
    return bytes(img.raw)


def to_60(name, plain):
    """没有备份时用：把补丁反着改回去（View 搬过的元数据留着，不影响）。"""
    img = Image(plain)
    if name == 'Application':
        o, n = img.method_code('Wizard2.Application', 'OptionDefine', 'GetNumeric')
        if bytes(img.raw[o:o + n]) != GETNUM_NEW:
            raise PatchError('Application：不是 120 帧补丁后的样子')
        img.raw[o:o + n] = GETNUM_ORIG
        return bytes(img.raw)
    t60, t30, t120 = img.find_us('60'), img.find_us('30'), img.find_us('120')
    sites = _menu_sites(img, t120, t60)
    if not sites or not t30:
        raise PatchError('View：不是 120 帧补丁后的样子')
    for a, b in sites:
        struct.pack_into('<I', img.raw, a, t60)
        struct.pack_into('<I', img.raw, b, t30)
    return bytes(img.raw)



def ultra_state(plain):
    """手机分辨率上限：'native'（原版，100% 档用原生分辨率）/ 'capped'（已封顶）/ None（认不出）。"""
    try:
        img = Image(plain)
        o, n = img.method_code(*ULTRA)
    except PatchError:
        return None
    code = bytes(img.raw[o:o + n])
    return 'native' if code == ULTRA_NATIVE else 'capped' if code == ULTRA_CAPPED else None


def set_ultra(plain, capped):
    """把 IsActiveUltraResolution 改成封顶 / 原版；认不出就原样返回。"""
    st = ultra_state(plain)
    if st is None or st == ('capped' if capped else 'native'):
        return bytes(plain)
    img = Image(plain)
    o, n = img.method_code(*ULTRA)
    img.raw[o:o + n] = ULTRA_CAPPED if capped else ULTRA_NATIVE
    return bytes(img.raw)


def _is_phone_copy(c):
    return 'apk_version' in c


# ------------------------------------------------------------------ 游戏目录与热更新副本
ANDROID_REL = os.path.join('Hotfix', 'Android', 'Release')


def is_android(game_dir):
    """手机版：game_dir 是 Android/data/com.netease.yzs/files，代码副本在它下面的 Hotfix/Android/Release。"""
    return bool(game_dir) and gamefs.FS.isfile(os.path.join(game_dir, ANDROID_REL, 'Application.bytes'))


def data_dir(game_dir):
    if is_android(game_dir):
        return game_dir
    if not game_dir or not os.path.isdir(game_dir):
        raise PatchError('游戏目录不存在')
    for name in sorted(os.listdir(game_dir)):
        p = os.path.join(game_dir, name)
        if name.endswith('_Data') and os.path.isfile(os.path.join(p, 'StreamingAssets', 'Hotfix', 'Release', 'Application.bytes')):
            return p
    raise PatchError('这个目录里找不到游戏的热更新文件（…_Data/StreamingAssets/Hotfix/Release）')


def hotfix_dir(game_dir):
    if is_android(game_dir):
        return os.path.join(game_dir, ANDROID_REL)
    return os.path.join(data_dir(game_dir), 'StreamingAssets', 'Hotfix', 'Release')


ANDROID_VER = 'version_android.txt'


def _android_pkg(game_dir):
    m = re.search(r'/Android/data/([^/\\]+)', str(game_dir).replace('\\', '/'))
    return m.group(1) if m else None


def apk_hotfix_version(game_dir):
    """手机版：游戏安装包（APK）里自带的热更新代码版本（assets/Hotfix/Release/version_android.txt）。读不到返回 None。"""
    pkg = _android_pkg(game_dir)
    if not pkg:
        return None
    try:
        import zipfile
        from java import jclass
        app = jclass('com.chaquo.python.Python').getPlatform().getApplication()
        src = str(app.getPackageManager().getApplicationInfo(pkg, 0).sourceDir)
        with zipfile.ZipFile(src) as z:
            txt = z.read('assets/Hotfix/Release/' + ANDROID_VER).decode('utf-8-sig').strip()
        return tuple(int(x) for x in txt.split('.'))
    except Exception:
        return None


def _bumped(v):
    """版本号最后一位加一（11.10.10.6 → 11.10.10.7）：不管游戏是逐段比较还是去掉点当整数比，都比原来大，
    又不会大过官方再下一次更新太多（加一段如 11.10.10.6.1 在整数比较下会大过以后所有更新，挡住游戏下载新代码）。"""
    return v[:-1] + (v[-1] + 1,)


def _version(path, name='version_windows.txt'):
    try:
        txt = gamefs.FS.read(os.path.join(path, name)).decode('utf-8-sig').strip()
        return tuple(int(x) for x in txt.split('.'))
    except Exception:
        return ()


def hotfix_copies(game_dir):
    """游戏所有热更新代码副本。
    base：安装包自带的 StreamingAssets/Hotfix/Release；
    patch：游戏下载热更新后拷出来的 …/Hotfix/Windows/Release（现在在 StreamingAssets 下，老版本在 LocalLow 下）。
    游戏启动时：补丁目录版本号比 base 新就加载补丁目录，否则加载 base。active 标出实际加载的那份。"""
    if is_android(game_dir):
        # 安装包里自带的那份在 APK 里改不了；游戏下载的热更新放在这里。
        # 游戏启动时比较两边的版本号（HasNewHotfixPatch）：这里的比安装包自带的新才加载这里，
        # 一样新就加载安装包里的（2026-11-30 朋友手机日志：patchNum == localNum → LoadFromStreamingAssets）。
        p = os.path.join(game_dir, ANDROID_REL)
        v = _version(p, ANDROID_VER)
        apk = apk_hotfix_version(game_dir)
        return [{'path': os.path.normpath(p), 'kind': 'patch', 'version': v, 'apk_version': apk,
                 'active': True, 'shadowed': bool(apk) and v <= apk}]
    data = data_dir(game_dir)
    cands = [('base', os.path.join(data, 'StreamingAssets', 'Hotfix', 'Release')),
             ('patch', os.path.join(data, 'StreamingAssets', 'Hotfix', 'Windows', 'Release'))]
    try:
        company, product = [x.strip() for x in open(os.path.join(data, 'app.info'), encoding='utf-8').read().split('\n')[:2]]
        if company and product:
            cands.append(('patch', os.path.join(os.path.expanduser('~'), 'AppData', 'LocalLow', company, product,
                                                'Hotfix', 'Windows', 'Release')))
    except Exception:
        pass
    out = []
    for kind, p in cands:
        if all(gamefs.FS.isfile(os.path.join(p, n + '.bytes')) for n in TARGETS):
            out.append({'path': os.path.normpath(p), 'kind': kind, 'version': _version(p)})
    base_v = out[0]['version']
    newer = [c for c in out if c['kind'] == 'patch' and c['version'] > base_v]
    active = max(newer, key=lambda c: c['version']) if newer else out[0]
    for c in out:
        c['active'] = c is active
    return out


def ver_str(v):
    return '.'.join(map(str, v)) if v else '?'


def guess_game_dirs():
    """换皮工具的配置 → 常见位置。"""
    out = []
    cfg = os.path.join(os.path.dirname(DATA_DIR), 'config.json')
    try:
        g = json.load(open(cfg, encoding='utf-8')).get('game_dir')
        if g:
            out.append(os.path.normpath(g))
    except Exception:
        pass
    for drv in 'CDEFGHIJ':
        for sub in ('Shadowverse', r'Games\Shadowverse', r'Program Files\Shadowverse', 'ShadowverseWB',
                    r'MuMu\Shadowverse', r'Netease\Shadowverse'):
            out.append(f'{drv}:\\{sub}')
    seen, res = set(), []
    for g in out:
        k = g.lower()
        if k in seen:
            continue
        seen.add(k)
        try:
            data_dir(g)
            res.append(g)
        except Exception:
            pass
    return res


def game_running(game_dir):
    """游戏是否在运行（运行时改文件要下次启动才生效）。
    游戏运行时 GameAssembly.dll 被映射成模块，这时以读写方式打开会报“文件被占用”（WinError 32）；
    只是打开不写入，不会改动文件。不看进程名：本工具和换皮工具的名字里也有“影之诗”。"""
    path = os.path.join(game_dir or '', 'GameAssembly.dll')
    if not os.path.isfile(path):
        return False
    try:
        # Python 自带的 open 拿不到 Windows 错误码（被占用和没权限都报 PermissionError），所以直接调 CreateFileW
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        # GENERIC_WRITE，允许别人读/写/删，OPEN_EXISTING（只打开已有文件，不截断、不写入）
        h = k32.CreateFileW(path, 0x40000000, 0x7, None, 3, 0x80, None)
        if h == wintypes.HANDLE(-1).value:
            return ctypes.get_last_error() == 32      # ERROR_SHARING_VIOLATION
        k32.CloseHandle(h)
        return False
    except Exception:
        return False




# ------------------------------------------------------------------ 对外接口
def _manifest_path():
    return os.path.join(DATA_DIR, 'manifest.json')


def _load_manifest():
    try:
        return json.load(open(_manifest_path(), encoding='utf-8'))
    except Exception:
        return {}


def _save_manifest(m):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = _manifest_path() + '.tmp'
    json.dump(m, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    os.replace(tmp, _manifest_path())


def _read(path):
    """读游戏里的代码文件。"""
    return gamefs.FS.read(path)


def _read_local(path):
    """读本工具自己的备份。"""
    with open(path, 'rb') as fp:
        return fp.read()


def _copy_state(c):
    """一份副本里两个文件的状态：'120' / '60' / 'mixed' / 'unknown'。"""
    states, err = {}, ''
    for n in TARGETS:
        try:
            states[n] = state_of(n, bytes(xor_head(_read(os.path.join(c['path'], n + '.bytes')))))
        except Exception as e:
            states[n] = 'unknown'
            err = str(e)
    vals = set(states.values())
    st = vals.pop() if len(vals) == 1 else ('unknown' if 'unknown' in vals else 'mixed')
    return st, states, err


def status(game_dir):
    """{'state': 游戏实际加载的那份的状态, 'version': 它的版本, 'copies': [...], 'can_on', 'can_off', 'error'}"""
    copies = hotfix_copies(game_dir)
    for c in copies:
        c['state'], c['files'], c['error'] = _copy_state(c)
    for c in copies:
        if _is_phone_copy(c):
            try:
                c['ultra'] = ultra_state(bytes(xor_head(_read(os.path.join(c['path'], 'Application.bytes')))))
            except Exception:
                c['ultra'] = None
    act = next(c for c in copies if c['active'])
    # 手机版：热更新版本不比安装包新时，游戏加载的是安装包里自带的原版代码，这里的补丁不生效
    state = '60' if act.get('shadowed') and act['state'] != 'unknown' else act['state']
    return {
        'state': state, 'version': ver_str(act['version']), 'error': act['error'],
        'copies': copies,
        'can_on': act['state'] != 'unknown' and (bool(act.get('shadowed'))
                                                 or any(c['state'] in ('60', 'mixed') for c in copies)),
        'can_off': any(c['state'] in ('120', 'mixed') for c in copies) or _android_bump_record(copies) is not None,
        'phone': any(_is_phone_copy(c) for c in copies),
        # 手机版开着 120 帧、但分辨率上限还没封顶（旧版工具开的）：自动补上
        'need_cap': any(_is_phone_copy(c) and c['state'] == '120' and c.get('ultra') == 'native' for c in copies),
    }


def _android_bump_record(copies):
    """手机版：工具改过的热更新版本号记录（{'path', 'orig', 'new'}），没有返回 None。"""
    for c in copies:
        if 'apk_version' in c:
            rec = _load_manifest().get(os.path.join(c['path'], ANDROID_VER))
            if isinstance(rec, dict) and 'orig_text' in rec:
                return rec
    return None


def _android_bump(c, log):
    """手机版开启 120 帧：热更新版本不比安装包新，就把版本号最后一位加一，让游戏加载这里打过补丁的代码。"""
    if 'apk_version' not in c:
        return False
    path = os.path.join(c['path'], ANDROID_VER)
    v, apk = c['version'], c['apk_version']
    if apk and v > apk:
        return False                                   # 本来就比安装包新，游戏会加载这里
    if not v:
        raise PatchError(f'读不出热更新的版本号（{ANDROID_VER}）')
    old = gamefs.FS.read(path)
    new_v = _bumped(max(v, apk or v))
    new = '.'.join(str(x) for x in new_v).encode()
    if old.endswith(b'\n'):
        new += b'\n'
    _write(path, new)
    man = _load_manifest()
    man[path] = {'orig_text': old.decode('utf-8', 'replace'), 'new_text': new.decode(), 'time': time.strftime('%Y-%m-%d %H:%M:%S')}
    _save_manifest(man)
    log(f'[热更新 {ver_str(v)}] 版本号改成 {ver_str(new_v)}（安装包自带 {ver_str(apk) if apk else "读不到"}），'
        f'游戏才会加载打过补丁的这份代码')
    return True


def _android_unbump(copies, log):
    """手机版关闭 120 帧：版本号还是工具改的那个，就改回原来的。"""
    rec = _android_bump_record(copies)
    if not rec:
        return False
    c = next(c for c in copies if 'apk_version' in c)
    path = os.path.join(c['path'], ANDROID_VER)
    man = _load_manifest()
    cur = gamefs.FS.read(path).decode('utf-8', 'replace')
    if cur == rec.get('new_text'):
        _write(path, rec['orig_text'].encode())
        log(f'[热更新] 版本号改回 {rec["orig_text"].strip()}')
    man.pop(path, None)                                # 游戏已经更新过版本号就不动它，只清掉记录
    _save_manifest(man)
    return True


def _write(path, data):
    gamefs.FS.write_atomic(path, data)


def _label(c):
    return ('游戏自带' if c['kind'] == 'base' else '热更新') + ' ' + ver_str(c['version'])


def enable_120(game_dir, log=print):
    copies = hotfix_copies(game_dir)
    man = _load_manifest()
    plan = []
    for c in copies:
        for n in TARGETS:
            path = os.path.join(c['path'], n + '.bytes')
            enc = _read(path)
            plain = bytes(xor_head(enc))
            try:
                st = state_of(n, plain)
            except PatchError as e:
                if c['active']:
                    raise
                log(f'[{_label(c)}] {n}：认不出来，跳过（游戏没在用这份）')
                continue
            cap = n == 'Application' and _is_phone_copy(c)
            if st == '120':
                if cap and ultra_state(plain) == 'native':
                    # 已经是 120 帧，只差手机分辨率上限（旧版工具开的）
                    plan.append((c, n, path, enc, bytes(xor_head(set_ultra(plain, True))), 'cap'))
                continue
            new_plain = to_120(n, plain)
            if cap:
                new_plain = set_ultra(new_plain, True)
            if state_of(n, new_plain) != '120':
                raise PatchError(f'{n}：补丁结果校验没通过，没有改动任何文件')
            plan.append((c, n, path, enc, bytes(xor_head(new_plain)), 'full'))
    os.makedirs(DATA_DIR, exist_ok=True)
    for c, n, path, enc, new_enc, kind in plan:          # 全部算好、校验通过之后才写
        if kind == 'cap':
            _write(path, new_enc)
            info = man.get(path)
            if info and info.get('new_sha1') == sha1(enc):
                info['new_sha1'] = sha1(new_enc)          # 备份仍是开 120 帧之前的原版，还原时照样用
                _save_manifest(man)
            log(f'[{_label(c)}] {n}：手机分辨率上限改成 894（降低发热，帧率不变）')
            continue
        bak = os.path.join(DATA_DIR, f'{n}.{sha1(enc)[:12]}.bytes')
        if not os.path.exists(bak):
            gamefs.FS.copy_out(path, bak)
        _write(path, new_enc)
        man[path] = {'orig_sha1': sha1(enc), 'new_sha1': sha1(new_enc), 'backup': bak,
                     'time': time.strftime('%Y-%m-%d %H:%M:%S')}
        _save_manifest(man)
        log(f'[{_label(c)}] {n}：已改成 120 帧' + ('（手机分辨率上限 894，降低发热）'
                                                 if n == 'Application' and _is_phone_copy(c) else ''))
    only_cap = bool(plan) and all(x[5] == 'cap' for x in plan)     # 只补手机分辨率上限：帧率补丁和版本号都已经是好的
    bumped = False if only_cap else any(_android_bump(c, log) for c in copies)
    if not plan and not bumped:
        log('所有副本都已经是 120 帧')
    return len(plan) + bumped


def restore_60(game_dir, log=print):
    copies = hotfix_copies(game_dir)
    man = _load_manifest()
    changed = 0
    for c in copies:
        for n in TARGETS:
            path = os.path.join(c['path'], n + '.bytes')
            enc = _read(path)
            plain = bytes(xor_head(enc))
            try:
                st = state_of(n, plain)
            except PatchError:
                log(f'[{_label(c)}] {n}：认不出来，跳过')
                continue
            phone_app = n == 'Application' and _is_phone_copy(c)
            if st == '60':
                if phone_app and ultra_state(plain) == 'capped':
                    _write(path, bytes(xor_head(set_ultra(plain, False))))
                    log(f'[{_label(c)}] {n}：手机分辨率上限改回原版')
                    changed += 1
                continue
            info = man.get(path) or (man.get(n) if c['kind'] == 'base' else None) or {}
            bak = info.get('backup')
            if (info.get('new_sha1') == sha1(enc) and bak and os.path.exists(bak)
                    and sha1(_read_local(bak)) == info.get('orig_sha1')):
                _write(path, _read_local(bak))
                log(f'[{_label(c)}] {n}：已用备份还原成原版')
            else:
                new_plain = to_60(n, plain)
                if phone_app:
                    new_plain = set_ultra(new_plain, False)
                if state_of(n, new_plain) != '60':
                    raise PatchError(f'{n}：还原结果校验没通过')
                _write(path, bytes(xor_head(new_plain)))
                why = ('开启 120 帧后文件又被改过（比如卡面异画），只把帧率改回去，其它改动保留' if info
                       else '没有备份记录，按补丁反向改回')
                log(f'[{_label(c)}] {n}：已改回 60 帧（{why}）')
            changed += 1
    changed += _android_unbump(copies, log)
    if not changed:
        log('所有副本都已经是原版')
    return changed


def refresh_rate():
    """主显示器当前刷新率（Hz），取不到返回 0。"""
    class DEVMODEW(ctypes.Structure):
        _fields_ = [('dmDeviceName', ctypes.c_wchar * 32), ('dmSpecVersion', ctypes.c_ushort),
                    ('dmDriverVersion', ctypes.c_ushort), ('dmSize', ctypes.c_ushort),
                    ('dmDriverExtra', ctypes.c_ushort), ('dmFields', ctypes.c_ulong),
                    ('dmPositionX', ctypes.c_long), ('dmPositionY', ctypes.c_long),
                    ('dmDisplayOrientation', ctypes.c_ulong), ('dmDisplayFixedOutput', ctypes.c_ulong),
                    ('dmColor', ctypes.c_short), ('dmDuplex', ctypes.c_short), ('dmYResolution', ctypes.c_short),
                    ('dmTTOption', ctypes.c_short), ('dmCollate', ctypes.c_short),
                    ('dmFormName', ctypes.c_wchar * 32), ('dmLogPixels', ctypes.c_ushort),
                    ('dmBitsPerPel', ctypes.c_ulong), ('dmPelsWidth', ctypes.c_ulong),
                    ('dmPelsHeight', ctypes.c_ulong), ('dmDisplayFlags', ctypes.c_ulong),
                    ('dmDisplayFrequency', ctypes.c_ulong)]
    try:
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            return int(dm.dmDisplayFrequency)
    except Exception:
        pass
    return 0
