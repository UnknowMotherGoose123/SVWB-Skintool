"""扫描手机上的影之诗目录，生成报告（给移植手机版用）。

报告和游戏代码文件一起存到 /sdcard/Download/影之诗扫描/，打包发给开发者即可。只读游戏文件，不改任何东西。
重点要弄清：游戏下载的热更新代码（View.bytes 等）放在哪、能不能改，工具的几个代码补丁能不能认出这一版代码。
"""
import hashlib
import os
import sqlite3
import time
import traceback

from svmobile import GameFs, GAME_DIR, glist, gopen

OUT_DIR = '/storage/emulated/0/Download/影之诗扫描'
PKG = 'com.netease.yzs'
SEARCH_ROOTS = [GAME_DIR, f'/storage/emulated/0/Android/obb/{PKG}', f'/storage/emulated/0/Android/data/{PKG}/cache']


def _copy_out(src, name):
    """把游戏里的文件拷一份到报告目录（经 Shizuku 文件服务读写）。"""
    with gopen(src) as fi, gopen(f'{OUT_DIR}/{name}', 'wb') as fo:
        while True:
            b = fi.read(1 << 20)
            if not b:
                break
            fo.write(b)


def _read_all(path):
    with gopen(path) as fp:
        return fp.read()


def _walk(root, depth, skip, out, limit=4000):
    items = glist(root)
    if items is None:
        return
    for is_dir, size, mtime, name in items:
        p = f'{root}/{name}'
        if len(out) >= limit:
            return
        if is_dir:
            if p in skip or depth <= 0:
                out.append((p + '/', -1, mtime))
                continue
            _walk(p, depth - 1, skip, out, limit)
        else:
            out.append((p, size, mtime))


def _analyze_code(name, raw, lines):
    """name：'View' / 'Application'。raw：文件内容（文件头可能异或过，两个模块自己会处理）。"""
    from svwb_skinswap import fps, hotfix
    lines.append(f'    大小 {len(raw)}，sha1 {hashlib.sha1(raw).hexdigest()[:16]}')
    if name == 'View':
        try:
            a = hotfix.analyze(raw)
            lines.append(f'    卡面异画补丁：{a["state"]} {a.get("why", "")}'.rstrip())
            lines.append(f'    主页语音补丁：{a["home"]}')
        except Exception as ex:
            lines.append(f'    卡面异画/主页语音补丁：分析失败 {ex}')
    try:
        lines.append(f'    帧率补丁：{fps.state_of(name, bytes(fps.xor_head(raw)))}')
    except Exception as ex:
        lines.append(f'    帧率补丁：认不出（{ex}）')


def scan(cache_dir, device_info):
    lines = [f'影之诗目录扫描报告  {time.strftime("%Y-%m-%d %H:%M:%S")}', device_info, '']
    if not GameFs.ready():
        return '文件服务没有启动：请先在 Shizuku 里授权本 App，再点「启动文件服务」'
    GameFs.mkdirs(OUT_DIR)
    try:
        _scan(cache_dir, lines)
    except Exception:
        lines.append('扫描中途出错：\n' + traceback.format_exc())
    text = '\n'.join(lines)
    with gopen(f'{OUT_DIR}/报告.txt', 'wb') as fp:
        fp.write(text.encode('utf-8'))
    return text + f'\n\n报告和代码文件已保存到 {OUT_DIR}（手机的「下载/影之诗扫描」），整个文件夹打包发给开发者即可。'


