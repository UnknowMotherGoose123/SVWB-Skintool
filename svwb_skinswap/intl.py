"""国际服（Epic / Steam）支持：读加密的 Persistent/meta。

国服的 meta 是明文 SQLite；国际服的 meta 用 SQLite3MC 加密（口令是一串 44 字节的文本）。
dat 里的资源文件两边的加密方式完全一样，主战者资源的命名规则也一样，所以换皮引擎不用改，
只需要在“打开 meta”这一层：发现 meta 是加密的，就用游戏自带的 libnative.dll（它本身就是 SQLite3MC）
把 meta 的一份副本解成普通 SQLite，放进本工具自己的缓存目录，后面的读取和国服完全一样。

全程只读游戏的 meta：先复制到缓存目录，再对副本去掉密码。游戏里的 meta 一个字节都不会改。
"""
import ctypes
import hashlib
import os
import shutil
import time

PLAIN_HEAD = b'SQLite format 3\x00'
CIPHER_ID = 3                      # sqlite3mc_config(db, "cipher", 3)：游戏用的加密方案
KEY_FILE = 'intl_meta_key.txt'     # 游戏更新后口令变了，把新口令放到工具数据目录的这个文件里即可
BUILTIN_KEY = b'ftPhutWcfHX4W68QdAoMe6a0T9iAbgjlJNhSTQqDItU='
CACHE_NAME = 'intl_meta_plain.db'

_SQLITE_OPEN_READWRITE = 2
_SQLITE_OPEN_CREATE = 4


class IntlError(RuntimeError):
    pass


def is_encrypted(path):
    """meta 不是普通 SQLite 文件头就当作加密的（读不到文件返回 False）。"""
    try:
        with open(path, 'rb') as fp:
            head = fp.read(16)
    except OSError:
        return False
    return bool(head) and head != PLAIN_HEAD


def libnative_path(meta_path):
    """游戏自带的 libnative.dll：<xxx_Data>/Plugins/x86_64/libnative.dll。"""
    data_dir = os.path.dirname(os.path.dirname(meta_path))          # Persistent 的上一层
    for sub in ('x86_64', ''):
        p = os.path.join(data_dir, 'Plugins', sub, 'libnative.dll') if sub else os.path.join(data_dir, 'Plugins', 'libnative.dll')
        if os.path.isfile(p):
            return p
    return None


def read_key(state_dir):
    """口令：优先用户放的文件，没有就用内置的。返回 bytes。"""
    p = os.path.join(state_dir, KEY_FILE)
    try:
        with open(p, 'rb') as fp:
            k = fp.read().strip()
        if k:
            return k
    except OSError:
        pass
    return BUILTIN_KEY


def save_key(state_dir, key):
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, KEY_FILE), 'wb') as fp:
        fp.write(key.strip())


def capture_key(dat_dir, state_dir, timeout=90.0, restart=False, stop_game=True, log=None):
    """自动获取国际服 meta 口令（Windows 电脑版），保存后返回 bytes。

    做法（见 metakey 模块）：让游戏自己启动，在启动瞬间给 libnative!sqlite3_key_v2 下一次性断点，
    断下时从 R8/R9 读出 44 字节口令，恢复断点、立刻脱离调试。只读取口令，不改游戏任何文件。
    dat_dir 是 <游戏目录>/<xxx_Data>/Persistent/dat。
    """
    from . import metakey
    dat_dir = os.path.abspath(dat_dir)
    meta = os.path.join(os.path.dirname(dat_dir), 'meta')
    if not os.path.isfile(meta):
        raise IntlError('找不到国际服的 meta 文件：%s' % meta)
    if not is_encrypted(meta):
        raise IntlError('这份 meta 是明文的，不需要自动获取口令')
    if not metakey.available():
        raise IntlError('自动获取口令只支持 Windows 电脑版')
    dll = libnative_path(meta)
    if not dll:
        raise IntlError('找不到游戏自带的 libnative.dll（应在 …_Data\\Plugins\\x86_64 下），无法验证口令')
    os.makedirs(state_dir, exist_ok=True)
    had_game = bool(metakey._pid())      # 我们启动之前游戏就在运行吗（那种情况 capture 会拒绝，不能杀）
    try:
        key = metakey.capture(dat_dir, timeout=timeout, restart=restart, log=log)
    finally:
        # 这一份游戏是我们为了取口令启动的（或按 restart 重启的），取完（不管成功失败）都关掉
        if stop_game and (restart or not had_game):
            metakey.stop_game(log=log)
    # 用真实 meta 的副本验证一遍口令（刚启动的游戏可能还在写 meta，失败就等一下重试）
    import tempfile
    tmpdir = tempfile.mkdtemp(prefix='intl_key_', dir=state_dir)
    src = os.path.join(tmpdir, 'meta.enc')
    dst = os.path.join(tmpdir, 'meta.db')
    last = None
    try:
        for _ in range(6):
            try:
                shutil.copyfile(meta, src)
                if os.path.exists(dst):
                    os.remove(dst)
                _decrypt_copy(dll, src, dst, key)
                last = None
                break
            except (OSError, IntlError) as ex:
                last = ex
                time.sleep(0.5)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    if last is not None:
        raise IntlError('读到了口令，但用它解不开 meta：%s' % last)
    save_key(state_dir, key)
    if log:
        log('已保存国际服 meta 口令（游戏更新后口令变了，再点一次自动获取即可）')
    return key


