"""手机版入口：在 App 进程里启动电脑版的本地界面服务（svwb_skinswap.server），App 用内置浏览器打开。

电脑版里只有 Windows 才有的部分，这里换成手机版的做法：
- 游戏文件读写：经 Shizuku 文件服务（svfs.ShizukuFS）；
- 游戏是否在运行：Shizuku 以 shell 身份执行 pidof；
- 游戏目录：自动扫描 Android/data 下的影之诗（国服 com.netease.yzs 优先，也认其它包名和双开用户），不用选；
- 不检查/下载电脑版 exe 的更新，不弹电脑版的更新公告，不打开资源管理器。
"""
import os
import re
import threading

from svmobile import GAME_DIR, GameFs, glist

PKG = 'com.netease.yzs'
PREFERRED_PORT = 47321
PKG_WORDS = re.compile(r'(?i)yzs|shadowverse|cygames')

_started = {}
_current = {'pkg': PKG}


def _pkg_of(path):
    m = re.search(r'/Android/data/([^/]+)', str(path))
    return m.group(1) if m else PKG


def _running(*_a, **_k):
    return '影之诗' if GameFs.isRunning(_current['pkg']) else None


def scan_game_dirs():
    """手机上找影之诗：各用户（主用户 0、应用双开 999 等）的 Android/data 下，包名带 yzs / shadowverse / cygames、
    files（或 files/Persistent）里有 meta 和 dat 的。国服 com.netease.yzs、主用户排前面。"""
    from svwb_skinswap import core
    users = ['0']
    try:
        users += sorted({n for d, _, _, n in (glist('/storage/emulated') or []) if d and n.isdigit() and n != '0'})
    except Exception:
        pass
    found = []
    for u in users:
        root = f'/storage/emulated/{u}/Android/data'
        try:
            names = [n for d, _, _, n in (glist(root) or []) if d and PKG_WORDS.search(n)]
        except Exception:
            names = []
        for n in sorted(names, key=lambda n: (n != PKG, n)):
            p = f'{root}/{n}/files'
            try:
                if core.find_persistent(p):
                    found.append(p)
            except Exception:
                pass
    if not found:
        try:
            if core.find_persistent(GAME_DIR):
                found.append(GAME_DIR)
        except Exception:
            pass
    return found


