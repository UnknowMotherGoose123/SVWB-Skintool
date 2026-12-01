"""国际服（ShadowverseWB / Epic·Steam 版）的 120 帧补丁。

国际服没有国服那套 HybridCLR 热更新程序集（<xxx_Data>/StreamingAssets/Hotfix/Release/Application.bytes），
游戏逻辑编译进了安装目录里的 GameAssembly.dll（IL2CPP 原生代码），所以不能像 fps.py 那样改字节码，
要直接改原生机器码。

原版帧率的取值函数（OptionDefine.GetNumeric，IL2CPP 原生实现）是：
  0x009a9d10  83 f9 01        cmp ecx, 1
  0x009a9d13  b8 1e 00 00 00  mov eax, 0x1e        ; 选到第 2 档 -> 30
  0x009a9d18  ba 3c 00 00 00  mov edx, 0x3c        ; 否则     -> 60
  0x009a9d1d  0f 45 c2        cmovne eax, edx
  0x009a9d20  c3              ret
调用点 0xac9494 把这个返回值直接传给 Application.set_targetFrameRate。
把两个立即数改成 60 / 120（0x1e -> 0x3c、0x3c -> 0x78）就和国服 fps.py 的语义一致：
游戏设置里选「60」那一档实际跑 120，选「30」那一档跑 60。
（设置界面上的档位文字在加密的 IL2CPP 元数据里，这次不改，所以界面上仍显示 60 / 30。）

只改 GameAssembly.dll 里的这 2 个字节，不动签名以外的任何东西；恢复时写回原值。
补丁位置不写死：每次都在整个文件里按上面的字节特征现找，所以游戏更新后即使文件布局变了
（函数被搬到别的位置、RVA 变了）也能认出来；只有函数本身被改写才认不出（会明确报错，不乱改）。
"""
import hashlib
import json
import os
import struct
import time

try:
    from . import gamefs
except ImportError:                     # 被当成单独脚本加载时
    import gamefs

DATA_DIR = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'),
                        'SVWBSkinSwap', 'fps120')
MANIFEST = 'intl_fps.json'
DLL = 'GameAssembly.dll'

# cmp ecx,1 / mov eax,30 / mov edx,60 / cmovne eax,edx / ret
SIG_60 = bytes.fromhex('83f901' 'b81e000000' 'ba3c000000' '0f45c2c3')
# 打过补丁后的样子：60 / 120
SIG_120 = bytes.fromhex('83f901' 'b83c000000' 'ba78000000' '0f45c2c3')

ORIG_IMM = (0x1e, 0x3c)                 # 30, 60
NEW_IMM = (0x3c, 0x78)                  # 60, 120


class PatchError(Exception):
    pass


def _manifest_path():
    return os.path.join(DATA_DIR, MANIFEST)


