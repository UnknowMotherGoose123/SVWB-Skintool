"""检查 GitHub 上有没有新版本、取更新说明、下载新版本的 exe。

联网用 Windows 自带的 WinHTTP（ctypes 调用）：不需要把 OpenSSL 打进 exe，走系统的证书和代理设置。
只发 GET，请求里不带任何个人信息。下载只接受本仓库 Releases 里的文件，下完按大小和 SHA-256 校验
（GitHub 给的校验值，或发布说明末尾的 “SHA256 (文件名): …” 一行）。
"""
import ctypes
import hashlib
import json
import os
import re
from contextlib import contextmanager
from ctypes import wintypes

REPO = 'UnknowMotherGoose123/Shadowverse-Toolbox'
REPO_URL = f'https://github.com/{REPO}'
RELEASES_URL = f'{REPO_URL}/releases'
DOWNLOAD_PREFIX = f'{REPO_URL}/releases/download/'
OLD_DOWNLOAD_PREFIX = 'https://github.com/UnknowMotherGoose123/SVWB-Skintool/releases/download/'   # 改名前的仓库

_API_LATEST = f'https://api.github.com/repos/{REPO}/releases/latest'
_API_LIST = f'https://api.github.com/repos/{REPO}/releases?per_page=30'
_RAW_SERVER = f'https://raw.githubusercontent.com/{REPO}/main/svwb_skinswap/server.py'

WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4     # Win 8.1+：自动用系统代理
WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
WINHTTP_FLAG_SECURE = 0x00800000
WINHTTP_QUERY_STATUS_CODE = 19
WINHTTP_QUERY_CONTENT_LENGTH = 5
WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
MAX_EXE = 300 << 20                         # 新版 exe 最大 300MB（现在约 45MB）
_SHA_LINE = re.compile(r'SHA256\s*\(([^)\r\n]+)\)\s*[:：]\s*([0-9a-fA-F]{64})')


class UpdateError(Exception):
    pass