def _patch(server, core, fps, data_dir):
    server.game_running = _running
    # 备份另存一份到游戏数据目录旁边（Android/data/<游戏包名>/svtoolbox_backup/）：卸载工具不会删，卸载游戏才跟着删
    core.MIRROR = lambda persist, key: f'{os.path.dirname(persist.rstrip("/"))}/svtoolbox_backup/{key}'
    core.game_running = _running
    fps.game_running = lambda game_dir=None: bool(GameFs.isRunning(PKG))
    fps.DATA_DIR = os.path.join(data_dir, 'fps120')
    server.detect_game_dirs = lambda: scan_game_dirs() or [GAME_DIR]

    B = server.Backend
    _orig_set = B.set_game_dir

    def set_game_dir(self, path, *a, **k):
        p = str(path).strip().strip('"')
        if p and GameFs.list(p) is not None and not core.find_persistent(p):
            raise server.ApiError('这个位置没有影之诗的游戏资源（应有 meta 文件和 dat 文件夹）。'
                                  '请先打开游戏、登录并等资源下载完，再回来点「重新扫描」')
        st = _orig_set(self, path, *a, **k)
        _current['pkg'] = _pkg_of(path)            # 检测“游戏是否在运行”看实际用的那个应用
        return st
    B.set_game_dir = set_game_dir
    B.check_app_update = lambda self, auto=False: None
    B._init_whats_new = lambda self: None

    def browse(self):
        """手机上没有选文件夹的对话框：重新扫描，用找到的第一个。"""
        dirs = scan_game_dirs()
        if not dirs:
            raise server.ApiError('手机上没有找到影之诗的游戏资源。请先打开游戏、登录并等资源下载完，再回来点「重新扫描」')
        return {'path': dirs[0], 'state': self.set_game_dir(dirs[0], auto_check=False)}

    def open_path(self, what):
        raise server.ApiError('手机版不能打开文件夹或网页，请在电脑上查看')

    def can_install(self):
        return False, '手机版不能自动更新，请装新版 APK'

    def _scan_phone_packs(ext):
        """经 Shizuku 扫描手机下载与常见网盘目录里的 .svpack / .svsleeve，按修改时间倒序返回 [(路径, 大小)]。"""
        roots = [
            '/storage/emulated/0/Download',
            '/storage/emulated/0/Download/QQ',
            '/storage/emulated/0/Download/WeiXin',
            '/storage/emulated/0/Download/BaiduNetdisk',
            '/storage/emulated/0/Documents',
            '/storage/emulated/0/Android/data/com.tencent.mobileqq/Tencent/QQfile_recv',
            '/storage/emulated/0/Android/data/com.tencent.mm/MicroMsg/Download',
            '/storage/emulated/0',
            os.path.dirname(data_dir.rstrip('/')),
        ]
        found = []
        seen = set()
        for r in roots:
            try:
                ents = glist(r) or []
            except Exception:
                continue
            for is_dir, size, mtime, name in ents:
                if not is_dir and name.lower().endswith(ext) and size > 0:
                    full = f'{r}/{name}'
                    if full not in seen:
                        seen.add(full)
                        found.append((mtime, size, full))
        found.sort(reverse=True)
        return [(full, size) for _, size, full in found]

    _orig_import_classic = B.import_classic
    _orig_import_sleeve1 = B.import_sleeve1

    def _android_import_pack(self, ext, label, sub_dir, prefix, cfg_key, orig_fn, activate_fn, path=None):
        import time
        from svmobile import gopen
        if path:
            return orig_fn(self, path)
        hits = _scan_phone_packs(ext)
        if not hits:
            raise server.ApiError(
                f'未在手机「Download（下载）」等常见目录找到 {ext} 文件。\n'
                f'请先把电脑上的{label}（{ext}）传到手机「下载（Download）」文件夹后，再点导入。'
            )
        src_path, total = hits[0]
        cur = self.cfg.get(cfg_key) or ''

        def fn():
            dst_dir = os.path.join(self.data_dir, sub_dir)
            os.makedirs(dst_dir, exist_ok=True)
            stamp = time.strftime('%Y%m%d-%H%M%S')
            dst = os.path.join(dst_dir, f'{prefix}-{stamp}{ext}')
            tmp = dst + '.tmp'
            done = 0
            self._progress(0, total, f'正在读取手机数据包 {os.path.basename(src_path)}…')
            with gopen(src_path, 'rb') as fi, open(tmp, 'wb') as fo:
                while True:
                    b = fi.read(8 << 20)
                    if not b:
                        break
                    fo.write(b)
                    done += len(b)
                    self._progress(done, total, f'正在复制数据包 {done >> 20} / {max(1, total >> 20)} MB')
            os.replace(tmp, dst)
            try:
                return activate_fn(self, dst, cur)
            except Exception:
                try:
                    os.remove(dst)
                except OSError:
                    pass
                raise

        return self._start_task('import', '导入数据包', fn)

    def import_classic(self, path=None):
        return _android_import_pack(self, '.svpack', '一代主战者数据包', 'classic', 'classic', 'classic_pack', _orig_import_classic, B._activate_classic, path)

    def import_sleeve1(self, path=None):
        return _android_import_pack(self, '.svsleeve', '一代卡背数据包', 'sleeve1', 'sleeve1', 'sleeve1_pack', _orig_import_sleeve1, B._activate_sleeve1, path)

    def diag(self):
        import svdiag
        return svdiag.report(self)

    B.browse = browse
    B.diag = diag
    B.open_path = open_path
    B.can_install = can_install
    B.import_classic = import_classic
    B.import_sleeve1 = import_sleeve1