def _scan(cache_dir, lines):
    top = glist(GAME_DIR)
    if top is None:
        lines.append(f'没有找到游戏目录 {GAME_DIR}（游戏没装，或从没打开过）')
        return
    lines.append('== 游戏目录 files/ 顶层 ==')
    for is_dir, size, mtime, name in sorted(top, key=lambda x: x[3]):
        lines.append(f'  {"[目录]" if is_dir else "      "} {name}  {"" if is_dir else size}')

    # ---- 资源索引 meta
    meta_local = os.path.join(cache_dir, 'meta_copy')
    with gopen(f'{GAME_DIR}/meta') as fi, open(meta_local, 'wb') as fo:
        fo.write(fi.read())
    con = sqlite3.connect(meta_local)
    rows = con.execute('select n, l, h, e from a').fetchall()
    con.close()
    lines += ['', f'== 资源索引 meta：{len(rows)} 项 ==']
    # 逐个子目录列出已下载的缓存文件
    have = {}
    dat = glist(f'{GAME_DIR}/dat') or []
    for is_dir, _, _, d in dat:
        if is_dir:
            for _, size, _, name in glist(f'{GAME_DIR}/dat/{d}') or []:
                have[name] = size
    done = [r for r in rows if have.get(r[2]) == r[1]]
    lines.append(f'  已下载 {len(done)} / {len(rows)} 项，'
                 f'{sum(r[1] for r in done) / 1e9:.2f} / {sum(r[1] for r in rows) / 1e9:.2f} GB')
    plats = sorted({r[0].split('/')[1] for r in rows if r[0].startswith(('sound/', 'Hotfix/')) and r[0].count('/') > 1})
    lines.append(f'  sound/Hotfix 下的平台目录：{plats}')

    # ---- 热更新代码在资源索引里的记录
    lines += ['', '== 资源索引里的热更新代码 ==']
    code_rows = [r for r in rows if r[0].startswith('Hotfix/')]
    for n, l, h, e in sorted(code_rows):
        st = '已下载' if have.get(h) == l else ('大小不对' if h in have else '未下载')
        lines.append(f'  {n}  {l}  {h}  加密键 {e}  {st}')
    for n, l, h, e in code_rows:
        base = n.rsplit('/', 1)[-1]
        if base in ('View.bytes', 'Application.bytes') and have.get(h) == l:
            raw = _read_all(f'{GAME_DIR}/dat/{h[:2]}/{h}')
            if e:
                from svwb_skinswap.crypto import xor_file
                raw = xor_file(raw, e)
            lines.append(f'  [缓存里的 {base}]')
            _analyze_code(base[:-6], raw, lines)
            _copy_out(f'{GAME_DIR}/dat/{h[:2]}/{h}', f'dat_{base}')
        if base.startswith('version') and have.get(h) == l:
            lines.append(f'  {base} 内容：{_read_all(f"{GAME_DIR}/dat/{h[:2]}/{h}")[:40]!r}')

    # ---- 其它位置有没有代码副本（游戏可能把下载的代码再拷一份出来加载）
    lines += ['', '== 搜索代码副本（dat 之外） ==']
    found = []
    for root in SEARCH_ROOTS:
        out = []
        _walk(root, 7, {f'{GAME_DIR}/dat'}, out)
        lines.append(f'  {root}：{len(out)} 项')
        for p, size, mtime in out:
            low = p.lower()
            if 'hotfix' in low or low.endswith(('.bytes', 'version.txt', 'version_android.txt')) or '/il2cpp/' in low:
                lines.append(f'    {p}  {size}  {time.strftime("%m-%d %H:%M", time.localtime(mtime / 1000))}')
                if p.endswith(('/View.bytes', '/Application.bytes')):
                    found.append(p)
    for p in found:
        name = p.rsplit('/', 1)[-1][:-6]
        lines.append(f'  [副本 {p}]')
        _analyze_code(name, _read_all(p), lines)
        _copy_out(p, 'copy_' + p.replace(GAME_DIR, '').strip('/').replace('/', '_'))

    # ---- 资源索引也拷一份（看资源名、加密方式用）
    _copy_out(f'{GAME_DIR}/meta', 'meta')
    lines += ['', '已拷出：meta、找到的 View.bytes / Application.bytes（只读拷贝，原文件没动）']