def _winhttp():
    w = ctypes.WinDLL('winhttp', use_last_error=True)
    H = ctypes.c_void_p
    w.WinHttpOpen.restype = H
    w.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    w.WinHttpConnect.restype = H
    w.WinHttpConnect.argtypes = [H, wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD]
    w.WinHttpOpenRequest.restype = H
    w.WinHttpOpenRequest.argtypes = [H, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                     ctypes.c_void_p, wintypes.DWORD]
    w.WinHttpSetTimeouts.argtypes = [H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    w.WinHttpSendRequest.argtypes = [H, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                     wintypes.DWORD, ctypes.c_size_t]
    w.WinHttpReceiveResponse.argtypes = [H, ctypes.c_void_p]
    w.WinHttpQueryHeaders.argtypes = [H, wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_void_p,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    w.WinHttpReadData.argtypes = [H, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    w.WinHttpCloseHandle.argtypes = [H]
    return w


def _header_num(w, r, which):
    val = wintypes.DWORD(0)
    size = wintypes.DWORD(4)
    ok = w.WinHttpQueryHeaders(r, which | WINHTTP_QUERY_FLAG_NUMBER, None, ctypes.byref(val), ctypes.byref(size), None)
    return val.value if ok else None


@contextmanager
def _request(url, user_agent, accept='*/*', timeout_ms=8000):
    """发 GET 并收到响应头，产出 (读一块的函数, 状态码, Content-Length 或 None)。
    重定向（GitHub 的下载地址会跳到 release-assets.githubusercontent.com）由 WinHTTP 自动跟随。"""
    m = re.match(r'^https://([^/]+)(/.*)?$', url)
    if not m:
        raise UpdateError('只支持 https 地址')
    host, path = m.group(1), m.group(2) or '/'
    w = _winhttp()
    s = w.WinHttpOpen(user_agent, WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None, None, 0) \
        or w.WinHttpOpen(user_agent, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, None, None, 0)
    if not s:
        raise UpdateError(f'WinHTTP 初始化失败（{ctypes.get_last_error()}）')
    c = r = None
    try:
        w.WinHttpSetTimeouts(s, timeout_ms, timeout_ms, timeout_ms, timeout_ms)
        c = w.WinHttpConnect(s, host, 443, 0)
        r = c and w.WinHttpOpenRequest(c, 'GET', path, None, None, None, WINHTTP_FLAG_SECURE)
        if not r:
            raise UpdateError(f'连接失败（{ctypes.get_last_error()}）')
        headers = f'Accept: {accept}\r\n'
        if not w.WinHttpSendRequest(r, headers, len(headers), None, 0, 0, 0) or not w.WinHttpReceiveResponse(r, None):
            err = ctypes.get_last_error()
            hint = '，连不上 GitHub（可能需要代理）' if err in (12002, 12007, 12029, 12030) else ''
            raise UpdateError(f'网络请求失败（错误 {err}{hint}）')
        status = _header_num(w, r, WINHTTP_QUERY_STATUS_CODE) or 0
        length = _header_num(w, r, WINHTTP_QUERY_CONTENT_LENGTH)
        buf = ctypes.create_string_buffer(256 << 10)
        got = wintypes.DWORD(0)

        def read():
            if not w.WinHttpReadData(r, buf, len(buf), ctypes.byref(got)):
                err = ctypes.get_last_error()
                raise UpdateError(f'读取失败（错误 {err}' + ('，网络超时' if err == 12002 else '') + '）')
            return buf.raw[:got.value]

        yield read, status, length
    finally:
        for h in (r, c, s):
            if h:
                w.WinHttpCloseHandle(h)


def http_get(url, user_agent, accept='*/*', timeout_ms=8000, limit=2 << 20):
    """返回 (状态码, 内容 bytes)。网络错误抛 UpdateError。"""
    with _request(url, user_agent, accept, timeout_ms) as (read, status, _):
        body = bytearray()
        while len(body) < limit:
            chunk = read()
            if not chunk:
                break
            body += chunk
        return status, bytes(body)


def parse_version(v):
    nums = re.findall(r'\d+', str(v or ''))
    return tuple(int(x) for x in nums[:4]) if nums else ()



def _json_get(url, user_agent):
    status, body = http_get(url, user_agent, accept='application/json')
    if status == 200:
        return json.loads(body.decode('utf-8'))
    if status == 403:
        raise UpdateError('访问太频繁，稍后再试')
    raise UpdateError(f'返回 {status}', status)


def _clean_notes(text):
    """去掉自动生成的对比链接、署名行和校验值行，只留更新内容。"""
    keep = []
    for line in str(text or '').replace('\r\n', '\n').split('\n'):
        s = line.strip()
        if s.lower().startswith(('co-authored-by:', '**full changelog**', 'full changelog')) or _SHA_LINE.search(s):
            continue
        keep.append(line.rstrip())
    return '\n'.join(keep).strip()


def _sha_from_notes(text, name):
    for m in _SHA_LINE.finditer(str(text or '')):
        if m.group(1).strip().lower() == str(name or '').lower():
            return m.group(2).lower()
    return ''


def _exe_asset(assets):
    return next((a for a in assets or [] if str(a.get('name', '')).lower().endswith('.exe')), None) or {}


def _from_github(d):
    tag = str(d.get('tag_name') or '')
    a = _exe_asset(d.get('assets'))
    digest = str(a.get('digest') or '')
    return {'tag': tag, 'latest': tag.lstrip('vV'), 'url': d.get('html_url') or RELEASES_URL,
            'download': a.get('browser_download_url'), 'name': a.get('name') or '', 'size': a.get('size') or 0,
            'sha256': digest[7:].lower() if digest.lower().startswith('sha256:') else _sha_from_notes(d.get('body'), a.get('name')),
            'body': d.get('body') or '', 'published': d.get('published_at'), 'source': 'github', 'sourceName': 'GitHub'}



def check(current, user_agent):
    """对比 GitHub 上的最新版本。还没发过 Release 时，读 main 分支代码里的版本号（这时没有可下载的 exe）。"""
    try:
        try:
            info = _from_github(_json_get(_API_LATEST, user_agent))
        except UpdateError as ex:
            if not (len(ex.args) > 1 and ex.args[1] == 404):
                raise
            status2, body2 = http_get(_RAW_SERVER, user_agent)
            m = re.search(r"^VERSION = '([^']+)'", body2.decode('utf-8', 'replace'), re.M) if status2 == 200 else None
            if not m:
                raise UpdateError('没在仓库代码里找到版本号')
            info = {'tag': '', 'latest': m.group(1), 'url': REPO_URL, 'download': None, 'name': '', 'size': 0,
                    'sha256': '', 'body': '', 'published': None, 'source': 'github', 'sourceName': 'GitHub'}
    except UpdateError as ex:
        raise UpdateError(f'GitHub {ex.args[0]}')
    info['notes'] = _clean_notes(info.pop('body'))[:2000]
    info['current'] = current
    info['newer'] = parse_version(info['latest']) > parse_version(current)
    info['repo'] = REPO_URL
    return info


def release_notes(since, upto, user_agent, limit=6):
    """版本号在 (since, upto] 之间的更新说明，新的在前：[{'version', 'notes', 'published', 'url'}]。
    since 为空时只取 upto 这一版。Release 正文是空的（只有自动生成的对比链接）时，用那个标签的提交说明。"""
    lo, hi = parse_version(since), parse_version(upto)
    rels = [_from_github(d) for d in _json_get(_API_LIST, user_agent) if not d.get('draft')]
    out = []
    for r in rels:
        v = parse_version(r['tag'])
        if not v or v > hi or (v <= lo if lo else v != hi):
            continue
        out.append({'version': r['latest'], 'tag': r['tag'], 'notes': _clean_notes(r['body']),
                    'published': r['published'], 'url': r['url']})
    out.sort(key=lambda x: parse_version(x['version']), reverse=True)
    out = out[:limit]
    for x in out:
        if x['notes']:
            continue
        try:
            d = _json_get(f'https://api.github.com/repos/{REPO}/commits/{x["tag"]}', user_agent)
            x['notes'] = _clean_notes(d.get('commit', {}).get('message'))
        except UpdateError:
            pass
    for x in out:
        x.pop('tag', None)
    return out


def _allowed(url):
    return url.lower().endswith('.exe') and url.startswith((DOWNLOAD_PREFIX, OLD_DOWNLOAD_PREFIX))


def _download_one(url, info, dest, user_agent, progress):
    want = int(info.get('size') or 0)
    sha = hashlib.sha256()
    done = 0
    try:
        with _request(url, user_agent, 'application/octet-stream', timeout_ms=30000) as (read, status, length):
            if status != 200:
                raise UpdateError(f'返回 {status}')
            total = want or length or 0
            if total > MAX_EXE:
                raise UpdateError('文件大小不对')
            with open(dest, 'wb') as fp:
                while True:
                    chunk = read()
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > MAX_EXE or (total and done > total):
                        raise UpdateError('文件比预期大')
                    fp.write(chunk)
                    sha.update(chunk)
                    if progress:
                        progress(done, total)
        if want and done != want:
            raise UpdateError(f'下载不完整（{done} / {want} 字节）')
        if info.get('sha256') and sha.hexdigest() != info['sha256']:
            raise UpdateError('校验不通过（SHA-256 不一致）')
        with open(dest, 'rb') as fp:
            head = fp.read(4096)
        pe = int.from_bytes(head[0x3C:0x40], 'little') if len(head) >= 0x40 else 0
        if head[:2] != b'MZ' or head[pe:pe + 4] != b'PE\0\0':
            raise UpdateError('不是有效的 exe 文件')
        return done
    except BaseException:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise


def download_exe(info, dest, user_agent, progress=None):
    """把 check() 找到的新版 exe 下载到 dest，校验大小、SHA-256 和 exe 文件头。
    失败时删掉下了一半的文件并抛 UpdateError。progress(已下载字节, 总字节)。"""
    url = info.get('download') or ''
    if not _allowed(url):
        raise UpdateError('这个版本在 GitHub 上还没有可下载的 exe')
    try:
        return _download_one(url, info, dest, user_agent, progress)
    except UpdateError as ex:
        raise UpdateError(f'下载失败（{ex.args[0]}），请重试或打开更新页面手动下载')
