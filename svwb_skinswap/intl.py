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