def _decrypt_copy(dll, src, dst, key):
    """src（加密 meta 的副本）→ dst（普通 SQLite）。失败抛 IntlError。"""
    C = ctypes
    lib = C.CDLL(dll)
    lib.sqlite3_open_v2.argtypes = [C.c_char_p, C.POINTER(C.c_void_p), C.c_int, C.c_char_p]
    lib.sqlite3_key_v2.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int]
    lib.sqlite3_rekey_v2.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int]
    lib.sqlite3mc_config.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
    lib.sqlite3_prepare_v2.argtypes = [C.c_void_p, C.c_char_p, C.c_int, C.POINTER(C.c_void_p), C.POINTER(C.c_char_p)]
    lib.sqlite3_step.argtypes = [C.c_void_p]
    lib.sqlite3_finalize.argtypes = [C.c_void_p]
    lib.sqlite3_close.argtypes = [C.c_void_p]
    shutil.copyfile(src, dst)
    db = C.c_void_p()
    try:
        rc = lib.sqlite3_open_v2(dst.encode('utf-8'), C.byref(db), _SQLITE_OPEN_READWRITE | _SQLITE_OPEN_CREATE, None)
        if rc:
            raise IntlError(f'打开 meta 副本失败（错误 {rc}）')
        lib.sqlite3mc_config(db, b'cipher', CIPHER_ID)
        buf = C.create_string_buffer(key, len(key))
        if lib.sqlite3_key_v2(db, b'main', C.cast(buf, C.c_char_p), len(key)):
            raise IntlError('设置 meta 口令失败')
        # 口令对不对要真读一次才知道（sqlite3_key 本身不校验）
        st = C.c_void_p()
        if lib.sqlite3_prepare_v2(db, b'select count(*) from a', -1, C.byref(st), None) or lib.sqlite3_step(st) != 100:
            if st:
                lib.sqlite3_finalize(st)
            raise IntlError('meta 口令不对（游戏更新后口令可能变了）')
        lib.sqlite3_finalize(st)
        if lib.sqlite3_rekey_v2(db, b'main', None, 0):
            raise IntlError('去掉 meta 副本的密码失败')
    finally:
        if db:
            lib.sqlite3_close(db)


def plain_meta(meta_path, state_dir, cache_dir):
    """返回一份普通 SQLite 的 meta 副本路径（meta 没变就复用上次解出来的）。

    meta_path 不是加密的就原样返回。游戏正在运行时 meta 可能被锁，所以先复制再处理。"""
    if not is_encrypted(meta_path):
        return meta_path
    dll = libnative_path(meta_path)
    if not dll:
        raise IntlError('找不到游戏自带的 libnative.dll（应在 …_Data\\Plugins\\x86_64 下），无法读取国际服的资源索引')
    key = read_key(state_dir)
    st = os.stat(meta_path)
    sig = hashlib.sha1(f'{st.st_mtime_ns}|{st.st_size}|'.encode() + key).hexdigest()
    os.makedirs(cache_dir, exist_ok=True)
    out = os.path.join(cache_dir, CACHE_NAME)
    sig_file = out + '.sig'
    try:
        with open(sig_file, encoding='ascii') as fp:
            if fp.read().strip() == sig and os.path.getsize(out) > 0:
                return out
    except OSError:
        pass
    tmp_in = out + '.enc.tmp'
    tmp_out = out + '.new'
    for f in (tmp_in, tmp_out):
        if os.path.exists(f):
            os.remove(f)
    try:
        shutil.copyfile(meta_path, tmp_in)
        _decrypt_copy(dll, tmp_in, tmp_out, key)
        os.replace(tmp_out, out)
        with open(sig_file, 'w', encoding='ascii') as fp:
            fp.write(sig)
    finally:
        for f in (tmp_in, tmp_out):
            if os.path.exists(f):
                try:
                    os.remove(f)
                except OSError:
                    pass
    return out