def _phone_web(src, data_dir):
    """把网页复制一份，说明文字里的“电脑”改成“手机”（竖屏排版由 app.css 里的窄屏规则负责）。"""
    import shutil
    dst = os.path.join(data_dir, 'web')
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    p = os.path.join(dst, 'index.html')
    with open(p, encoding='utf-8') as fp:
        html = fp.read()
    html = html.replace('你的电脑上', '你的手机上').replace('你电脑上', '你手机上').replace('点右边的', '点下面的')
    # 目录对话框：手机上是自动扫描，「浏览…」改成「重新扫描」
    html = html.replace('<h2 id="dirTitle">选择影之诗的安装目录</h2>', '<h2 id="dirTitle">影之诗的游戏资源位置</h2>')
    html = html.replace('选择包含 <code>…_Data</code> 文件夹的那一层，例如 <code>E:\\shadowverse</code>。',
                        '工具会自动在手机的 Android/data 下查找影之诗（需要先打开过游戏、资源下载完）。'
                        '找到的位置在下面，点一下就能用；没找到可以点「重新扫描」。')
    html = html.replace('<use href="#i-folder"/></svg>浏览…</button>', '<use href="#i-refresh"/></svg>重新扫描</button>')
    html = html.replace('content="width=device-width, initial-scale=1"',
                        'content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no"')
    with open(p, 'w', encoding='utf-8') as fp:
        fp.write(html)
    return dst


def start(data_dir):
    """启动界面服务，返回端口号（重复调用直接返回已启动的端口）。"""
    if _started.get('port'):
        return _started['port']
    if not GameFs.ready() and not GameFs.bind(10000):
        raise RuntimeError('Shizuku 文件服务没有启动')
    import svfs
    svfs.install()
    import svwebp
    webp_fallback = svwebp.install()     # Pillow 读不了 WebP 时交给安卓系统解码（一代数据包、赛马娘数据都是 WebP）
    from svwb_skinswap import core, fps, server
    os.makedirs(data_dir, exist_ok=True)
    _patch(server, core, fps, data_dir)

    try:
        httpd = server.Server(('127.0.0.1', PREFERRED_PORT), server.Handler)
    except OSError:
        httpd = server.Server(('127.0.0.1', 0), server.Handler)
    port = httpd.server_address[1]
    backend = server.Backend(data_dir)
    backend.httpd, backend.port = httpd, port
    server.Handler.backend = backend
    server.Handler.web_dir = _phone_web(os.path.join(server.resource_dir(), 'web'), data_dir)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    backend.log(f'{server.APP_NAME} 手机版已启动（工具核心 v{server.VERSION}）', 'info')
    # 环境自检（2026-12-05 加）：日志里有这一行就说明是修好 numpy / WebP 之后的 App
    try:
        import numpy
        numpy.zeros(4).sum()
        np_msg, np_ok = 'numpy 正常', True
    except Exception as ex:
        np_msg, np_ok = 'numpy 加载失败：' + (str(ex).strip().splitlines() or ['?'])[-1][:160], False
    backend.log(f'手机环境自检：{np_msg}；WebP 图片：{"用安卓系统解码" if webp_fallback else "Pillow 自带支持"}',
                'info' if np_ok else 'error')
    try:
        dirs = scan_game_dirs()
        if dirs:
            backend.log('自动找到影之诗：' + '、'.join(dirs), 'info')
        backend.set_game_dir(dirs[0] if dirs else GAME_DIR, auto_check=True)
    except Exception as ex:
        backend.game_error = str(ex)
        backend.log(str(ex), 'error')
    _started['port'] = port
    _started['backend'] = backend
    return port


def busy():
    """正在替换/还原（App 退到后台时别让系统杀掉）。"""
    b = _started.get('backend')
    return bool(b and b.task)
