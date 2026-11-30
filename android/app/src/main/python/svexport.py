"""影之诗（怀旧服等）数据导出：扫描手机上影之诗相关的应用和数据目录，把选中那个的数据边读边写进一个 zip。

只读游戏文件，不改动任何东西。经 Shizuku 文件服务（shell 身份）读取 Android/data、Android/obb、Android/media；
应用私有目录（/data/data）shell 身份也读不到，不包括在内。
"""
import json
import os
import posixpath
import time
import zipfile

from svmobile import GameFs, gopen

SD = '/storage/emulated/0'
OUT_DIR = SD + '/Download/影之诗怀旧服数据'
ROOTS = ('Android/data', 'Android/obb', 'Android/media')
PKG_WORDS = ('shadowverse', 'cygames', 'yzs', 'shadow')
LABEL_WORDS = ('影之诗', 'shadowverse', 'シャドウバース', '闇影詩章', '暗影诗章')

STATE = {'phase': '', 'done': 0, 'total': 0, 'bytes': 0, 'total_bytes': 0, 'file': '', 'result': '', 'error': ''}


def _tree(root):
    """root 下的所有文件：[(相对路径, 大小)]；目录不存在返回 []。整棵树经管道一次拿回。"""
    if GameFs.list(root) is None:
        return []
    fd = GameFs.listTreeFd(root)
    if fd < 0:
        return []
    out = []
    with os.fdopen(fd, 'r', encoding='utf-8') as fp:
        for line in fp:
            kind, size, _mtime, rel = line.rstrip('\n').split('\t', 3)
            if kind == 'f':
                out.append((rel, int(size)))
    return out


def _gb(n):
    return f'{n / 1e9:.2f} GB' if n >= 1e8 else f'{n / 1e6:.1f} MB'


def candidates(apps_json):
    """apps_json：App 传进来的已安装应用 [{pkg, label, version}]。
    返回 JSON：[{pkg, label, version, installed, dirs: {根目录: [文件数, 字节]}, files, bytes, sizeText}]，大的在前。"""
    apps = {a['pkg']: a for a in json.loads(apps_json or '[]')}
    pkgs = {p for p, a in apps.items()
            if any(w in p.lower() for w in PKG_WORDS) or any(w in str(a.get('label', '')).lower() for w in LABEL_WORDS)}
    for root in ROOTS:
        s = GameFs.list(f'{SD}/{root}')
        for line in str(s or '').splitlines():
            kind, _size, _mtime, name = line.split('\t', 3)
            if kind == 'd' and any(w in name.lower() for w in PKG_WORDS):
                pkgs.add(name)
    out = []
    for p in sorted(pkgs):
        a = apps.get(p, {})
        dirs, files, total = {}, 0, 0
        for root in ROOTS:
            t = _tree(f'{SD}/{root}/{p}')
            if t:
                n = sum(s for _, s in t)
                dirs[root] = [len(t), n]
                files += len(t)
                total += n
        out.append({'pkg': p, 'label': a.get('label') or '', 'version': a.get('version') or '',
                    'installed': p in apps, 'dirs': dirs, 'files': files, 'bytes': total, 'sizeText': _gb(total)})
    out.sort(key=lambda x: -x['bytes'])
    return json.dumps(out, ensure_ascii=False)


def free_bytes():
    try:
        st = os.statvfs(SD)
        return st.f_bavail * st.f_frsize
    except Exception:          # 拿不到就不检查（返回 -1）
        return -1


def export(pkg, label='', version='', device=''):
    """把 pkg 的数据打成 zip，存到 下载/影之诗怀旧服数据/。进度写在 STATE 里（界面轮询 progress()）。"""
    STATE.update(phase='scan', done=0, total=0, bytes=0, total_bytes=0, file='', result='', error='')
    try:
        files = []
        for root in ROOTS:
            for rel, size in _tree(f'{SD}/{root}/{pkg}'):
                files.append((f'{root}/{pkg}/{rel}', size))
        if not files:
            raise RuntimeError(f'没有找到 {pkg} 的数据（Android/data、obb、media 下都没有）')
        total = sum(s for _, s in files)
        free = free_bytes()
        if 0 <= free < total + 200_000_000:
            raise RuntimeError(f'手机剩余空间不够：数据有 {_gb(total)}，剩余只有 {_gb(free)}（还要留 200 MB 余量）')
        STATE.update(phase='zip', total=len(files), total_bytes=total)
        GameFs.mkdirs(OUT_DIR)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        out = f'{OUT_DIR}/{pkg}_{stamp}.zip'
        lines = [f'影之诗数据导出  {time.strftime("%Y-%m-%d %H:%M:%S")}', device,
                 f'应用：{label or "（未安装或读不到名字）"}  {pkg}  版本 {version or "?"}',
                 f'共 {len(files)} 个文件，{_gb(total)}', '',
                 '说明：只包含 Android/data、Android/obb、Android/media 下的数据；应用私有目录（/data/data）读不到，不包括。', '']
        skipped = []
        with gopen(out, 'wb') as fo, zipfile.ZipFile(fo, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
            for path, size in files:
                STATE['file'] = path
                try:
                    with gopen(f'{SD}/{path}') as fi, zf.open(path, 'w', force_zip64=size > 0x7fffffff) as zo:
                        while True:
                            b = fi.read(1 << 20)
                            if not b:
                                break
                            zo.write(b)
                            STATE['bytes'] += len(b)
                    lines.append(f'{size:>12}  {path}')
                except OSError as ex:
                    skipped.append(f'{path}（{ex}）')
                STATE['done'] += 1
            if skipped:
                lines += ['', f'读不了、跳过的 {len(skipped)} 个文件：'] + skipped
            zf.writestr('清单.txt', '\n'.join(lines))
        with gopen(f'{OUT_DIR}/{pkg}_{stamp}_清单.txt', 'wb') as fp:
            fp.write('\n'.join(lines).encode('utf-8'))
        STATE.update(phase='done', result=f'已打包 {len(files) - len(skipped)} 个文件（{_gb(total)}）到\n'
                                         f'下载/影之诗怀旧服数据/{posixpath.basename(out)}'
                                         + (f'\n有 {len(skipped)} 个文件读不了，跳过了（清单里有列出）' if skipped else ''))
    except Exception as ex:
        STATE.update(phase='error', error=str(ex))
    return json.dumps(STATE, ensure_ascii=False)


def progress():
    return json.dumps(STATE, ensure_ascii=False)
