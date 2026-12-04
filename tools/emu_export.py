"""影之诗数据导出（模拟器版，一代主战者补充）：在电脑上运行，经 adb 把安卓模拟器里怀旧服（初代）数据包里
上次没导出来的几样文件拉出来打成 zip，给换皮工具的「一代主战者」数据包补齐用：
  * 初代 4～8 号主战者（罗文、露娜、尤里亚斯、伊莉丝、伊昂）的语音 vo_0X001_*（上次按 vo_4_ 去找，漏了）
  * 月影（500405）的语音 vo_500405_*
  * 赛马娘联动主战者（3601～3608、3617）的模型 ui_chr*（一代里是 3D 主战者，模型不叫 ui_class_*）
只读，不改动模拟器里的任何东西。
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
# 各家模拟器常用的 adb 端口
PORTS = ([16384 + 32 * i for i in range(8)] + [7555]            # MuMu 12 / MuMu 6
         + [5555 + 2 * i for i in range(6)]                     # 雷电、蓝叠（部分版本）
         + [5565, 5575, 5585]                                   # 蓝叠多开
         + [62001] + [62025 + i for i in range(4)]              # 夜神
         + [21503 + 10 * i for i in range(4)])                  # 逍遥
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
    """同一台模拟器常常通过好几个端口连上（127.0.0.1:16384、emulator-5554……），按设备序列号去重。"""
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
                break                     # 连上一个就够了，不再试别的端口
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


# ------------------------------------------------------------------ 只导出主战者相关的文件
# 通用规则（不认识的游戏）：路径里带这些词的算主战者相关
LEADER_WORDS = ('leader', 'skin', 'chara', 'class')
# 资源索引类的小文件：用来对照文件名
INDEX_RE = re.compile(r'(?i)(meta|manifest|catalog|version|index|\.db$|\.sqlite$|\.json$|\.xml$|\.txt$|\.csv$)')
INDEX_MAX = 64 * 1024 * 1024

# 怀旧服（网易 Worlds Beyond 里的 files/wizard1_d，就是初代影之诗）：按 manifest.db 里的资源名精确挑
CLASSIC_DIR = '/wizard1_d/'
CLASSIC_LEADER_RE = re.compile(
    r'^(ui_class_skin_|ui_class_\d|ui_class_select|ui_log_class|ui_thumbnail_leader|ui_leader_|'
    r'effect_skn_class_|master_leader_skin|master_leaderskin|master_class_chara|master_classcharanametext|'
    r'master_emote_chara_)')
CLASSIC_VOICE_RE = re.compile(r'^vo_0*(\d{1,6})_')       # 主战者语音 vo_<主战者编号>_xxx_yyy（卡牌语音是 9 位编号）

LS_LINE = re.compile(r'^-\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\d{4}-\d\d-\d\d\s+\d\d:\d\d(?::\d\d(?:\.\d+)?)?\s+(?:[+-]\d{4}\s+)?(.+)$')


def list_files(adb, serial, pkg, roots):
    """模拟器里 pkg 的所有文件：[(相对 /sdcard 的路径, 大小)]。用 ls -lR 列（比 find + stat 稳），解析不了再退回 find。"""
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
    local = os.path.join(tempfile.gettempdir(), 'svexport_manifest.db')
    adb.run('pull', f'/sdcard/{m}', local, serial=serial, timeout=300)
    try:
        con = sqlite3.connect(local)
        kv = dict(con.execute('select k, v from t'))
        con.close()
        return kv
    except Exception as ex:
        out(f'  读不了怀旧服的资源索引（{ex}），改用通用规则')
        return None
    finally:
        try:
            os.remove(local)
        except OSError:
            pass


# 这次要补的文件（相对 files/wizard1_d/；a/ 下是资源包，v/ 下是语音，s/ 下是音效），shell 通配符
# 2026-12-01：画面上的专属进化资源（effect_skn_class_*、进化后形态立绘、赛马娘 3D 模型）之前都导出过了，
# 还缺豪华皮肤（3301 起）进化时的专属音效 se_<编号>_000_evo，以及赛马娘的专属战场框 encampment_uma
# 2026-12-01 第二次：巴巴洛丝（4602）的全部资源（查进化少的那个音效），所有名字带 evo/evol 的音效和特效
# （通用的主战者进化音效 se_btl_other_evo_1 等），豪华皮肤的专属进化特效，以及一代卡组横幅 ui_btn_deck_*
# 2026-12-01 第三次：进化特效引用的公共特效贴图/材质包 effect_ef_*（605 个）和场景贴图包 effect_sp_*（159 个）。
# 赛马娘（如东海帝王 3602）独立的进化特效包没带贴图，要从这里取；豪华皮肤的专属进化特效同理
# 2026-12-01 第五次：一代卡背（换皮工具加「卡背替换」）：卡背本体 card_sleeve_*（贴图、材质、遮罩、动态卡背，约 420MB）、
# 卡背主数据 master_sleeve_*、卡背名字/分类/系列文本
WANTS = ('a/card_sleeve_*', 'a/master_sleeve_*', 'a/master_sleevenametext*', 'a/master_sleevecategorytext*',
         'a/master_sleeveseriestext*')
WANT_DESC = '一代卡背（卡背本体、卡背主数据和名字表）'
WHAT = '一代卡背'


def want_key(key):
    """资源索引里的名字（a/ 下的不带目录，语音是 v/vo_…）是不是这次要的。"""
    import fnmatch
    return any(fnmatch.fnmatch(key, w[2:] if w.startswith('a/') else w) for w in WANTS)


def pick_classic(files, kv):
    """怀旧服：挑出 WANTS 里的文件。文件按名字或按哈希存放都能认。"""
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
    return picked, [], 1


def pick_leader(files):
    """通用规则：返回 (主战者相关的, 资源索引类的)。"""
    leader = [f for f in files if any(w in f[0].lower() for w in LEADER_WORDS)]
    lset = {f[0] for f in leader}
    index = [f for f in files if f[0] not in lset and f[1] <= INDEX_MAX and INDEX_RE.search(f[0].rsplit('/', 1)[-1])]
    return leader, index


def dir_summary(files):
    """各目录的文件数和大小（写进清单开头，方便核对有没有列全）。"""
    c, sz = {}, {}
    for p, s in files:
        d = p.rsplit('/', 1)[0]
        c[d] = c.get(d, 0) + 1
        sz[d] = sz.get(d, 0) + s
    return [f'{c[d]:>7} 个  {gb(sz[d]):>10}  {d}' for d in sorted(c, key=lambda x: -sz[x])]


# ------------------------------------------------------------------ 导出
def export_tar(adb, serial, paths, zpath, extra):
    """把 paths（相对 /sdcard）在模拟器里用 tar 打成流，边收边写进 zip。extra：{zip 里的名字: 文本}。
    返回 (文件数, 字节数)；模拟器没有 tar 时抛 RuntimeError。"""
    if 'tar' not in adb.shell(serial, 'command -v tar || which tar'):
        raise RuntimeError('模拟器里没有 tar')
    lst = os.path.join(tempfile.gettempdir(), 'svexport_list.txt')
    with open(lst, 'w', encoding='utf-8', newline='\n') as fp:
        fp.write('\n'.join(paths) + '\n')
    remote = '/data/local/tmp/svexport_list.txt'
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
    """退路：逐个 adb pull 到临时目录再打包（临时多占一份空间）。"""
    tmp = tempfile.mkdtemp(prefix='svexport_', dir=os.path.dirname(zpath))
    n = total = 0
    try:
        with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
            for i, rel in enumerate(paths):
                dst = os.path.join(tmp, *rel.split('/'))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                print(f'\r  正在拉取 {i + 1} / {len(paths)} 个文件   ', end='', flush=True)
                code, o, e = adb.run('pull', f'/sdcard/{rel}', dst, serial=serial, timeout=3600)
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
    for r in roots:                                  # 先直接找：怀旧服的资源按名字放在 files/wizard1_d/a、v 下
        base = f'{r}/{pkg}/files/wizard1_d'
        o = adb.shell(serial, f'cd /sdcard/{base} 2>/dev/null && ls -l {" ".join(WANTS)} 2>/dev/null', timeout=300)
        for ln in o.splitlines():
            m = LS_LINE.match(ln.strip())
            if m:
                files.append((f'{base}/{m.group(2).strip()}', int(m.group(1))))
        if files:
            out(f'  在 {base} 下直接找到 {len(files)} 个要补的文件')
            break
    files = list(dict.fromkeys(files))               # 几个通配符会匹配到同一个文件，去重
    direct = bool(files)
    if not files:
        out('  直接没找到，改为列出全部文件、按资源索引查找（要几分钟）…')
        files = list_files(adb, serial, pkg, roots)
    if not files:
        out('没有列出任何文件（可能是模拟器的系统太老，find / stat 不支持）。')
        return None
    if direct:
        leader, index, rule = files, [], f'怀旧服（wizard1_d）：{WANT_DESC}'
    else:
        kv = classic_manifest(adb, serial, files)
        if not kv:
            out('  没有找到怀旧服（wizard1_d）的数据。请确认选的是下载过怀旧服数据的那个应用。')
            return None
        leader, index, nid = pick_classic(files, kv)
        rule = f'怀旧服（wizard1_d）：{WANT_DESC}（按资源索引）'
    out(f'  {rule}')
    out(f'  共 {len(files)} 个文件（{gb(sum(s for _, s in files))}）；'
        f'要导出的 {len(leader)} 个（{gb(sum(s for _, s in leader))}）')
    if not leader:
        out('  怀旧服数据里没有这些文件（可能还没下载到：在怀旧服里进一次对战或主战者选择界面再试），只导出文件清单。')
    picked = leader + index
    need = sum(s for _, s in picked)
    os.makedirs(out_dir, exist_ok=True)
    free = shutil.disk_usage(out_dir).free
    if free < need * 1.05 + 200e6:
        out(f'电脑上剩余空间不够：要导出约 {gb(need)}，{out_dir} 所在的盘只剩 {gb(free)}。')
        return None
    stamp = time.strftime('%Y%m%d-%H%M%S')
    zpath = os.path.join(out_dir, f'{pkg}_{WHAT}_{stamp}.zip')
    model = adb.shell(serial, 'getprop ro.product.model').strip()
    rel = adb.shell(serial, 'getprop ro.build.version.release').strip()
    head = [f'影之诗数据导出（模拟器版，{WHAT}）  {time.strftime("%Y-%m-%d %H:%M:%S")}',
            f'设备：{serial}  {model}  安卓 {rel}',
            f'应用：{KNOWN.get(pkg, "")}  {pkg}  版本 {c["version"] or "?"}',
            f'筛选：{rule}；导出 {len(leader)} 个',
            '说明：只看 Android/data、Android/obb、Android/media；应用私有目录（/data/data）读不到。', '']
    sel = {p for p, _ in picked}
    full = head + ['各目录：'] + dir_summary(files) + ['', '完整文件清单（* = 已导出）：'] + [f'{"*" if p in sel else " "} {s:>12}  {p}' for p, s in files]
    extra = {'清单.txt': '\n'.join(full)}
    paths = [p for p, _ in picked]
    if not paths:
        out('  连资源索引类的文件也没有，只导出文件清单。')
        with zipfile.ZipFile(zpath, 'w') as zf:
            for name, text in extra.items():
                zf.writestr(name, text)
        return zpath, 0, 0
    try:
        n, total = export_tar(adb, serial, paths, zpath, extra)
    except Exception as ex:
        out(f'  用 tar 打包失败（{ex}），改用逐个 adb pull …')
        if os.path.exists(zpath):
            os.remove(zpath)
        n, total = export_pull(adb, serial, paths, zpath, extra)
    return zpath, n, total


# ------------------------------------------------------------------ 主流程
def ask(prompt, n):
    while True:
        s = input(prompt).strip()
        if s.isdigit() and 1 <= int(s) <= n:
            return int(s) - 1
        out(f'请输入 1 到 {n} 之间的数字')


def main():
    out(f'影之诗数据导出（模拟器版，{WHAT}）')
    out(f'把安卓模拟器里怀旧服（初代）的{WANT_DESC}打包成 zip（一代主战者数据包补齐用）。只读，不改动模拟器里的任何东西。请先打开模拟器并等它开机完成。')
    out()
    adbs = find_adbs()
    if not adbs:
        out('没有找到 adb：请确认模拟器已经安装并打开（MuMu、雷电、蓝叠、夜神、逍遥都可以）。')
        return
    adb = Adb(adbs[0])
    out(f'使用 adb：{adb.exe}')
    devs = connect(adb)
    if not devs:
        out('连不上模拟器：请确认模拟器已经开机，并在模拟器设置里打开了「ADB 调试」（部分模拟器默认关闭）。')
        return
    if len(devs) > 1:
        for i, d in enumerate(devs):
            out(f'  {i + 1}. {d}  {adb.shell(d, "getprop ro.product.model").strip()}')
        serial = devs[ask('有多个模拟器，选哪个？输入编号：', len(devs))]
    else:
        serial = devs[0]
    rel = adb.shell(serial, 'getprop ro.build.version.release').strip()
    out(f'已连接：{serial}（安卓 {rel}）')
    out('正在扫描…')
    cands = [c for c in scan(adb, serial) if c['bytes'] > 0]
    if not cands:
        out('没有找到影之诗相关的数据（Android/data、obb、media 下没有 shadowverse / cygames / yzs 相关的目录）。')
        return
    out()
    for i, c in enumerate(cands):
        where = '、'.join(f'{r.split("/")[1]} {gb(s)}' for r, s in c['sizes'].items())
        out(f'  {i + 1}. {c["pkg"]}  {KNOWN.get(c["pkg"], "")}  {"v" + c["version"] if c["version"] else ""}')
        out(f'     共 {gb(c["bytes"])}（{where}）{"" if c["installed"] else "  [应用已卸载，只剩数据]"}')
    c = cands[ask('要导出哪个？输入编号：', len(cands))] if len(cands) > 1 else cands[0]
    base = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))
    out_dir = os.path.join(base, '影之诗数据导出')
    out(f'开始导出 {c["pkg"]} 的{WANT_DESC}，保存到 {out_dir} …')
    t0 = time.time()
    r = export(adb, serial, c, out_dir)
    if r:
        zpath, n, total = r
        out()
        out(f'完成：{n} 个文件，{gb(total)}，用时 {int(time.time() - t0)} 秒')
        out(f'文件：{zpath}')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        out('已取消')
    except Exception as ex:
        out(f'出错：{ex}')
    if getattr(sys, 'frozen', False):
        input('\n按回车键关闭…')
