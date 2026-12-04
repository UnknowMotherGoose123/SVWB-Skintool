"""影之诗数据导出（模拟器版，一代主战者边框专用）：在电脑上运行，经 adb 把安卓模拟器里怀旧服（初代）数据包中
主战者专属的战斗边框 / 进化框 / 材质遮罩及相关索引表拉出来打成 zip（只读，不改动模拟器里的任何东西）：
  * 主战者边框核心资产：a/*encampment*（含 ui_md_encampment_*、ui_mt_encampment_*、ui_tx_encampment_* 等）
  * 进化/战斗 UI 边框与进化点图标：a/ui_*_frame*、a/ui_*_ep*、a/ui_*_evo*、a/*leader*frame*、a/*class*frame*
  * 主战者编号/名字/边框关联主数据（极小，便于对应是哪位主战者的边框）：a/master_leader*、a/master_class_chara*
不会导出模型本体、骨骼动画与语音等大文件；支持按文件名通配直接扫描与按 manifest.db 哈希反查。
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

PKG_WORDS = ('shadowverse', 'cygames', 'yzs')
ROOTS = ('Android/data', 'Android/obb', 'Android/media')
KNOWN = {
    'jp.co.cygames.Shadowverse': '影之诗（Cygames 原版，日服/国际服）',
    'com.netease.yzs': '影之诗：Worlds Beyond（网易国服）',
}
PORTS = ([16384 + 32 * i for i in range(8)] + [7555]
         + [5555 + 2 * i for i in range(6)]
         + [5565, 5575, 5585]
         + [62001] + [62025 + i for i in range(4)]
         + [21503 + 10 * i for i in range(4)])
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def out(s=''):
    print(s, flush=True)


# ------------------------------------------------------------------ 找 adb
def _running_dirs():
    """正在运行的模拟器进程所在目录（模拟器自带的 adb 多半在这附近）。"""
    try:
        r = subprocess.run(['powershell', '-NoProfile', '-Command', '(Get-Process).Path'],
                           capture_output=True, text=True, timeout=20, creationflags=NOWIN, errors='ignore')
        return sorted({os.path.dirname(p.strip()) for p in r.stdout.splitlines()
                       if p.strip() and any(w in p.lower() for w in
                                            ('mumu', 'nemu', 'leidian', 'ldplayer', 'bluestacks', 'nox', 'memu', 'microvirt'))})
    except Exception:
        return []


def find_adbs():
    names = ('adb.exe', 'HD-Adb.exe', 'nox_adb.exe')
    roots = []
    for d in _running_dirs():
        roots += [d, os.path.dirname(d), os.path.dirname(os.path.dirname(d))]
    for drv in 'CDEFGH':
        for pat in ('MuMu*', r'Program Files\Netease\MuMu*', r'Program Files\MuMu*', 'leidian', 'LDPlayer*',
                    r'Program Files\BlueStacks*', r'Program Files\Nox', r'Program Files (x86)\Nox', 'Nox',
                    r'Program Files\Microvirt', 'Microvirt'):
            roots += glob.glob(f'{drv}:\\{pat}')
    found = []
    for r in roots:
        for depth in ('', '*', os.path.join('*', '*'), os.path.join('*', '*', '*')):
            for n in names:
                found += glob.glob(os.path.join(r, depth, n))
    w = shutil.which('adb')
    if w:
        found.append(w)
    seen, res = set(), []
    for f in found:
        k = os.path.normcase(os.path.abspath(f))
        if k not in seen and os.path.isfile(f):
            seen.add(k)
            res.append(f)
    return res


class Adb:
    def __init__(self, exe):
        self.exe = exe

    def run(self, *args, serial=None, timeout=60):
        cmd = [self.exe] + (['-s', serial] if serial else []) + list(args)
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NOWIN)
        return r.returncode, r.stdout.decode('utf-8', 'replace').replace('\r', ''), r.stderr.decode('utf-8', 'replace')

    def shell(self, serial, cmd, timeout=60):
        try:
            return self.run('shell', cmd, serial=serial, timeout=timeout)[1]
        except subprocess.TimeoutExpired:
            out(f'  （命令超时，跳过：{cmd[:60]}）')
            return ''

    def devices(self):
        _, o, _ = self.run('devices')
        return [ln.split('\t')[0] for ln in o.splitlines()[1:] if ln.endswith('\tdevice')]


def unique_devices(adb, devs):
    """同一台模拟器常常通过好几个端口连上，按设备序列号去重。"""
    seen, res = set(), []
    for d in devs:
        try:
            key = adb.shell(d, 'getprop ro.serialno; getprop ro.boot.serialno; settings get secure android_id',
                            timeout=15).strip() or d
        except subprocess.TimeoutExpired:
            key = d
        if key not in seen:
            seen.add(key)
            res.append(d)
    return res


def connect(adb):
    devs = adb.devices()
    if not devs:
        out('没有已连接的设备，正在尝试连接各家模拟器的 adb 端口…')
        for p in PORTS:
            try:
                _, o, _ = adb.run('connect', f'127.0.0.1:{p}', timeout=5)
            except subprocess.TimeoutExpired:
                continue
            if 'connected' in o and 'cannot' not in o:
                out(f'  已连接 127.0.0.1:{p}')
                break
        devs = adb.devices()
    return unique_devices(adb, devs)


# ------------------------------------------------------------------ 扫描
def scan(adb, serial):
    out('  正在读取已安装的应用…')
    pk = {ln[8:].strip() for ln in adb.shell(serial, 'pm list packages').splitlines() if ln.startswith('package:')}
    cands = {p for p in pk if any(w in p.lower() for w in PKG_WORDS)}
    for root in ROOTS:
        for n in adb.shell(serial, f'ls /sdcard/{root} 2>/dev/null').split():
            if any(w in n.lower() for w in PKG_WORDS):
                cands.add(n)
    res = []
    for p in sorted(cands):
        out(f'  正在统计 {p} 的数据大小…')
        sizes = {}
        for root in ROOTS:
            o = adb.shell(serial, f'du -s -k /sdcard/{root}/{p} 2>/dev/null')
            try:
                kb = int(o.split()[0])
                sizes[root] = kb * 1024
            except (ValueError, IndexError):
                pass
        ver = ''
        for ln in adb.shell(serial, f'dumpsys package {p} | grep versionName').splitlines():
            if 'versionName=' in ln:
                ver = ln.split('versionName=', 1)[1].strip()
                break
        res.append({'pkg': p, 'installed': p in pk, 'version': ver, 'sizes': sizes, 'bytes': sum(sizes.values())})
    res.sort(key=lambda x: -x['bytes'])
    return res


def gb(n):
    return f'{n / 1e9:.2f} GB' if n >= 1e8 else f'{n / 1e6:.1f} MB'


# ------------------------------------------------------------------ 只导出怀旧服主战者边框资源
CLASSIC_DIR = '/wizard1_d/'
LS_LINE = re.compile(r'^-\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\d{4}-\d\d-\d\d\s+\d\d:\d\d(?::\d\d(?:\.\d+)?)?\s+(?:[+-]\d{4}\s+)?(.+)$')

# 直接按文件名匹配的 shell 通配符（相对 files/wizard1_d/）
WANTS = (
    'a/*encampment*',
    'a/ui_md_*frame*',
    'a/ui_mt_*frame*',
    'a/ui_tx_*frame*',
    'a/ui_*_leader_*frame*',
    'a/ui_*_class_*frame*',
    'a/ui_*_ep_*',
    'a/ui_*_evo_*',
    'a/master_leader_skin*',
    'a/master_leaderskin*',
    'a/master_class_chara*',
    'a/master_classcharanametext*',
)
# 排除明显与主战者边框无关的通用卡牌边框特效（如 effect_ef_frame*）及非主战者语音/立绘大文件
EXCLUDE_KEY = re.compile(r'(?i)^(effect_ef_frame|effect_sp_frame|card_|sleeve_)')
WANT_DESC = '一代主战者边框（encampment 模型/材质/贴图/遮罩、UI 边框与主战者名称对照表）'
WHAT = '一代主战者边框'


def want_key(key):
    """资源索引里的名字（a/ 下的不带目录）是不是主战者边框相关文件。"""
    import fnmatch
    if EXCLUDE_KEY.search(key):
        return False
    low = key.lower()
    if any(fnmatch.fnmatch(low, w[2:] if w.startswith('a/') else w) for w in WANTS):
        return True
    # 兜底：名字同时带 frame 与 leader/class/btl/skin 之一，或带 encampment
    if 'encampment' in low:
        return True
    if 'frame' in low and any(k in low for k in ('leader', 'class', 'btl', 'skin', 'ep', 'evo')):
        return True
    return False


def list_files(adb, serial, pkg, roots):
    """列出模拟器里 pkg 的全部文件。"""
    res = []
    for r in roots:
        out(f'  正在列出 {r}/{pkg} 里的文件…')
        o = adb.shell(serial, f'cd /sdcard && ls -lRa {r}/{pkg} 2>/dev/null', timeout=900)
        cur, got = None, []
        for ln in o.splitlines():
            if ln.endswith(':') and not ln.startswith(('-', 'd', 'l', 'total')):
                cur = ln[:-1].rstrip('/')
                continue
            m = LS_LINE.match(ln)
            if m and cur:
                got.append((f'{cur}/{m.group(2)}', int(m.group(1))))
        if not got:
            o = adb.shell(serial, f'cd /sdcard && find {r}/{pkg} -type f 2>/dev/null', timeout=900)
            got = [(p.strip(), 0) for p in o.splitlines() if p.strip()]
        out(f'    {len(got)} 个文件，{gb(sum(s for _, s in got))}')
        res += got
    return res


def classic_manifest(adb, serial, files):
    """怀旧服的 manifest.db 拉到电脑上读：返回 {资源名: 哈希}；没有怀旧服数据返回 None。"""
    import sqlite3
    m = next((p for p, _ in files if p.endswith(CLASSIC_DIR + 'manifest.db')), None)
    if not m:
        return None
    local = os.path.join(tempfile.gettempdir(), 'svexport_border_manifest.db')
    adb.run('pull', f'/sdcard/{m}', local, serial=serial, timeout=300)
    try:
        con = sqlite3.connect(local)
        kv = dict(con.execute('select k, v from t'))
        con.close()
        return kv
    except Exception as ex:
        out(f'  读不了怀旧服的资源索引（{ex}），改用文件名扫描')
        return None
    finally:
        try:
            os.remove(local)
        except OSError:
            pass


def pick_classic(files, kv):
    """按 manifest.db 反查边框文件（兼容按明文名或按哈希存放）。"""
    by_hash = {}
    for k, v in kv.items():
        by_hash.setdefault(v, k)
    picked = []
    for p, s in files:
        if CLASSIC_DIR not in p:
            continue
        rel = p.split(CLASSIC_DIR, 1)[1]
        base = rel.rsplit('/', 1)[-1]
        key = by_hash.get(base) or (rel if rel.startswith(('v/', 's/')) else base)
        if want_key(key):
            picked.append((p, s))
    return picked


def dir_summary(files):
    c, sz = {}, {}
    for p, s in files:
        d = p.rsplit('/', 1)[0]
        c[d] = c.get(d, 0) + 1
        sz[d] = sz.get(d, 0) + s
    return [f'{c[d]:>7} 个  {gb(sz[d]):>10}  {d}' for d in sorted(c, key=lambda x: -sz[x])]


# ------------------------------------------------------------------ 导出
def export_tar(adb, serial, paths, zpath, extra):
    if 'tar' not in adb.shell(serial, 'command -v tar || which tar'):
        raise RuntimeError('模拟器里没有 tar')
    lst = os.path.join(tempfile.gettempdir(), 'svexport_border_list.txt')
    with open(lst, 'w', encoding='utf-8', newline='\n') as fp:
        fp.write('\n'.join(paths) + '\n')
    remote = '/data/local/tmp/svexport_border_list.txt'
    adb.run('push', lst, remote, serial=serial, timeout=60)
    cmd = [adb.exe, '-s', serial, 'exec-out', f'cd /sdcard && tar -cf - -T {remote} 2>/dev/null']
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, creationflags=NOWIN)
    n = total = 0
    last = time.time()
    try:
        with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf, \
                tarfile.open(fileobj=proc.stdout, mode='r|') as tf:
            for m in tf:
                if not m.isfile():
                    continue
                src = tf.extractfile(m)
                with zf.open(m.name, 'w', force_zip64=m.size > 0x7fffffff) as dst:
                    while True:
                        b = src.read(1 << 20)
                        if not b:
                            break
                        dst.write(b)
                        total += len(b)
                        if time.time() - last > 1:
                            last = time.time()
                            print(f'\r  已导出 {n} / {len(paths)} 个文件，{gb(total)}   ', end='', flush=True)
                n += 1
            for name, text in extra.items():
                zf.writestr(name, text)
    finally:
        proc.wait()
        adb.shell(serial, f'rm {remote}')
        try:
            os.remove(lst)
        except OSError:
            pass
    print(f'\r  已导出 {n} / {len(paths)} 个文件，{gb(total)}   ')
    if n == 0:
        raise RuntimeError('tar 没有输出任何文件')
    return n, total


def export_pull(adb, serial, paths, zpath, extra):
    tmp = tempfile.mkdtemp(prefix='svexport_border_', dir=os.path.dirname(zpath))
    n = total = 0
    try:
        with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
            for i, rel in enumerate(paths):
                dst = os.path.join(tmp, *rel.split('/'))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                print(f'\r  正在拉取 {i + 1} / {len(paths)} 个文件   ', end='', flush=True)
                code, _o, _e = adb.run('pull', f'/sdcard/{rel}', dst, serial=serial, timeout=3600)
                if code != 0 or not os.path.exists(dst):
                    continue
                zf.write(dst, rel)
                n += 1
                total += os.path.getsize(dst)
                os.remove(dst)
            for name, text in extra.items():
                zf.writestr(name, text)
        print()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return n, total


def export(adb, serial, c, out_dir):
    pkg = c['pkg']
    roots = [r for r in ROOTS if r in c['sizes']]
    files = []
    for r in roots:
        base = f'{r}/{pkg}/files/wizard1_d'
        o = adb.shell(serial, f'cd /sdcard/{base} 2>/dev/null && ls -l {" ".join(WANTS)} 2>/dev/null', timeout=300)
        for ln in o.splitlines():
            m = LS_LINE.match(ln.strip())
            if m:
                rel = m.group(2).strip()
                fname = rel.rsplit('/', 1)[-1]
                if not EXCLUDE_KEY.search(fname):
                    files.append((f'{base}/{rel}', int(m.group(1))))
        if files:
            out(f'  在 {base} 下直接找到 {len(files)} 个边框相关文件')
            break
    files = list(dict.fromkeys(files))
    direct = bool(files)
    all_files = []
    if not files:
        out('  直接按通配符未命中，改为扫描全部怀旧服文件并查 manifest.db …')
        all_files = list_files(adb, serial, pkg, roots)
        if not all_files:
            out('没有列出任何文件（可能是模拟器的系统太老，find / stat 不支持）。')
            return None
        kv = classic_manifest(adb, serial, all_files)
        if not kv:
            out('  没有找到怀旧服（wizard1_d）的 manifest.db，改按文件名规则筛选。')
            picked = [(p, s) for p, s in all_files if CLASSIC_DIR in p and want_key(p.rsplit('/', 1)[-1])]
        else:
            picked = pick_classic(all_files, kv)
        rule = f'怀旧服（wizard1_d）：{WANT_DESC}（扫描匹配）'
    else:
        picked = files
        all_files = files
        rule = f'怀旧服（wizard1_d）：{WANT_DESC}（快速直扫）'

    out(f'  {rule}')
    out(f'  匹配导出 {len(picked)} 个边框文件（约 {gb(sum(s for _, s in picked))}）')
    if not picked:
        out('  怀旧服数据里没有边框文件（请先在怀旧服内切换装备主战者或进入一次战斗下载缓存后再试）。')
        return None
    need = sum(s for _, s in picked)
    os.makedirs(out_dir, exist_ok=True)
    free = shutil.disk_usage(out_dir).free
    if free < need * 1.05 + 100e6:
        out(f'电脑上剩余空间不够：要导出约 {gb(need)}，{out_dir} 所在的盘只剩 {gb(free)}。')
        return None
    stamp = time.strftime('%Y%m%d-%H%M%S')
    zpath = os.path.join(out_dir, f'{pkg}_{WHAT}_{stamp}.zip')
    model = adb.shell(serial, 'getprop ro.product.model').strip()
    rel_ver = adb.shell(serial, 'getprop ro.build.version.release').strip()
    head = [
        f'影之诗数据导出（模拟器版，{WHAT}）  {time.strftime("%Y-%m-%d %H:%M:%S")}',
        f'设备：{serial}  {model}  安卓 {rel_ver}',
        f'应用：{KNOWN.get(pkg, "")}  {pkg}  版本 {c["version"] or "?"}',
        f'筛选：{rule}；导出 {len(picked)} 个',
        '说明：只扫描 Android/data、Android/obb、Android/media 中的 wizard1_d 边框相关文件，不改模拟器内容。', '',
    ]
    sel = {p for p, _ in picked}
    full = head + ['各目录：'] + dir_summary(all_files) + ['', '导出清单（* = 已导出）：'] + [
        f'{"*" if p in sel else " "} {s:>12}  {p}' for p, s in all_files
    ]
    extra = {'清单.txt': '\n'.join(full)}
    paths = [p for p, _ in picked]
    try:
        n, total = export_tar(adb, serial, paths, zpath, extra)
    except Exception as ex:
        out(f'  用 tar 打包失败（{ex}），改用逐个 adb pull …')
        if os.path.exists(zpath):
            os.remove(zpath)
        n, total = export_pull(adb, serial, paths, zpath, extra)
    return zpath, n, total


def ask(prompt, n):
    while True:
        s = input(prompt).strip()
        if s.isdigit() and 1 <= int(s) <= n:
            return int(s) - 1
        out(f'请输入 1 到 {n} 之间的数字')


def main():
    out(f'影之诗数据导出（模拟器版，{WHAT}）')
    out(f'专门只导出安卓模拟器怀旧服（初代）的{WANT_DESC}，打成 zip 便于传回补全一代主战者边框。')
    out('本工具完全只读，不会改动模拟器里的任何文件。请先打开模拟器并等游戏主界面就绪。')
    out()
    adbs = find_adbs()
    if not adbs:
        out('没有找到 adb：请确认模拟器已经安装并打开（MuMu、雷电、蓝叠、夜神、逍遥都可以）。')
        return
    adb = Adb(adbs[0])
    out(f'使用 adb：{adb.exe}')
    devs = connect(adb)
    if not devs:
        out('连不上模拟器：请确认模拟器已经开机，并在模拟器设置里打开了「ADB 调试」。')
        return
    if len(devs) > 1:
        for i, d in enumerate(devs):
            out(f'  {i + 1}. {d}  {adb.shell(d, "getprop ro.product.model").strip()}')
        serial = devs[ask('有多个模拟器，选哪个？输入编号：', len(devs))]
    else:
        serial = devs[0]
    rel = adb.shell(serial, 'getprop ro.build.version.release').strip()
    out(f'已连接：{serial}（安卓 {rel}）')
    out('正在扫描影之诗安装数据…')
    cands = [c for c in scan(adb, serial) if c['bytes'] > 0]
    if not cands:
        out('没有找到影之诗相关的数据目录。')
        return
    out()
    for i, c in enumerate(cands):
        where = '、'.join(f'{r.split("/")[1]} {gb(s)}' for r, s in c['sizes'].items())
        out(f'  {i + 1}. {c["pkg"]}  {KNOWN.get(c["pkg"], "")}  {"v" + c["version"] if c["version"] else ""}')
        out(f'     共 {gb(c["bytes"])}（{where}）{"" if c["installed"] else "  [应用已卸载，只剩数据]"}')
    c = cands[ask('要导出哪个？输入编号：', len(cands))] if len(cands) > 1 else cands[0]
    base = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))
    out_dir = os.path.join(base, '影之诗边框导出')
    out(f'开始导出 {c["pkg"]} 的边框文件，保存到 {out_dir} …')
    t0 = time.time()
    r = export(adb, serial, c, out_dir)
    if r:
        zpath, n, total = r
        out()
        out(f'完成：{n} 个文件，{gb(total)}，用时 {int(time.time() - t0)} 秒')
        out(f'压缩包位置：{zpath}')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        out('已取消')
    except Exception as ex:
        out(f'出错：{ex}')
    if getattr(sys, 'frozen', False):
        input('\n按回车键关闭…')
