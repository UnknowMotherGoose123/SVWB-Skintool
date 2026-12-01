"""自动获取国际服 meta 的口令（动态解密）。

国际服（Epic / Steam）的 `Persistent/meta` 是 SQLite3MC 加密的，口令是一串 44 字节的文本。
口令跟着游戏版本变，内置的会过期；与其等用户去别处找口令，不如直接从游戏进程里读一次：

  游戏打开 meta 时必然调用 `libnative!sqlite3_key_v2(db, schema, zKey, nKeyLen)`。
  这里用 Windows 的调试接口附加到游戏，等 libnative.dll 加载后在 `sqlite3_key_v2` 第一条指令
  上下一个 0xCC 断点，断下来时从 R8（zKey 指针）/ R9（长度）读口令，恢复断点后立即脱离。

只在**临时下断点**这一下写内存（命中后立刻写回原字节，并把线程 RIP 退回指令开头），
不改游戏文件、不注入 DLL、不需要 Frida / x64dbg、不需要用户输入口令。

思路来自社区工具「随风工具箱」的 metakey 模块；这里按本工具的用法重写：
口令交给 `intl.save_key(state_dir, key)` 存到本工具自己的数据目录，下次 `intl.read_key` 直接用。
"""
import os
import re
import struct
import subprocess
import time

PROCESS = 'ShadowverseWB.exe'
STEAM_ID = '2584990'                  # 国际服 Steam 的 AppID（Epic 版直接启动 exe / 走 Epic 启动器）
KEY_LEN = 44                          # 口令长度，用来做基本校验
KEY_PATTERN = re.compile(rb'[A-Za-z0-9+/]{43}=')   # 口令是 32 字节的 base64

# --- x64 结构体的固定偏移（WinNT.h）---
# CONTEXT：6×P1..P6Home(48) + ContextFlags(48) + MxCsr(52) + 6×WORD 段寄存器(56..68)
#          + EFlags(68) + Dr0..Dr7(72..120) + Rax..R15(120..248) + Rip(248)
CTX_CONTEXT_FLAGS = 48
CTX_R8, CTX_R9, CTX_RIP = 184, 192, 248
CTX_SIZE = 1232                       # CONTEXT（x64）实际大小，留足再写
CTX_FLAGS = 0x10001B                  # CONTEXT_AMD64 | CONTROL | INTEGER | FLOATING_POINT | DEBUG_REGISTERS
# DEBUG_EVENT：3 个 DWORD(0..12) + 对齐到 16 + 联合体(160) = 176
DE_SIZE = 176
DE_CODE, DE_PID, DE_TID = 0, 4, 8
DE_LOADDLL_BASE = 24                  # LOAD_DLL_DEBUG_INFO.lpBaseOfDll（联合体从 16 开始）
DE_EXC_CODE, DE_EXC_ADDR, DE_EXC_FIRST = 16, 32, 168

_IS_WIN = os.name == 'nt'


class MetakeyError(RuntimeError):
    pass


def available():
    """只有 Windows 能用（调试接口是 Win32 的）。"""
    return _IS_WIN


def _log(log, text):
    if log:
        try:
            log(text)
        except Exception:
            pass


# ------------------------------------------------------------------ 进程 / 内存小工具
def _pid():
    """游戏进程号，没在运行返回 0。"""
    try:
        out = subprocess.check_output(['tasklist', '/FI', 'IMAGENAME eq %s' % PROCESS,
                                       '/FO', 'CSV', '/NH'], stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return 0
    m = re.search('"%s","(\\d+)"' % re.escape(PROCESS), out.decode('mbcs', 'replace'))
    return int(m.group(1)) if m else 0


def _k32():
    import ctypes
    return ctypes.WinDLL('kernel32', use_last_error=True)


def _read_mem(k32, handle, addr, size):
    import ctypes
    size = int(size)
    if size <= 0 or size > 1 << 20:
        return b''
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    if not k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, ctypes.c_size_t(size),
                                 ctypes.byref(got)):
        return b''
    return buf.raw[:got.value]