def _load_manifest():
    try:
        with open(_manifest_path(), encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return {}


def _save_manifest(m):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = _manifest_path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fp:
        json.dump(m, fp, ensure_ascii=False, indent=1)
    os.replace(tmp, _manifest_path())


def dll_path(game_dir):
    return os.path.join(os.path.abspath(game_dir), DLL)


def available(game_dir):
    """这个目录是不是国际服那种「逻辑在 GameAssembly.dll 里」的安装（能认出补丁点就算）。"""
    p = dll_path(game_dir)
    if not os.path.isfile(p):
        return False
    try:
        return site_of(p) is not None
    except Exception:
        return False


def _read(path):
    with open(path, 'rb') as fp:
        return fp.read()


def find_site(data):
    """在（一小段）字节里找补丁点，返回 (状态, 文件偏移)：
    ('60', off) 原版；('120', off) 已打过补丁；认不出来返回 None。"""
    for state, sig in (('60', SIG_60), ('120', SIG_120)):
        off = data.find(sig)
        if off >= 0:
            return state, off
    return None


def _scan_file(path, sig, chunk=8 << 20):
    """分块扫整个文件找 sig，返回文件偏移（找不到 -1）。
    不写死「函数在文件前 64MB」——游戏更新后代码可能被搬到任何位置。"""
    overlap = len(sig) - 1
    with open(path, 'rb') as fp:
        base = 0
        tail = b''
        while True:
            buf = fp.read(chunk)
            if not buf:
                return -1
            data = tail + buf
            i = data.find(sig)
            if i >= 0:
                return base - len(tail) + i
            tail = data[-overlap:] if overlap else b''
            base += len(buf)


def site_of(path):
    """在文件里现找补丁点，返回 (状态, 文件偏移)；认不出来返回 None。"""
    for state, sig in (('60', SIG_60), ('120', SIG_120)):
        off = _scan_file(path, sig)
        if off >= 0:
            return state, off
    return None


def state_of(path):
    try:
        site = site_of(path)
    except Exception:
        return 'unknown'
    return site[0] if site else 'unknown'


def _sha1_head(path, limit=8 * 1024 * 1024):
    h = hashlib.sha1()
    with open(path, 'rb') as fp:
        h.update(fp.read(limit))
    return h.hexdigest()[:16]


def status(game_dir):
    """和 fps.status 返回同名字段，前端「120 帧」开关直接复用。"""
    p = dll_path(game_dir)
    if not os.path.isfile(p):
        return {'state': 'unknown', 'version': '', 'error': f'找不到 {DLL}（这不是电脑版的游戏目录？）',
                'can_on': False, 'can_off': False}
    try:
        st = state_of(p)
        ver = f'{DLL} {_sha1_head(p)}'
    except Exception as ex:
        return {'state': 'unknown', 'version': '', 'error': str(ex), 'can_on': False, 'can_off': False}
    if st == 'unknown':
        return {'state': 'unknown', 'version': ver,
                'error': '这一版 GameAssembly.dll 里认不出帧率函数（游戏更新过？），暂时开不了', 'can_on': False, 'can_off': False}
    return {'state': st, 'version': ver, 'error': '', 'can_on': st == '60', 'can_off': st == '120'}


def _write_imm(path, off, state):
    """原地写 2 个立即数（只写 2 字节，不动文件的其他部分）。"""
    old, new = (ORIG_IMM, NEW_IMM) if state == '60' else (NEW_IMM, ORIG_IMM)
    spots = ((off + 4, new[0]), (off + 9, new[1]))
    with open(path, 'r+b') as fp:
        for i, (o, v) in enumerate(spots):
            fp.seek(o)
            cur = fp.read(1)
            want = bytes([old[i]])
            if cur != want:
                raise PatchError(f'补丁点内容和预期不符（{cur.hex()} != {want.hex()}），可能被别的工具改过')
            fp.seek(o)
            fp.write(bytes([v]))
        fp.flush()
        os.fsync(fp.fileno())
    # 写完回读校验
    with open(path, 'rb') as fp:
        fp.seek(off)
        back = fp.read(len(SIG_60))
    want = SIG_120 if state == '60' else SIG_60
    if back != want:
        raise PatchError('补丁写进去后回读不一致')


def enable_120(game_dir, log=print):
    p = dll_path(game_dir)
    if not os.path.isfile(p):
        raise PatchError(f'找不到 {DLL}，这个目录不是国际服电脑版的安装目录')
    if _running(game_dir):
        raise PatchError('游戏正在运行，请先完全退出游戏再开启 120 帧')
    site = site_of(p)
    if not site:
        raise PatchError('这一版 GameAssembly.dll 里认不出帧率函数（游戏更新过？），暂时开不了 120 帧')
    st, off = site
    if st == '120':
        log('已经是 120 帧补丁状态，不用再改')
        return
    _write_imm(p, off, st)
    man = _load_manifest()
    man[p] = {'size': os.path.getsize(p), 'sha1_head': _sha1_head(p),
              'off': off, 'orig': list(ORIG_IMM), 'new': list(NEW_IMM),
              'time': time.strftime('%Y-%m-%d %H:%M:%S')}
    _save_manifest(man)
    log(f'已改写 {DLL} 的帧率函数（文件偏移 0x{off + 4:x} / 0x{off + 9:x}）：'
        f'设置里选「60」那一档实际跑 120 帧，选「30」那一档跑 60 帧')


def restore_60(game_dir, log=print):
    p = dll_path(game_dir)
    if not os.path.isfile(p):
        raise PatchError(f'找不到 {DLL}')
    if _running(game_dir):
        raise PatchError('游戏正在运行，请先完全退出游戏再恢复 60 帧')
    site = site_of(p)
    if not site:
        raise PatchError('这一版 GameAssembly.dll 里认不出帧率函数，没法自动恢复')
    st, off = site
    if st == '60':
        log('已经是原版 60 帧，不用改')
        man = _load_manifest()
        man.pop(p, None)
        _save_manifest(man)
        return
    _write_imm(p, off, st)
    man = _load_manifest()
    man.pop(p, None)
    _save_manifest(man)
    log('已恢复原版帧率（设置里两档仍然是 60 / 30）')


def _running(game_dir):
    try:
        from . import fps
        return bool(fps.game_running(game_dir))
    except Exception:
        return False
