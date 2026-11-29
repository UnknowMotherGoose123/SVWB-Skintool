"""手机版入口：在 App 进程里启动电脑版的本地界面服务（svwb_skinswap.server），App 用内置浏览器打开。

电脑版里只有 Windows 才有的部分，这里换成手机版的做法：
- 游戏文件读写：经 Shizuku 文件服务（svfs.ShizukuFS）；
- 游戏是否在运行：Shizuku 以 shell 身份执行 pidof；
- 游戏目录固定是 Android/data/com.netease.yzs/files，不用选；
- 不检查/下载电脑版 exe 的更新，不弹电脑版的更新公告，不打开资源管理器。
"""
import os
import threading

from svmobile import GAME_DIR, GameFs

PKG = 'com.netease.yzs'
PREFERRED_PORT = 47321

_started = {}


def _running(*_a, **_k):
    return '影之诗' if GameFs.isRunning(PKG) else None


def _patch(server, core, fps, data_dir):
    server.game_running = _running
    core.game_running = _running
    fps.game_running = lambda game_dir=None: bool(GameFs.isRunning(PKG))
    fps.DATA_DIR = os.path.join(data_dir, 'fps120')
    server.detect_game_dirs = lambda: [GAME_DIR]

    B = server.Backend
    B.check_app_update = lambda self, auto=False: None
    B._init_whats_new = lambda self: None

    def browse(self):
        return {'path': GAME_DIR, 'state': self.set_game_dir(GAME_DIR, auto_check=False)}

    def open_path(self, what):
        raise server.ApiError('手机版不能打开文件夹或网页，请在电脑上查看')

    def can_install(self):
        return False, '手机版不能自动更新，请装新版 APK'

    B.browse = browse
    B.open_path = open_path
    B.can_install = can_install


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
    try:
        backend.set_game_dir(GAME_DIR, auto_check=True)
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