def _write_byte(k32, handle, addr, value):
    """临时改写 1 个字节（下断点/恢复用）。"""
    import ctypes
    old = ctypes.c_uint32(0)
    if not k32.VirtualProtectEx(handle, ctypes.c_void_p(addr), ctypes.c_size_t(1),
                                0x40, ctypes.byref(old)):        # PAGE_EXECUTE_READWRITE
        return False
    buf = ctypes.create_string_buffer(bytes([value]), 1)
    got = ctypes.c_size_t(0)
    ok = bool(k32.WriteProcessMemory(handle, ctypes.c_void_p(addr), buf, ctypes.c_size_t(1),
                                    ctypes.byref(got)))
    k32.FlushInstructionCache(handle, ctypes.c_void_p(addr), ctypes.c_size_t(1))
    k32.VirtualProtectEx(handle, ctypes.c_void_p(addr), ctypes.c_size_t(1), old.value,
                        ctypes.byref(ctypes.c_uint32(0)))
    return ok


def _u32(k32, handle, addr):
    b = _read_mem(k32, handle, addr, 4)
    return struct.unpack('<I', b)[0] if len(b) == 4 else 0


def _u16(k32, handle, addr):
    b = _read_mem(k32, handle, addr, 2)
    return struct.unpack('<H', b)[0] if len(b) == 2 else 0


def _cstr(k32, handle, addr, limit=256):
    out = b''
    while len(out) < limit:
        chunk = _read_mem(k32, handle, addr + len(out), 64)
        if not chunk:
            break
        end = chunk.find(b'\0')
        if end >= 0:
            return out + chunk[:end]
        out += chunk
    return b''


def _find_export(k32, handle, base, name):
    """在目标进程里按 PE 导出表找 `name` 的 RVA（找不到返回 0）。"""
    name = name if isinstance(name, bytes) else name.encode('ascii')
    if not base or base > 0x7FFFFFFFFFFF:
        return 0
    if _read_mem(k32, handle, base, 2) != b'MZ':
        return 0
    pe = _u32(k32, handle, base + 0x3C)
    if pe > 0x10000000 or _read_mem(k32, handle, base + pe, 4) != b'PE\0\0':
        return 0
    opt = base + pe + 24
    magic = _u16(k32, handle, opt)
    if magic == 0x20B:                 # PE32+
        dd = opt + 112
    elif magic == 0x10B:               # PE32
        dd = opt + 96
    else:
        return 0
    exp_rva = _u32(k32, handle, dd)                      # DataDirectory[0] = 导出表
    if not exp_rva:
        return 0
    exp = base + exp_rva
    n_funcs = _u32(k32, handle, exp + 20)
    n_names = _u32(k32, handle, exp + 24)
    funcs_rva = _u32(k32, handle, exp + 28)
    names_rva = _u32(k32, handle, exp + 32)
    ords_rva = _u32(k32, handle, exp + 36)
    if not funcs_rva or not names_rva or not ords_rva or n_names > 65536:
        return 0
    for i in range(n_names):
        name_rva = _u32(k32, handle, base + names_rva + 4 * i)
        if not name_rva:
            continue
        if _cstr(k32, handle, base + name_rva) != name:
            continue
        idx = _u16(k32, handle, base + ords_rva + 2 * i)
        if idx >= n_funcs:
            return 0
        return _u32(k32, handle, base + funcs_rva + 4 * idx)
    return 0


def _modules(pid):
    """枚举目标进程已加载的模块：[(基址, 名字)]。失败返回空表（还能等 LOAD_DLL 事件）。"""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = _k32()
        TH32CS_SNAPMODULE, TH32CS_SNAPMODULE32 = 0x8, 0x10

        class MODULEENTRY32W(ctypes.Structure):
            _fields_ = [('dwSize', wintypes.DWORD), ('th32ModuleID', wintypes.DWORD),
                        ('th32ProcessID', wintypes.DWORD), ('GlblcntUsage', wintypes.DWORD),
                        ('ProccntUsage', wintypes.DWORD), ('modBaseAddr', ctypes.c_void_p),
                        ('modBaseSize', wintypes.DWORD), ('hModule', wintypes.HMODULE),
                        ('szModule', wintypes.WCHAR * 256), ('szExePath', wintypes.WCHAR * 260)]

        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        ent = MODULEENTRY32W()
        ent.dwSize = ctypes.sizeof(ent)
        out = []
        try:
            if k32.Module32FirstW(snap, ctypes.byref(ent)):
                while True:
                    out.append((int(ent.modBaseAddr or 0), ent.szModule or ''))
                    if not k32.Module32NextW(snap, ctypes.byref(ent)):
                        break
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:
        return []


# ------------------------------------------------------------------ 启动游戏
def _wait_pid(seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        pid = _pid()
        if pid:
            return pid
        time.sleep(0.05)
    return 0


def _launchers(game_root, log):
    """依次尝试的启动方式：Steam 协议（Steam 库）→ 直接跑 exe → Epic 启动器协议。"""
    lower = game_root.replace('/', '\\').lower()
    steam = os.path.join(os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)',
                         'Steam', 'steam.exe')
    exe = os.path.join(game_root, PROCESS)
    if '\\steamapps\\' in lower and os.path.isfile(steam):
        def by_steam():
            _log(log, '自动获取口令：通过 Steam 启动游戏')
            subprocess.Popen(['cmd', '/c', 'start', '', 'steam://rungameid/' + STEAM_ID],
                             close_fds=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000)
        yield by_steam, 45.0
    if os.path.isfile(exe):
        def by_exe():
            _log(log, '自动获取口令：启动游戏 %s' % exe)
            subprocess.Popen([exe], cwd=game_root, close_fds=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        yield by_exe, 45.0
    app = os.path.basename(game_root)
    if app:
        def by_epic():
            _log(log, '自动获取口令：通过 Epic 启动器启动游戏')
            subprocess.Popen(['cmd', '/c', 'start', '',
                              'com.epicgames.launcher://apps/%s?action=launch&silent=true' % app],
                             close_fds=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000)
        yield by_epic, 25.0


def _start_game(game_root, restart, log):
    pid = _pid()
    if pid:
        if not restart:
            raise MetakeyError('游戏正在运行，请先关闭游戏再自动获取口令')
        _log(log, '自动获取口令：关闭正在运行的游戏')
        subprocess.run(['taskkill', '/F', '/IM', PROCESS], capture_output=True)
        time.sleep(1.0)
    for launch, wait in _launchers(game_root, log):
        try:
            launch()
        except OSError as ex:
            _log(log, '自动获取口令：启动失败 %s' % ex)
            continue
        pid = _wait_pid(wait)
        if pid:
            return pid
    raise MetakeyError('游戏没有启动')


# ------------------------------------------------------------------ 调试会话
def _attach(k32, pid):
    if not k32.DebugActiveProcess(pid):
        raise MetakeyError('无法附加游戏进程（错误 %s）' % (k32.GetLastError(),))
    k32.DebugSetProcessKillOnExit(False)
    handle = k32.OpenProcess(0x1F0FFF, False, pid)          # 全部权限
    if not handle:
        err = k32.GetLastError()
        k32.DebugActiveProcessStop(pid)
        raise MetakeyError('无法读取游戏进程（错误 %s）' % (err,))
    return handle


def _set_rip(k32, dtid, rip):
    """断点命中后把线程 RIP 退回指令开头，让游戏从被恢复的指令重新执行。"""
    import ctypes
    th = k32.OpenThread(0x000A, False, dtid)                # GET_CONTEXT | SET_CONTEXT
    if not th:
        return
    try:
        ctx = ctypes.create_string_buffer(CTX_SIZE)
        struct.pack_into('<I', ctx, CTX_CONTEXT_FLAGS, CTX_FLAGS)
        if k32.GetThreadContext(th, ctx):
            struct.pack_into('<Q', ctx, CTX_RIP, rip)
            k32.SetThreadContext(th, ctx)
    finally:
        k32.CloseHandle(th)


def _capture_key(k32, pid, handle, timeout, log):
    """附加后等 sqlite3_key_v2 被调用，返回口令 bytes。"""
    import ctypes
    bp, orig = 0, None
    last_wait_log = 0.0

    def arm():
        """找到 libnative 的 sqlite3_key_v2 并下断点，返回是否成功。"""
        nonlocal bp, orig
        mods = _modules(pid)
        for base, name in mods:
            rva = _find_export(k32, handle, base, b'sqlite3_key_v2')
            if rva:
                bp = base + rva
                _log(log, '自动获取口令：找到 %s 里的 sqlite3_key_v2（%#x）' % (name, bp))
                return True
        return False

    arm()
    event = ctypes.create_string_buffer(DE_SIZE)
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            if not bp:
                arm()
                now = time.time()
                if not bp and now - last_wait_log > 5.0:
                    last_wait_log = now
                    _log(log, '自动获取口令：等游戏初始化（已加载 %d 个模块）' % len(_modules(pid)))
            if bp and orig is None:
                first = _read_mem(k32, handle, bp, 1)
                if not first:
                    bp = 0
                    continue
                if not _write_byte(k32, handle, bp, 0xCC):
                    raise MetakeyError('在 sqlite3_key_v2 上下断点失败')
                orig = first
                _log(log, '自动获取口令：断点 %#x' % bp)
            if not k32.WaitForDebugEvent(event, 200):
                continue
            raw = event.raw
            code = struct.unpack_from('<I', raw, DE_CODE)[0]
            dpid = struct.unpack_from('<I', raw, DE_PID)[0]
            dtid = struct.unpack_from('<I', raw, DE_TID)[0]
            cont = 0x00010002                                # DBG_CONTINUE
            try:
                if code == 6:                                # LOAD_DLL_DEBUG_EVENT
                    base = struct.unpack_from('<Q', raw, DE_LOADDLL_BASE)[0]
                    if base and not bp and orig is None:
                        rva = _find_export(k32, handle, base, b'sqlite3_key_v2')
                        if rva:
                            bp = base + rva
                elif code == 1:                              # EXCEPTION_DEBUG_EVENT
                    exc_code = struct.unpack_from('<I', raw, DE_EXC_CODE)[0]
                    exc_addr = struct.unpack_from('<Q', raw, DE_EXC_ADDR)[0]
                    first_chance = struct.unpack_from('<I', raw, DE_EXC_FIRST)[0]
                    if exc_code == 0x80000003 and bp and exc_addr == bp and orig:
                        th = k32.OpenThread(0x000A, False, dtid)
                        ctx = ctypes.create_string_buffer(CTX_SIZE)
                        struct.pack_into('<I', ctx, CTX_CONTEXT_FLAGS, CTX_FLAGS)
                        key = b''
                        if th:
                            if k32.GetThreadContext(th, ctx):
                                r8 = struct.unpack_from('<Q', ctx, CTX_R8)[0]
                                r9 = struct.unpack_from('<Q', ctx, CTX_R9)[0]
                                if r8 and 0 < r9 <= 512:
                                    key = (_read_mem(k32, handle, r8, r9) or b'').strip()
                            k32.CloseHandle(th)
                        if orig is not None:                 # 恢复原指令
                            _write_byte(k32, handle, bp, orig[0])
                            orig = None
                            _set_rip(k32, dtid, bp)
                        cont = 0x00010002                    # 继续执行原来的指令
                        if key:
                            _log(log, '自动获取口令：读到 %d 字节' % len(key))
                            return key
                        _log(log, '自动获取口令：命中但没读到口令，重来')
                    elif first_chance:
                        cont = 0x80010001                    # DBG_EXCEPTION_NOT_HANDLED
            except Exception:
                pass
            finally:
                k32.ContinueDebugEvent(dpid, dtid, cont)
    finally:
        if orig or bp:
            try:
                if orig is not None:
                    _write_byte(k32, handle, bp, orig[0])
                    orig = None
            except Exception:
                pass
    raise MetakeyError('等待游戏读取 meta 超时（可能游戏没走到读 meta 那一步）')


def capture(dat_dir, timeout=90.0, restart=False, log=None):
    """自动获取国际服 meta 的口令，返回 bytes（44 字节）。

    dat_dir  游戏缓存目录 `<游戏目录>/<xxx_Data>/Persistent/dat`
    timeout  附加后等口令的超时秒数
    restart  游戏正在运行时允许关掉它再重新启动（会先记日志）
    """
    if not _IS_WIN:
        raise MetakeyError('自动获取国际服口令只支持 Windows')
    dat_dir = os.path.abspath(dat_dir)
    if not os.path.isdir(dat_dir):
        raise MetakeyError('不是有效的国际服缓存目录：%s' % dat_dir)
    data_dir = os.path.dirname(os.path.dirname(dat_dir))       # ..._Data
    game_root = os.path.dirname(data_dir)

    import ctypes
    k32 = _k32()
    k32.DebugActiveProcess.argtypes = [ctypes.c_uint32]
    k32.DebugActiveProcess.restype = ctypes.c_int
    k32.DebugActiveProcessStop.argtypes = [ctypes.c_uint32]
    k32.DebugActiveProcessStop.restype = ctypes.c_int
    k32.DebugSetProcessKillOnExit.argtypes = [ctypes.c_int]
    k32.DebugSetProcessKillOnExit.restype = ctypes.c_int
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.OpenThread.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_int
    k32.GetThreadContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.GetThreadContext.restype = ctypes.c_int
    k32.SetThreadContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.SetThreadContext.restype = ctypes.c_int
    k32.ContinueDebugEvent.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
    k32.ContinueDebugEvent.restype = ctypes.c_int
    k32.WaitForDebugEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.WaitForDebugEvent.restype = ctypes.c_int
    k32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.c_void_p]
    k32.ReadProcessMemory.restype = ctypes.c_int
    k32.WriteProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_size_t, ctypes.c_void_p]
    k32.WriteProcessMemory.restype = ctypes.c_int
    k32.VirtualProtectEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                     ctypes.c_uint32, ctypes.c_void_p]
    k32.VirtualProtectEx.restype = ctypes.c_int
    k32.FlushInstructionCache.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    k32.FlushInstructionCache.restype = ctypes.c_int
    k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.Module32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.Module32FirstW.restype = ctypes.c_int
    k32.Module32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.Module32NextW.restype = ctypes.c_int

    pid = _start_game(game_root, restart, log)
    _log(log, '自动获取口令：附加调试器 pid=%s' % pid)
    handle = _attach(k32, pid)
    try:
        key = _capture_key(k32, pid, handle, timeout, log)
    finally:
        try:
            k32.DebugActiveProcessStop(pid)
        except Exception:
            pass
        try:
            if handle:
                k32.CloseHandle(handle)
        except Exception:
            pass
    if len(key) != KEY_LEN or not KEY_PATTERN.fullmatch(key):
        raise MetakeyError('读到的口令格式不对（%d 字节）：%r' % (len(key), key[:60]))
    return key


def capture_for_game(game_dir, timeout=90.0, restart=False, log=None):
    """从游戏根目录找 dat 目录再获取口令（给上层用）。"""
    game_dir = os.path.abspath(game_dir)
    if os.path.isdir(game_dir):
        for name in sorted(os.listdir(game_dir)):
            dat = os.path.join(game_dir, name, 'Persistent', 'dat')
            if os.path.isdir(dat):
                return capture(dat, timeout=timeout, restart=restart, log=log)
    raise MetakeyError('在 %s 下没找到 Persistent/dat（不像是国际服的游戏目录）' % game_dir)


def stop_game(log=None, wait=10.0):
    """关掉游戏并等它真正退出（自动获取口令时启动的那一份）。返回是否已退出。"""
    pid = _pid()
    if not pid:
        return True
    _log(log, '自动获取口令：关闭游戏进程 pid=%s' % pid)
    try:
        subprocess.run(['taskkill', '/F', '/PID', str(pid)], capture_output=True)
    except OSError as ex:
        _log(log, '自动获取口令：关闭游戏失败 %s' % ex)
    deadline = time.time() + wait
    while time.time() < deadline:
        if not _pid():
            return True
        time.sleep(0.2)
    return not _pid()
