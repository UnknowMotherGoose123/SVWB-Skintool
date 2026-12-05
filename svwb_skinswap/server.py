"""本地界面服务：Python 标准库 HTTP 服务 + Edge 应用窗口（无边框浏览器窗口）。

    python -m svwb_skinswap [--game DIR] [--port N] [--web-dir DIR] [--data-dir DIR] [--demo] [--no-browser]

--demo：只读演示模式，替换/还原只模拟进度，不写任何游戏文件（界面开发用）。
"""
import argparse
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import fps, fps_intl, updates
from . import classic
from . import sleeve1
from . import thirdmod
from . import gamefs
from . import hotfix
from . import hotfix_intl
from .core import (
    SkinSwapper, detect_game_dirs, find_persistent, game_running,
    norm_faces, norm_styles, norm_parts, norm_custom_cards, custom_cards_sig, norm_foil_scenes,
    FOIL_SCENE_LABELS, swap_list, swap_record, PART_KEYS, SLEEVE_PARTS,
)

APP_ID = 'svwb-skinswap'
APP_NAME = '影之诗工具箱'
VERSION = '2.3.8'
# 一代主战者（怀旧服）功能：发版默认隐藏入口；用户自用版需要打开（当前安装的 exe 里是 True）
CLASSIC_ENABLED = True
PREFERRED_PORT = 47321
CLS_RANK = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7, 99: 8, 0: 9}
# 显式指定 MIME，避免 Windows 注册表把 .js/.css 映射错导致页面加载失败
STATIC_TYPES = {
    '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
    '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml; charset=utf-8',
    '.png': 'image/png', '.webp': 'image/webp', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.gif': 'image/gif', '.ico': 'image/x-icon', '.woff2': 'font/woff2', '.woff': 'font/woff',
    '.ttf': 'font/ttf', '.otf': 'font/otf', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg',
}


# ======================================================================= paths
def resource_dir():
    if getattr(sys, 'frozen', False):
        return os.path.join(sys._MEIPASS, 'svwb_skinswap')
    return os.path.dirname(os.path.abspath(__file__))


def app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _writable(d):
    try:
        os.makedirs(d, exist_ok=True)
        test = os.path.join(d, '.write_test')
        with open(test, 'w') as fp:
            fp.write('ok')
        os.remove(test)
        return True
    except OSError:
        return False


def pick_data_dir():
    """数据目录（设置、替换记录、图片缓存、窗口配置）。
    默认 %LOCALAPPDATA%\\SVWBSkinSwap：exe 换位置/放桌面都不会丢替换记录，也不会在桌面生成杂物；
    如果程序旁边已经有 data 文件夹，就用它（便携模式）。"""
    portable = os.path.join(app_dir(), 'data')
    if os.path.isdir(portable) and _writable(portable):
        return portable
    alt = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'SVWBSkinSwap')
    if _writable(alt):
        return alt
    _writable(portable)
    return portable


def _free_gb(path):
    try:
        import shutil
        return shutil.disk_usage(path).free / 2 ** 30
    except OSError:
        return None


def _drive_of(path):
    d = os.path.splitdrive(os.path.abspath(path))[0]
    return f'{d.rstrip(":")} 盘' if d else path


LOW_SPACE_GB = 2.0          # 临时目录 / 数据目录所在盘剩余空间低于这个就在界面顶部提示


def check_components():
    """真正调用一次用到的原生组件。单文件 exe 每次启动都把它们解压到临时目录，C 盘满了会解压不全，
    之后替换时一堆「No module named 'etcpak._etcpak_none'」（2026-12-04 用户朋友的日志：87 项全部失败）。
    返回有问题的组件说明列表。"""
    bad = []
    try:
        from PIL import Image
        from .texfit import encode_image
        encode_image(Image.new('RGBA', (4, 4)), 12)          # DXT5 → etcpak
    except Exception as ex:
        bad.append(f'贴图编码（{ex}）')
    try:
        import xxhash
        xxhash.xxh64(b'x').intdigest()
    except Exception as ex:
        bad.append(f'xxhash（{ex}）')
    try:
        import numpy
        import numpy.fft
        numpy.fft.rfft(numpy.zeros(8))
    except Exception as ex:
        bad.append(f'numpy（{ex}）')
    return bad


# ======================================================================= backend
class ApiError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


class Backend:
    def __init__(self, data_dir, demo=False):
        self.data_dir = data_dir
        self.cfg_path = os.path.join(data_dir, 'config.json')
        self.cache_dir = os.path.join(data_dir, 'cache')
        self.demo = demo
        self.lock = threading.RLock()
        self.cfg = self._load_cfg()
        cp = self.cfg.get('classic_pack')
        if cp and os.path.isfile(cp):
            self._clean_classic_dir(cp)          # 上次换数据包时没删掉的旧包（当时还被打开着）
        self.sw = None
        self.game_error = None
        self.skins = []
        self.skins_ver = 0
        self.loading = False
        self.task = None
        self.result = None
        self.result_seq = 0
        self.logs = deque(maxlen=1500)
        self.log_seq = 0
        self.log_file = os.path.join(self.data_dir, 'recent.log')
        self.running = None
        self.img_locks = {}
        self.prewarm = {'done': 0, 'total': 0}
        self.demo_applied = []
        self.health = None          # 最近一次检查：{'need': bool, 'reason': str, 'time': ts}
        self.meta_info = None       # 资源索引是否被游戏重置：{'broken','needGb','canRestore'}
        self.env_problem = None     # 运行环境的问题（组件没解压全、磁盘快满）：{'level','text'}，界面顶部提示
        self.last_seen = time.time()
        self.bye_at = None
        self.quit_event = threading.Event()
        self.app_update = None      # 工具新版本检查结果
        self.app_update_checking = False
        self.httpd = None           # main() 里设置；自动更新重启前要先关掉它让出端口
        self.port = None
        self.fps = None            # 120 帧补丁状态（读游戏文件，只在需要时刷新）
        self.found_dirs = None     # 电脑上找到的 {'cn': 国服目录, 'intl': 国际服目录}（后台扫一次）
        if not demo and os.name == 'nt':
            threading.Thread(target=self._found_dirs, daemon=True).start()
        # 免模拟器启动：MuMu 合作版的启动器（launcher.exe）路径，找不到为 None（手机版也是 None）
        try:
            self.launcher = find_launcher(self.cfg.get('launcher_path')) if os.name == 'nt' and not demo else None
        except Exception:
            self.launcher = None
        self.whats_new = None       # 刚升级过：这次要弹出的更新公告
        if not demo and os.name == 'nt':
            threading.Thread(target=self._check_env, daemon=True).start()
        threading.Thread(target=self._watch_game, daemon=True).start()
        if not demo:
            t = threading.Timer(3.0, lambda: self.check_app_update(auto=True))
            t.daemon = True
            t.start()
            self._init_whats_new()

    def _init_whats_new(self):
        """工具升级后（自动更新或手动换了 exe）第一次打开：从 GitHub 取这几版的更新说明，界面弹出公告。
        全新安装（还没有配置文件）不弹。"""
        last = self.cfg.get('last_version') or ''
        if last == VERSION:
            return
        cur = updates.parse_version(VERSION)
        upgraded = (updates.parse_version(last) < cur) if last else os.path.exists(self.cfg_path)
        try:
            self.cfg['last_version'] = VERSION
            self._save_cfg()
        except OSError:
            pass
        if not upgraded:
            return

        def run():
            try:
                notes = updates.release_notes(last, VERSION, f'Shadowverse-Toolbox/{VERSION}')
            except Exception as ex:
                self.log(f'取更新说明失败：{ex}', 'debug')
                return
            notes = [n for n in notes if n.get('notes')]
            if notes:
                with self.lock:
                    self.whats_new = {'from': last, 'to': VERSION, 'notes': notes}
                self.log(f'已更新到 v{VERSION}' + (f'（之前是 v{last}）' if last else ''), 'ok')

        threading.Thread(target=run, daemon=True).start()

    def diag(self):
        """只读的诊断报告（手机版由 svapp 换成真正的实现）。"""
        raise ApiError('电脑版没有诊断功能')

    def ack_whats_new(self):
        with self.lock:
            self.whats_new = None
        return self.state()

    # ------------------------------------------------------------ config / log
    def _load_cfg(self):
        cfg = {'game_dir': '', 'auto_rescan': True, 'swaps': []}
        try:
            with open(self.cfg_path, encoding='utf-8') as fp:
                cfg.update(json.load(fp))
        except Exception:
            pass
        if not cfg.get('parts_home'):
            for x in cfg.get('swaps', []):
                if len(x) > 2 and isinstance(x[2], list) and 'other' in x[2] and 'home' not in x[2]:
                    x[2].append('home')
            cfg['parts_home'] = 1
        cfg['swaps'] = [swap_record(*x) for x in swap_list(cfg.get('swaps', []))]
        return cfg

    def _save_cfg(self):
        os.makedirs(self.data_dir, exist_ok=True)
        tmp = self.cfg_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fp:
            json.dump(self.cfg, fp, ensure_ascii=False, indent=1)
        os.replace(tmp, self.cfg_path)

    def _append_log_file(self, line):
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            if os.path.exists(self.log_file) and os.path.getsize(self.log_file) > 2 * 1024 * 1024:
                prev = self.log_file + '.old'
                try:
                    os.replace(self.log_file, prev)
                except OSError:
                    pass
            with open(self.log_file, 'a', encoding='utf-8') as fp:
                fp.write(line + '\n')
        except OSError:
            pass

    def log(self, text, level='info'):
        ts = time.strftime('%H:%M:%S')
        full_ts = time.strftime('%Y-%m-%d %H:%M:%S')
        with self.lock:
            self.log_seq += 1
            self.logs.append({'seq': self.log_seq, 't': ts, 'level': level, 'text': text})
            self._append_log_file(f'[{full_ts}] [{level}] {text}')
        try:
            print(f'[{level}] {text}', flush=True)
        except Exception:
            pass

    def export_logs(self):
        """导出最近日志文本（包含环境摘要、当前会话内存日志与磁盘历史日志尾部）。"""
        import platform
        with self.lock:
            mem = list(self.logs)
            game_dir = self.cfg.get('game_dir') or ''
            sw = self.sw
            applied = len(sw.state.get('applied') or []) if sw else 0
            swaps = len(self.cfg.get('swaps') or [])
            last_stats = dict(getattr(sw, 'last_stats', None) or {}) if sw else {}
        hdr = [
            f'=== {APP_NAME} v{VERSION} 日志导出 ===',
            f'导出时间: {time.strftime("%Y-%m-%d %H:%M:%S")}',
            f'系统平台: {platform.platform()} ({os.name})',
            f'数据目录: {self.data_dir}',
            f'游戏目录: {game_dir or "（未设置）"}',
            f'方案统计: 待应用换皮 {swaps} 组 / 已应用 {applied} 组',
        ]
        if last_stats:
            hdr.append(f'最近一次替换统计: {json.dumps(last_stats, ensure_ascii=False)}')
        parts = ['\n'.join(hdr)]
        hist_lines = []
        for p in (self.log_file + '.old', self.log_file, os.path.join(self.data_dir, 'app.log')):
            if os.path.isfile(p):
                try:
                    with open(p, 'r', encoding='utf-8', errors='replace') as fp:
                        tail = deque(fp, maxlen=1200)
                    if tail:
                        hist_lines.append(f'--- 文件 {os.path.basename(p)} (最近 {len(tail)} 行) ---')
                        hist_lines.extend(line.rstrip('\r\n') for line in tail)
                except OSError:
                    pass
        if hist_lines:
            parts.append('\n'.join(hist_lines))
        mem_lines = ['--- 当前会话日志 ---'] + [
            f'[{x["t"]}] [{x["level"]}] {x["text"]}' for x in mem
        ]
        parts.append('\n'.join(mem_lines))
        return '\n\n'.join(parts) + '\n'

    def _watch_game(self):
        while not self.quit_event.is_set():
            name = None if self.demo else game_running()
            with self.lock:
                exited = False
                if name != self.running:
                    exited = bool(self.running) and not name
                    self.running = name
                    if name:
                        busy = bool(self.task) and self.task.get('kind') == 'intlkey'
                        if not busy:            # 取口令时游戏是我们自己启动的，不用提示退出
                            self.log(f'检测到游戏正在运行（{name}），替换/还原前请先退出游戏', 'warn')
                    elif self.sw:
                        self.log('游戏已退出', 'info')
            if exited:
                self.refresh_meta()
                self.keep_fps()
                self._backup_game_logs()
            self.quit_event.wait(4)

    GAME_LOG_KEEP = 30

    def _backup_game_logs(self):
        """游戏只留最近两次启动的日志（Player.log / Player-prev.log），被踢回标题后重开两次就没了。
        游戏退出时和工具启动时各存一份到 数据目录/gamelogs，文件名是日志最后写入的时间，同一份不重复存。
        2026-12-04 用户：「匹配到人了突然报错然后就被踢到标题」，出事那局的日志已经被覆盖，查不到原因。"""
        if self.demo or sys.platform != 'win32':
            return []
        import glob
        import shutil
        low = os.path.join(os.path.expanduser('~'), 'AppData', 'LocalLow')
        found = [(p, '国服') for p in glob.glob(os.path.join(low, 'netease', '*', 'Player*.log'))
                 if '影之诗' in p or 'shadowverse' in p.lower()]
        found += [(p, '国际服') for p in glob.glob(os.path.join(low, 'Cygames', 'ShadowverseWB', 'Player*.log'))]
        out_dir = os.path.join(self.data_dir, 'gamelogs')
        saved = []
        try:
            for p, tag in found:
                st = os.stat(p)
                if st.st_size < 1024:
                    continue
                name = time.strftime('%Y%m%d-%H%M%S', time.localtime(st.st_mtime)) + f'_{tag}.log'
                dst = os.path.join(out_dir, name)
                if os.path.exists(dst):
                    continue
                os.makedirs(out_dir, exist_ok=True)
                shutil.copyfile(p, dst)
                saved.append(dst)
            if saved:
                logs = sorted(f for f in os.listdir(out_dir) if f.endswith('.log'))
                for f in logs[:-self.GAME_LOG_KEEP]:
                    try:
                        os.remove(os.path.join(out_dir, f))
                    except OSError:
                        pass
                self.log(f'已备份游戏日志 {len(saved)} 份到 {out_dir}', 'debug')
        except OSError as ex:
            self.log(f'备份游戏日志失败：{ex}', 'debug')
        return saved

    # ------------------------------------------------------------ state
    def _applied_all(self):
        if self.demo:
            return list(self.demo_applied)
        if not self.sw:
            return []
        return [list(x) for x in self.sw.state.get('applied', [])]

    def _applied(self):
        """已生效的主战者换皮（不含主页插画替换；被主页插画替换占用的「主页」部分按方案里的显示）。"""
        plan = {(a, b): parts for a, b, parts in swap_list(self.cfg.get('swaps', []))}
        homes = {a for a, _ in self._home_pairs()}
        out = []
        for a, b, parts in swap_list(self._applied_all()):
            if parts in (('home',), SLEEVE_PARTS) or str(b).startswith(thirdmod.MOD_PREFIX):
                continue
            if a in homes and (a, b) in plan:
                parts = plan[(a, b)]
            out.append(swap_record(a, b, parts))
        return out

    def _home_applied(self):
        return [[a, b] for a, b, parts in swap_list(self._applied_all()) if parts == ('home',)]

    def _sleeve_pairs(self):
        """卡背替换方案 [(目标卡背, 来源卡背)]（cfg['sleeves']）。"""
        out, seen = [], set()
        for x in self.cfg.get('sleeves') or []:
            a, b = str(x[0]), str(x[1])
            if a and b and a != b and a not in seen:
                seen.add(a)
                out.append((a, b))
        return out

    def _sleeve_applied(self):
        return [[a, b] for a, b, parts in swap_list(self._applied_all()) if parts == SLEEVE_PARTS]

    def _home_pairs(self):
        out, seen = [], set()
        for x in self.cfg.get('home_swaps') or []:
            a, b = str(x[0]), str(x[1])
            if a and b and a != b and a not in seen:
                seen.add(a)
                out.append((a, b))
        return out

    def _mods_dir(self):
        return os.path.join(self.data_dir, 'mods')

    def _mods_plan(self):
        """第三方 Mod 方案 [(目标皮肤 ID, mod_id, parts_tuple_or_None)]。"""
        out, seen = [], set()
        mdir = self._mods_dir()
        for x in self.cfg.get('mods') or []:
            try:
                a = str(x.get('target', '') if isinstance(x, dict) else x[0])
                mid = thirdmod.norm_mod_id(x.get('modId', '') if isinstance(x, dict) else x[1])
                raw_p = x.get('parts') if isinstance(x, dict) else (x[2] if len(x) > 2 else None)
            except (IndexError, TypeError, AttributeError):
                continue
            if not a or not mid or a in seen or not thirdmod.load_mod(mdir, mid):
                continue
            seen.add(a)
            out.append((a, mid, norm_parts(raw_p)))
        return out

    def _mods_applied(self):
        return [
            {'target': a, 'modId': str(b)[len(thirdmod.MOD_PREFIX):], 'parts': list(parts) if parts else None}
            for a, b, parts in swap_list(self._applied_all())
            if str(b).startswith(thirdmod.MOD_PREFIX)
        ]

    def _mod_name(self, mod_id):
        m = thirdmod.load_mod(self._mods_dir(), mod_id)
        return m['name'] if m else str(mod_id)

    def mods_payload(self):
        mdir = self._mods_dir()
        items = []
        for m in thirdmod.list_mods(mdir):
            items.append({
                'id': m['id'],
                'name': m['name'],
                'origId': m['orig_id'],
                'origName': self._name(m['orig_id']) if m.get('orig_id') else '',
                'cats': m.get('cats') or {},
                'assetCount': m.get('asset_count', 0),
                'unmatchedCount': m.get('unmatched_count', 0),
                'unmatched': m.get('unmatched') or [],
                'thumbUrl': f'/img/mod/{m["id"]}' if m.get('thumb') else '',
                'made': m.get('made', ''),
            })
        return {'mods': items}

    def _engine_swaps(self):
        """交给替换引擎的完整方案：主战者换皮 + 第三方 Mod + 主页插画替换 + 卡背。
        同一个目标皮肤同时选了第三方 Mod 时以第三方 Mod 为准；主页插画冲突以「主页插画」为准。"""
        homes = self._home_pairs()
        targets = {a for a, _ in homes}
        mods_p = self._mods_plan()
        mod_targets = {a for a, _, _ in mods_p}
        out = []
        for a, b, parts in swap_list(self.cfg.get('swaps', [])):
            if a in mod_targets:
                continue
            if a in targets and (parts is None or 'home' in parts):
                keep = [k for k in (parts or PART_KEYS) if k != 'home']
                if not keep:
                    continue
                a, b, parts = swap_list([(a, b, keep)])[0]
            out.append((a, b, parts))
        for a, mid, parts in mods_p:
            if a in targets and (parts is None or 'home' in parts):
                keep = [k for k in (parts or PART_KEYS) if k != 'home']
                if not keep:
                    continue
                parts = tuple(keep)
            out.append((a, thirdmod.MOD_PREFIX + mid, parts))
        out += [(a, b, ('home',)) for a, b in homes]
        out += [(a, b, SLEEVE_PARTS) for a, b in self._sleeve_pairs()]
        return out

    def state(self):
        with self.lock:
            applied = self._applied()
            plan = self.cfg.get('swaps', [])
            eng = self._engine_swaps()
            eng_applied = swap_list(self._applied_all())
            return {
                'app': {'id': APP_ID, 'name': APP_NAME, 'version': VERSION, 'demo': self.demo, 'build': build_id(),
                        'dataDir': self.data_dir},
                'game': {'dir': self.cfg.get('game_dir', ''), 'ok': self.sw is not None,
                         'persist': self.sw.persist if self.sw else None,
                         'error': self.game_error, 'running': self.running,
                         'launcher': bool(self.launcher)},
                'options': {'autoRescan': bool(self.cfg.get('auto_rescan', True))},
                'ui': dict(self.cfg.get('ui') or {}, bg=self._bg_ver()),
                'server': self.server_info(),
                'plan': [self._plan_item(x) for x in swap_list(plan)],
                'applied': [self._plan_item(x) for x in swap_list(applied)],
                # 二代换皮里打开了「一代进化动画」的目标皮肤；evoApplied = 已经替换进游戏的进化卡牌放左上角名单
                'swapEvo1': self._swap_evo1(),
                'evoApplied': [str(x) for x in ((self.sw.applied_evo1() or []) if self.sw and not self.demo else [])],
                'parts': PART_KEYS,
                'dirty': (sorted(swap_list(eng), key=repr) != sorted(eng_applied, key=repr)
                          or sorted(self._card_art()) != sorted(self._card_art_applied())
                          or self._card_style() != self._card_style_applied()
                          or bool(self.cfg.get('frame_gold')) != bool(self.sw.state.get('frame_gold') if self.sw and not self.demo else False)
                          or self._foil_scenes() != self._foil_scenes_applied()
                          or self._names() != self._names_applied()
                          or self._avatar() != self._avatar_applied()
                          or self._card_quiet() != self._card_quiet_applied()
                          or self._card_faces() != self._card_faces_applied()
                          or custom_cards_sig(self._custom_cards()) != custom_cards_sig(self._custom_cards_applied())
                          or (self.sw.keepvoice_effective() if self.sw and not self.demo else [])
                          != (sorted(map(int, self.sw.state.get('card_style_keepvoice') or [])) if self.sw and not self.demo else [])
                          or self._classic_plan() != self._classic_applied()
                          or bool(self._classic_applied() and self.sw and not self.demo
                                  and self.sw.applied_noframe()
                                  != sorted(set(self._classic_noframe()) & {a for a, _c in self._classic_plan()}))
                          or bool(self.sw and not self.demo
                                  and (self.sw.applied_evo1() or []) != self.sw.evo1_ids(eng, self._classic_plan()))
                          or bool(self.sw and not self.demo and self.sw.logic_stale())),
                'classic': self._classic_state(),
                'cardArt': self._card_art(),
                'cardArtApplied': self._card_art_applied(),
                'cardQuiet': [int(c) for c in self.cfg.get('card_quiet') or []],
                'cardQuietApplied': self._card_quiet_applied(),
                'cardStyle': {str(k): v for k, v in self._card_style().items()},
                'cardStyleApplied': {str(k): v for k, v in self._card_style_applied().items()},
                'homeSwaps': [{'target': a, 'source': b} for a, b in self._home_pairs()],
                'homeApplied': [{'target': a, 'source': b} for a, b in self._home_applied()],
                'sleeves': [{'target': a, 'source': b} for a, b in self._sleeve_pairs()],
                'sleevesApplied': [{'target': a, 'source': b} for a, b in self._sleeve_applied()],
                'sleeve1': self._sleeve1_state(),
                'cardStyleKeepVoice': [int(c) for c in self.cfg.get('card_style_keepvoice') or []],
                'cardStyleVoice': self.cfg.get('card_style_voice', True) is not False,
                'frameGold': bool(self.cfg.get('frame_gold')),
                'frameGoldApplied': bool((self.sw.state.get('frame_gold') if self.sw and not self.demo else False)),
                'foilScenes': self._foil_scenes(),
                'foilScenesApplied': self._foil_scenes_applied(),
                'names': {str(k): str(v) for k, v in self._names().items()},
                'namesApplied': {str(k): str(v) for k, v in self._names_applied().items()},
                'avatar': self._avatar(),
                'avatarApplied': self._avatar_applied(),
                'cardFaces': [{'target': a, 'source': b, 'voice': v, 'foil': f} for a, b, v, f in self._card_faces()],
                'cardFacesApplied': [{'target': a, 'source': b, 'voice': v, 'foil': f} for a, b, v, f in self._card_faces_applied()],
                'customCards': self._custom_cards_state(),
                'customCardsApplied': self._custom_cards_state(self._custom_cards_applied()),
                'mods': self.mods_payload()['mods'],
                'modPlan': [{'target': a, 'modId': mid, 'parts': list(p) if p else None} for a, mid, p in self._mods_plan()],
                'modApplied': self._mods_applied(),
                'skins': {'ver': self.skins_ver, 'loading': self.loading, 'count': len(self.skins)},
                'task': dict(self.task) if self.task else None,
                'result': self.result,
                'logSeq': self.log_seq,
                'prewarm': dict(self.prewarm),
                'health': dict(self.health) if self.health else None,
                'meta': dict(self.meta_info) if self.meta_info else None,
                'envProblem': dict(self.env_problem) if self.env_problem else None,
                'appUpdate': dict(self.app_update or {}, checking=self.app_update_checking, current=VERSION,
                                  canInstall=self.can_install()[0], installWhy=self.can_install()[1]),
                'fps': dict(self.fps, want=self.cfg.get('fps120')) if self.fps else None,
                'intl': self.intl_info(),
                'whatsNew': dict(self.whats_new) if self.whats_new else None,
            }

    @staticmethod
    def _plan_item(x):
        a, b, parts = x
        d = {'target': a, 'source': b}
        if parts is not None:
            d['parts'] = list(parts)          # 只替换这些部分；没有这个字段 = 全部替换
        return d

    def refresh_meta(self):
        sw = self.sw
        if not sw or self.demo:
            return
        try:
            info = sw.meta_status()
        except Exception as ex:
            info = {'broken': False, 'unreadable': True, 'error': str(ex)}
        with self.lock:
            changed = bool(info.get('broken')) != bool(self.meta_info and self.meta_info.get('broken'))
            new_err = info.get('unreadable') and info.get('error') != (self.meta_info or {}).get('error')
            self.meta_info = info
        if new_err:
            self.log(f'读不了游戏的资源索引（meta）：{info.get("error")}', 'error')
        if changed and info.get('broken'):
            self.log(f'检测到游戏的资源索引被重置（游戏会要求重新下载约 {info.get("needGb", 0)} GB）。'
                     + ('缓存文件都还在，点顶部的“一键恢复”即可。' if info.get('canRestore') else '没有找到可用的备份。'), 'error')

    def restore_meta(self):
        self._require_game()
        self._require_idle()

        def fn():
            r = self.sw.restore_meta()
            self.refresh_meta()
            summary = f'已恢复资源索引：{r["done"]}/{r["total"]} 个资源可用，剩余待下载 {r["needGb"]} GB'
            self.log(summary, 'ok')
            return summary, {}
        return self._start_task('restore', '恢复索引', fn)

    def logs_after(self, after):
        with self.lock:
            return {'seq': self.log_seq, 'lines': [x for x in self.logs if x['seq'] > after]}

    # ------------------------------------------------------------ game dir
    def set_game_dir(self, path, auto_check=False, quiet=False):
        path = os.path.normpath(str(path).strip().strip('"'))
        # 经 gamefs 判断：手机版的游戏目录在 Android/data 下，App 进程自己看不到，要走 Shizuku
        if not path or not gamefs.FS.isdir(path):
            raise ApiError('目录不存在：' + path)
        if not find_persistent(path):
            raise ApiError('这个目录里没有找到影之诗的资源（应包含 *_Data\\Persistent\\meta）。'
                           '请选择游戏安装目录，例如 E:\\shadowverse')
        if self.task:
            raise ApiError('正在执行：' + self.task['label'] + '，完成后再更换目录', 409)
        sw = SkinSwapper(path, self.data_dir, log=lambda m, level='info': self.log(m, level))
        self._sync_sw(sw)
        with self.lock:
            self.sw = sw
            self.game_error = None
            self.health = None
            self.cfg['game_dir'] = path
            kind = game_kind(path)
            if kind:
                self.cfg.setdefault('game_dirs', {})[kind] = path
            self._save_cfg()
        if not quiet:
            self.log(f'已载入游戏目录：{path}', 'ok')
        self._start_catalogue(auto_check)
        return self.state()

    def _sync_sw(self, sw):
        """把配置里的卡面类设置同步给替换引擎。"""
        sw.card_art = [int(c) for c in self.cfg.get('card_art') or []]
        sw.card_style = norm_styles(self.cfg.get('card_style'))
        sw.card_quiet = [int(c) for c in self.cfg.get('card_quiet') or []]
        sw.card_style_keepvoice = [int(c) for c in self.cfg.get('card_style_keepvoice') or []]
        sw.card_style_voice = self.cfg.get('card_style_voice', True) is not False
        sw.frame_gold = bool(self.cfg.get('frame_gold'))
        sw.foil_scenes = norm_foil_scenes(self.cfg.get('foil_scenes'))
        sw.names = {str(k): str(v) for k, v in (self.cfg.get('names') or {}).items()}
        sw.avatar = [tuple(x) for x in (self.cfg.get('avatar') or []) if len(x) == 3]
        sw.card_faces = norm_faces(self.cfg.get('card_faces'))
        sw.custom_cards = self._custom_cards()
        self._sync_classic(sw)

    # ------------------------------------------------------------ 自选背景图片
    BG_MAX = 30 * 1024 * 1024
    BG_TYPES = ((b'\xff\xd8\xff', 'jpg', 'image/jpeg'), (b'\x89PNG', 'png', 'image/png'),
                (b'GIF8', 'gif', 'image/gif'), (b'BM', 'bmp', 'image/bmp'))

    def bg_file(self):
        """当前的背景图片：(路径, 类型) 或 (None, None)。"""
        for ext, ctype in (('jpg', 'image/jpeg'), ('png', 'image/png'), ('webp', 'image/webp'),
                           ('gif', 'image/gif'), ('bmp', 'image/bmp')):
            f = os.path.join(self.data_dir, f'ui_bg.{ext}')
            if os.path.isfile(f):
                return f, ctype
        return None, None

    def _bg_ver(self):
        f, _ = self.bg_file()
        return int(os.path.getmtime(f)) if f else 0

    def set_background(self, body):
        import base64
        for ext in ('jpg', 'png', 'webp', 'gif', 'bmp'):
            old = os.path.join(self.data_dir, f'ui_bg.{ext}')
            if body.get('clear') and os.path.isfile(old):
                os.remove(old)
        if body.get('clear'):
            self.log('已移除背景图片', 'info')
            return self.state()
        data = str(body.get('data') or '')
        if ',' in data[:100]:
            data = data.split(',', 1)[1]           # data:image/xxx;base64,....
        try:
            raw = base64.b64decode(data, validate=False)
        except Exception:
            raise ApiError('图片数据不对，请重新选择')
        if not raw:
            raise ApiError('没有收到图片')
        if len(raw) > self.BG_MAX:
            raise ApiError('图片太大了（超过 30 MB），请换一张小一点的')
        ext = next((e for magic, e, _ in self.BG_TYPES if raw.startswith(magic)), None)
        if not ext and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
            ext = 'webp'
        if not ext:
            raise ApiError('只支持 JPG、PNG、WebP、GIF、BMP 格式的图片')
        os.makedirs(self.data_dir, exist_ok=True)
        for e in ('jpg', 'png', 'webp', 'gif', 'bmp'):
            old = os.path.join(self.data_dir, f'ui_bg.{e}')
            if os.path.isfile(old):
                os.remove(old)
        dst = os.path.join(self.data_dir, f'ui_bg.{ext}')
        with open(dst + '.tmp', 'wb') as fp:
            fp.write(raw)
        os.replace(dst + '.tmp', dst)
        with self.lock:
            ui = dict(self.cfg.get('ui') or {})
            ui.setdefault('bgAlpha', 60)
            self.cfg['ui'] = ui
            self._save_cfg()
        self.log(f'已设置背景图片（{len(raw) // 1024} KB）', 'ok')
        return self.state()

    # ------------------------------------------------------------ 国服 / 国际服切换
    def _found_dirs(self):
        """电脑上装的国服、国际服目录（扫一次磁盘，结果缓存）。"""
        if self.found_dirs is None:
            found = {}
            try:
                for d in detect_game_dirs():
                    k = game_kind(d)
                    if k and k not in found:
                        found[k] = d
            except Exception as ex:
                self.log(f'查找游戏目录出错：{ex}', 'debug')
            self.found_dirs = found
        return self.found_dirs

    def server_info(self):
        if self.demo or os.name != 'nt':
            return {'show': False}
        known = dict(self.found_dirs or {})
        for k, d in (self.cfg.get('game_dirs') or {}).items():
            if d and os.path.isdir(d):
                known[k] = d
        cur = self.cfg.get('game_dir') or ''
        return {'show': True, 'kind': game_kind(cur) if cur and self.sw else None,
                'dirs': {k: known.get(k) for k in ('cn', 'intl')}, 'scanning': self.found_dirs is None}

    def switch_server(self, kind):
        if kind not in ('cn', 'intl'):
            raise ApiError('只能切换到国服或国际服')
        if self.task:
            raise ApiError('正在执行：' + self.task['label'] + '，完成后再切换', 409)
        name = '国服' if kind == 'cn' else '国际服'
        cur = os.path.normcase(os.path.normpath(self.cfg.get('game_dir') or '.'))
        for d in ((self.cfg.get('game_dirs') or {}).get(kind), self._found_dirs().get(kind)):
            if d and os.path.isdir(d) and find_persistent(d) and game_kind(d) == kind:
                if os.path.normcase(os.path.normpath(d)) == cur and self.sw:
                    return self.state()
                self.log(f'切换到{name}：{d}', 'info')
                return self.set_game_dir(d, auto_check=False)
        raise ApiError(f'这台电脑上没找到{name}的安装目录。可以点「更换」手动选择{name}的游戏目录，之后就能一键切换了')

    # ------------------------------------------------------------ 配置方案（保存/载入替换方案和设置）
    PROFILE_KEYS = ('swaps', 'home_swaps', 'sleeves', 'card_art', 'card_quiet', 'card_style', 'card_style_keepvoice',
                    'card_style_voice', 'card_faces', 'classic', 'fps120', 'auto_rescan', 'ui',
                    'frame_gold', 'foil_scenes', 'names', 'classic_frames', 'classic_noframe', 'classic_evo1', 'swap_evo1')

    def _profiles_path(self):
        return os.path.join(self.data_dir, 'profiles.json')

    def _load_profiles(self):
        try:
            with open(self._profiles_path(), encoding='utf-8') as fp:
                data = json.load(fp)
            return [p for p in data if isinstance(p, dict) and p.get('name') and isinstance(p.get('data'), dict)]
        except Exception:
            return []

    def _save_profiles(self, items):
        os.makedirs(self.data_dir, exist_ok=True)
        tmp = self._profiles_path() + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fp:
            json.dump(items, fp, ensure_ascii=False, indent=1)
        os.replace(tmp, self._profiles_path())

    def _profile_data(self):
        with self.lock:
            return {k: json.loads(json.dumps(self.cfg[k])) for k in self.PROFILE_KEYS if k in self.cfg}

    @staticmethod
    def _profile_summary(d):
        parts = []
        n = len(d.get('swaps') or [])
        if n:
            parts.append(f'换皮 {n} 组')
        for key, label in (('card_art', '异画'), ('card_style', '风格'), ('card_faces', '卡面互换'), ('home_swaps', '主页插画'),
                           ('sleeves', '卡背')):
            m = len(d.get(key) or [])
            if m:
                parts.append(f'{label} {m}')
        if d.get('foil_scenes'):
            parts.append('普卡闪卡')
        if d.get('fps120'):
            parts.append('120 帧')
        if (d.get('ui') or {}).get('theme') == 'light':
            parts.append('日间')
        return ' · '.join(parts) or '空方案'

    def profiles(self):
        cur = self._profile_data()
        same = lambda d, k: json.dumps(d.get(k), sort_keys=True) == json.dumps(cur.get(k), sort_keys=True)
        return {'profiles': [{'name': p['name'], 'time': p.get('time', ''), 'summary': self._profile_summary(p['data']),
                              'current': all(same(p['data'], k) for k in self.PROFILE_KEYS if k != 'ui')}
                             for p in self._load_profiles()]}

    def profile_action(self, body):
        act = body.get('action')
        name = str(body.get('name') or '').strip()[:40]
        items = self._load_profiles()
        idx = next((i for i, p in enumerate(items) if p['name'] == name), None)
        if act == 'save':
            if not name:
                raise ApiError('请先给这份配置起个名字')
            rec = {'name': name, 'time': time.strftime('%Y-%m-%d %H:%M'), 'data': self._profile_data()}
            if idx is None:
                items.append(rec)
            else:
                items[idx] = rec
            self._save_profiles(items)
            self.log(f'已保存配置「{name}」：{self._profile_summary(rec["data"])}', 'ok')
        elif act == 'delete':
            if idx is None:
                raise ApiError('没有这份配置')
            items.pop(idx)
            self._save_profiles(items)
            self.log(f'已删除配置「{name}」', 'info')
        elif act == 'export':
            if idx is None:
                raise ApiError('没有这份配置')
            return {'file': {'app': APP_ID, 'kind': 'profile', 'version': VERSION, **items[idx]}}
        elif act == 'import':
            f = body.get('file') or {}
            data = f.get('data') if isinstance(f, dict) else None
            if not isinstance(data, dict) or f.get('kind') != 'profile':
                raise ApiError('这不是本工具导出的配置文件')
            data = {k: data[k] for k in self.PROFILE_KEYS if k in data}
            base = str(f.get('name') or '导入的配置').strip()[:36] or '导入的配置'
            nm, k = base, 2
            while any(p['name'] == nm for p in items):
                nm, k = f'{base}（{k}）', k + 1
            items.append({'name': nm, 'time': time.strftime('%Y-%m-%d %H:%M'), 'data': data})
            self._save_profiles(items)
            self.log(f'已导入配置「{nm}」：{self._profile_summary(data)}', 'ok')
        elif act == 'load':
            if idx is None:
                raise ApiError('没有这份配置')
            if self.task:
                raise ApiError('正在执行：' + self.task['label'] + '，完成后再载入', 409)
            data = items[idx]['data']
            want_fps = data.get('fps120')
            with self.lock:
                for k in self.PROFILE_KEYS:
                    if k == 'fps120':
                        continue
                    if k in data:
                        self.cfg[k] = json.loads(json.dumps(data[k]))
                    elif k != 'ui':
                        self.cfg.pop(k, None)
                self.cfg['swaps'] = [swap_record(*x) for x in swap_list(self.cfg.get('swaps', []))]
                self._save_cfg()
                if self.sw:
                    self._sync_sw(self.sw)
            self.log(f'已载入配置「{name}」：{self._profile_summary(data)}。点「一键替换」写进游戏', 'ok')
            if want_fps is not None and bool(want_fps) != bool(self.cfg.get('fps120')) and self.sw and not self.demo:
                if self.running or game_running():
                    self.log('配置里的 120 帧设置和现在不同；游戏正在运行，退出游戏后到「设置」里切换', 'warn')
                else:
                    try:
                        self._fps_switch(bool(want_fps))
                    except ApiError as ex:
                        self.log(str(ex), 'warn')
            self._kick_precompute(self._engine_swaps())
        else:
            raise ApiError('不支持的操作')
        return {**self.profiles(), 'state': self.state()}

    def _start_catalogue(self, auto_check):
        sw = self.sw
        with self.lock:
            self.loading = True

        def run():
            if sw is self.sw:
                self.keep_fps(allow=auto_check)      # 先于自动重新替换，免得两边同时写 View.bytes
            try:
                skins = sw.catalogue()
                skins.sort(key=lambda s: (CLS_RANK.get(s['cls'], 10), s['order'], int(s['id'])))
                with self.lock:
                    if sw is not self.sw:
                        return
                    self.skins = skins
                    self.skins_ver += 1
                n_ok = sum(1 for s in skins if s['downloaded'])
                self.log(f'共 {len(skins)} 个主战者皮肤，其中 {n_ok} 个已下载到本地', 'info')
                try:
                    bad = sw.untracked_changes()
                except Exception as ex:
                    bad = []
                    self.log(f'检查游戏文件是否被改过时出错：{ex}', 'debug')
                if bad:
                    names = {s['id']: s['name'] for s in skins}
                    who = '、'.join(f'{names.get(sid, sid)}(#{sid})' for sid, _ in bad[:12]) + ('…' if len(bad) > 12 else '')
                    self.log(f'有 {len(bad)} 个皮肤的游戏文件被改过、但本工具没有它们的备份：{who}。'
                             '多半是之前替换过、没还原就卸载了旧版工具（旧版的备份随卸载删掉了），所以列表里会出现重复的图，'
                             '「全部还原」也还原不了它们。请在游戏的设置里修复资源（或重新下载这些资源）后再用本工具。', 'warn')
            except Exception as ex:
                self.log(f'读取皮肤列表失败：{ex}', 'error')
                self.log(traceback.format_exc(), 'debug')
                with self.lock:
                    self.game_error = f'读取皮肤列表失败：{ex}'
            finally:
                with self.lock:
                    self.loading = False
            self.refresh_meta()
            if sw is self.sw and not self.demo and not self.running:
                # v2.3.4：先打卡面异画补丁、后开 120 帧，再还原/改方案时，判断高级异画的函数入口会被弄坏，
                # 游戏一打开牌组或手牌就卡死。打开工具时查一遍，坏了直接修（只把入口指回原版函数）
                try:
                    if not game_running():
                        for p in hotfix.repair(sw.data_dir):
                            self.log(f'已修复游戏代码（{p}）：判断高级异画的函数入口损坏，'
                                     '这会导致游戏打开牌组或手牌时卡死', 'ok')
                        # v2.3.6 及以前：国际服卡面异画补丁跳过了「卡号为 0」的检查，对手的暗牌卡号是 0，
                        # 一匹配到人就报错退回主页。打开工具时把旧补丁原地改成新写法
                        if sw.is_intl():
                            for p in hotfix_intl.upgrade(sw.data_dir):
                                self.log(f'已修复游戏代码（{p}）：卡面异画补丁会让对战一匹配到人就报错退回主页', 'ok')
                except Exception as ex:
                    self.log(f'检查游戏代码时出错：{ex}', 'debug')
            if sw is self.sw and (self._engine_swaps() or self._applied_all()) \
                    and not (self.meta_info and self.meta_info.get('broken')):
                self.auto_check(allow_apply=auto_check and self.cfg.get('auto_rescan', True))
            if sw is self.sw and not self.running:
                self._backup_game_logs()
            self._prewarm(sw)

        threading.Thread(target=run, daemon=True).start()

    def _prewarm(self, sw):
        """后台预先导出缩略图，首屏不用等。"""
        from concurrent.futures import ThreadPoolExecutor
        ids = [s['id'] for s in self.skins]
        with self.lock:
            self.prewarm = {'done': 0, 'total': len(ids)}

        def one(sid):
            if self.quit_event.is_set() or sw is not self.sw:
                return
            for kind in ('thumb', 'icon'):
                try:
                    self.image(kind, sid)
                except Exception:
                    pass
            with self.lock:
                self.prewarm['done'] += 1

        with ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(one, ids))

    def detect(self):
        return [{'dir': d, 'persist': find_persistent(d)} for d in detect_game_dirs()]

    def browse(self):
        """弹出系统的“选择文件夹”对话框。"""
        result = {}

        def dlg():
            try:
                from .winpick import pick_folder
                init = self.cfg.get('game_dir')
                init = os.path.normpath(init) if init and os.path.isdir(init) else None
                result['path'] = pick_folder('选择影之诗安装目录（包含 *_Data 文件夹的那一层）', init)
            except Exception as ex:
                result['error'] = str(ex)

        t = threading.Thread(target=dlg, daemon=True)
        t.start()
        t.join()
        if result.get('error'):
            raise ApiError('无法打开文件夹选择框：' + result['error'], 500)
        path = result.get('path')
        if not path:
            return {'path': None, 'state': self.state()}
        return {'path': os.path.normpath(path), 'state': self.set_game_dir(path, auto_check=False)}

    # ------------------------------------------------------------ catalogue / preview / images
    def skins_payload(self):
        with self.lock:
            return {'ver': self.skins_ver, 'loading': self.loading, 'skins': self.skins}

    def preview(self, a, b):
        self._require_game()
        if not a or not b or str(a) == str(b):
            raise ApiError('请选择两个不同的皮肤')
        return self.sw.preview(a, b)

    def image(self, kind, sid):
        sw = self.sw
        if not sw or not re.fullmatch(r'(?:c1_)?\d{1,10}', sid or ''):
            return None
        key = (kind, sid)
        with self.lock:
            lk = self.img_locks.setdefault(key, threading.Lock())
        with lk:
            p = sw.export_image(kind, sid, os.path.join(self.cache_dir, 'img'))
        err = getattr(sw, 'last_image_error', None)
        if p is None and err and not getattr(self, '_img_error_logged', False):
            self._img_error_logged = True        # 只记第一次：图片全坏时不刷屏
            first, _, detail = err.partition('\n')
            self.log(f'皮肤图片导出失败：{first}', 'error')
            self.log(detail, 'debug')
        return p

    # ------------------------------------------------------------ plan / options
    def set_plan(self, plan):
        swaps, seen = [], set()
        for item in plan or []:
            a, b = str(item.get('target', '')), str(item.get('source', ''))
            if not a or not b or a == b or a in seen:
                continue
            parts = item.get('parts')
            if parts is not None and not isinstance(parts, list):
                raise ApiError('parts 必须是列表')
            seen.add(a)
            swaps.append(swap_record(*swap_list([(a, b, parts)])[0]))
        with self.lock:
            self.cfg['swaps'] = swaps
            self._save_cfg()
        self._kick_precompute(swaps)
        return self.state()

    def _card_art(self):
        return [int(c) for c in self.cfg.get('card_art') or []]

    def _card_art_applied(self):
        return [int(c) for c in (self.sw.state.get('card_art') or [])] if self.sw and not self.demo else []

    def cards_payload(self):
        """可以换成动态异画的卡（主数据改了才重新读）。"""
        if not self.sw or self.demo:
            return {'cards': []}
        try:
            return {'cards': self.sw.card_art_list()}
        except Exception as ex:
            raise ApiError(f'读取卡牌数据失败：{ex}')

    def set_card_art(self, ids, quiet=None):
        """ids：显示成动态异画的卡；quiet：其中关掉入场立绘演出的卡（不传就保持原设置）。"""
        if not isinstance(ids, list):
            raise ApiError('ids 必须是列表')
        ids = sorted({int(x) for x in ids if str(x).isdigit()})
        if quiet is None:
            quiet = self.cfg.get('card_quiet') or []
        if not isinstance(quiet, list):
            raise ApiError('quiet 必须是列表')
        quiet = sorted({int(x) for x in quiet if str(x).isdigit() and int(x) in ids})
        with self.lock:
            self.cfg['card_art'] = ids
            self.cfg['card_quiet'] = quiet
            self._save_cfg()
            if self.sw:
                self.sw.card_art = ids
                self.sw.card_quiet = quiet
        return self.state()

    def sleeves_payload(self):
        if not self.sw or self.demo:
            return {'sleeves': []}
        try:
            items = self.sw.sleeve_list()
        except Exception as ex:
            raise ApiError(f'读取卡背失败：{ex}')
        with self.lock:
            self.sleeve_names = {x['id']: x['name'] for x in items}
        return {'sleeves': items}

    def _sleeve_name(self, sid):
        names = getattr(self, 'sleeve_names', None)
        if names is None and self.sw and not self.demo:
            try:
                self.sleeves_payload()
            except ApiError:
                pass
            names = getattr(self, 'sleeve_names', None) or {}
        return f'{(names or {}).get(str(sid), sid)}({sid})'

    def set_sleeves(self, pairs):
        if not isinstance(pairs, list):
            raise ApiError('pairs 必须是列表')
        out, seen = [], set()
        for p in pairs:
            a, b = str(p.get('target', '')), str(p.get('source', ''))
            ok_b = b.isdigit() or (sleeve1.is_classic(b) and b[len(sleeve1.PREFIX):].isdigit())
            if not a.isdigit() or not ok_b or a == b or a in seen:
                continue
            seen.add(a)
            out.append([a, b])
        with self.lock:
            self.cfg['sleeves'] = out
            self._save_cfg()
        return self.state()

    def homes_payload(self):
        if not self.sw or self.demo:
            return {'homes': []}
        try:
            homes = self.sw.home_list()
        except Exception as ex:
            raise ApiError(f'读取主页插画失败：{ex}')
        with self.lock:
            self.home_names = {h['id']: h['name'] for h in homes}
        return {'homes': homes}

    def _home_name(self, hid):
        names = getattr(self, 'home_names', None)
        if names is None and self.sw and not self.demo:
            try:
                self.homes_payload()
            except ApiError:
                pass
            names = getattr(self, 'home_names', None) or {}
        return f'{(names or {}).get(str(hid), hid)}({hid})'

    def set_home_swaps(self, pairs):
        if not isinstance(pairs, list):
            raise ApiError('pairs 必须是列表')
        out, seen = [], set()
        for p in pairs:
            a, b = str(p.get('target', '')), str(p.get('source', ''))
            if not a.isdigit() or not b.isdigit() or a == b or a in seen:
                continue
            seen.add(a)
            out.append([a, b])
        with self.lock:
            self.cfg['home_swaps'] = out
            self._save_cfg()
        return self.state()

    def _card_quiet(self):
        art = set(self._card_art())
        return sorted(int(c) for c in self.cfg.get('card_quiet') or [] if int(c) in art)

    def _card_quiet_applied(self):
        return sorted(int(c) for c in (self.sw.state.get('card_quiet') or [])) if self.sw and not self.demo else []

    def _frame_gold(self):
        return bool(self.cfg.get('frame_gold'))

    def _foil_scenes(self):
        return norm_foil_scenes(self.cfg.get('foil_scenes'))

    def _foil_scenes_applied(self):
        return norm_foil_scenes(self.sw.state.get('foil_scenes')) if self.sw and not self.demo else []

    def set_foil_scenes(self, scenes):
        """设置“全部普卡显示为官方闪卡”的生效场景（'battle'|'deck'|'collection' 的子集）。"""
        if scenes is None:
            scenes = []
        if not isinstance(scenes, list):
            raise ApiError('scenes 必须是列表')
        norm = norm_foil_scenes(scenes)
        with self.lock:
            self.cfg['foil_scenes'] = norm
            self._save_cfg()
            if self.sw:
                self.sw.foil_scenes = norm
        return self.state()

    def _names(self):
        out = {}
        for k, v in (self.cfg.get('names') or {}).items():
            try:
                n = int(k)
            except (TypeError, ValueError):
                continue
            name = str(v).strip()
            if name:
                out[str(n)] = name
        return out

    def _names_applied(self):
        if not self.sw or self.demo:
            return {}
        return {str(k): str(v) for k, v in ((self.sw.state or {}).get('names') or {}).items()}

    def _avatar(self):
        """乐园小人替换：[[槽位, 原模型, 显示成]]，见 core.SkinSwapper.AVATAR_SLOTS。"""
        out, seen = [], set()
        for x in (self.cfg.get('avatar') or []):
            if not isinstance(x, (list, tuple)) or len(x) != 3:
                continue
            slot, src, dst = (str(x[0]).strip(), str(x[1]).strip(), str(x[2]).strip())
            if not slot or not src or not dst or src == dst:
                continue
            key = (slot, src, dst)
            if key in seen:
                continue
            seen.add(key)
            out.append([slot, src, dst])
        return out

    def _avatar_applied(self):
        if not self.sw or self.demo:
            return []
        return [list(x) for x in ((self.sw.state or {}).get('avatar') or [])]

    def _avatar_thumb_path(self, name):
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'avatar_thumbs')
        if not re.match(r'^[A-Za-z0-9_]+$', name or ''):
            return None
        p = os.path.join(base, name + '.webp')
        return p if os.path.isfile(p) else None

    def avatar_thumbs(self):
        """套装缩略图：{模型名: /api/avatar_thumb?name=...}（只列有图的）。"""
        out = {}
        for slot in (self.sw.avatar_models() if self.sw and not self.demo else []):
            if slot.get('slot') != 'costume':
                continue
            for m in slot.get('models') or []:
                if self._avatar_thumb_path(m):
                    out[m] = '/api/avatar_thumb?name=' + m
        return out

    def avatar_thumb_bytes(self, name):
        p = self._avatar_thumb_path(name)
        if not p:
            raise ApiError('没有这张缩略图')
        with open(p, 'rb') as f:
            return f.read()

    def avatar_payload(self):
        slots = self.sw.avatar_models() if self.sw and not self.demo else []
        try:
            costumes = self.sw.avatar_costumes() if self.sw and not self.demo else []
        except Exception as ex:
            self.log(f'读取乐园小人变身套装失败：{ex}', 'warn')
            costumes = []
        for c in costumes:
            if self._avatar_thumb_path(c['model']):
                c['thumb'] = '/api/avatar_thumb?name=' + c['model']
        # 旧配置里套装按模型名记，换成套装 ID（界面按 ID 显示名字）
        by_model = {c['model']: c['id'] for c in costumes}
        lst = [[s, by_model.get(a, a), by_model.get(b, b)] if s == 'costume' else [s, a, b] for s, a, b in self._avatar()]
        return {'list': lst, 'applied': self._avatar_applied(), 'costumes': costumes,
                'slots': [s for s in slots if s.get('slot') != 'costume'], 'thumbs': self.avatar_thumbs() if slots else {}}

    def set_avatar(self, lst):
        if lst is None:
            lst = []
        if not isinstance(lst, list):
            raise ApiError('列表格式不对')
        clean = []
        for x in lst:
            if not isinstance(x, (list, tuple)) or len(x) != 3:
                continue
            slot, src, dst = (str(x[0]).strip(), str(x[1]).strip(), str(x[2]).strip())
            if not slot or not src or not dst or src == dst:
                continue
            clean.append([slot, src, dst])
        with self.lock:
            self.cfg['avatar'] = clean
            self._save_cfg()
            if self.sw:
                self.sw.avatar = [tuple(x) for x in clean]
        return self.state()

    def names_payload(self):
        if not self.sw or self.demo:
            return {'cards': []}
        try:
            return {'cards': self.sw.name_list()}
        except Exception as ex:
            raise ApiError(f'读取卡牌列表失败：{ex}')

    def set_names(self, names):
        """names：{基础卡 ID: 新名字}，空名字 = 恢复原名。"""
        if not isinstance(names, dict):
            raise ApiError('names 必须是对象')
        clean = {}
        for k, v in names.items():
            try:
                cid = int(k)
            except (TypeError, ValueError):
                continue
            name = str(v).strip()
            if name:
                if len(name) > 40:
                    raise ApiError('卡名最多 40 个字')
                clean[str(cid)] = name
        with self.lock:
            self.cfg['names'] = clean
            self._save_cfg()
            if self.sw:
                self.sw.names = clean
        return self.state()

    def import_mod(self, body):
        """扫描并导入第三方 Mod（支持文件夹路径、压缩包路径或浏览器上传的 base64 .zip）。"""
        import base64
        import tempfile
        self._require_game()
        from .core import ASSET_ANY, categorize
        mode = str(body.get('mode') or '')
        src_path = body.get('path')
        name = body.get('name')
        tmp_zip = None
        if body.get('data'):
            raw_b64 = str(body['data'])
            if ',' in raw_b64[:128]:
                raw_b64 = raw_b64.split(',', 1)[1]
            try:
                zbytes = base64.b64decode(raw_b64, validate=False)
            except Exception:
                raise ApiError('压缩包数据损坏，请重试')
            if not zbytes:
                raise ApiError('没有收到文件内容')
            os.makedirs(self.data_dir, exist_ok=True)
            fd, tmp_zip = tempfile.mkstemp(prefix='svmod_up_', suffix='.zip', dir=self.data_dir)
            with os.fdopen(fd, 'wb') as fp:
                fp.write(zbytes)
            src_path = tmp_zip
            if name and str(name).lower().endswith('.zip'):
                name = str(name)[:-4]
        elif not src_path:
            if os.name != 'nt':
                raise ApiError('手机/网页请使用「上传压缩包 (.zip)」导入第三方 Mod')
            result = {}

            def dlg():
                try:
                    from .winpick import pick_file, pick_folder
                    if mode == 'folder':
                        result['path'] = pick_folder('选择第三方 Mod 文件夹')
                    else:
                        result['path'] = pick_file(
                            '选择第三方 Mod 压缩包',
                            (('Mod 压缩包 (*.zip;*.7z;*.rar)', '*.zip;*.7z;*.rar'), ('所有文件', '*.*')),
                        )
                except Exception as ex:
                    result['error'] = str(ex)

            t = threading.Thread(target=dlg, daemon=True)
            t.start()
            t.join()
            if result.get('error'):
                raise ApiError('无法打开选择框：' + result['error'], 500)
            src_path = result.get('path')
            if not src_path:
                return {'cancelled': True, 'state': self.state()}

        try:
            rows = self.sw._rows()
            extra_rows = []
            cur_dir = os.path.normcase(os.path.normpath(self.cfg.get('game_dir') or ''))
            for d in (self.cfg.get('game_dirs') or {}).values():
                if not d or os.path.normcase(os.path.normpath(d)) == cur_dir or not find_persistent(d):
                    continue
                try:
                    extra_rows.append(SkinSwapper(d, self.data_dir)._rows())
                except Exception:
                    pass
            mf = thirdmod.scan_and_import(src_path, self._mods_dir(), rows, ASSET_ANY, categorize,
                                          name=name, extra_rows=extra_rows)
        except ValueError as ex:
            raise ApiError(str(ex))
        except Exception as ex:
            raise ApiError(f'扫描第三方 Mod 失败：{ex}')
        finally:
            if tmp_zip and os.path.isfile(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except OSError:
                    pass
        orig_desc = self._name(mf['orig_id']) if mf.get('orig_id') else '未知'
        msg = f'已导入第三方 Mod「{mf["name"]}」：识别 {mf["asset_count"]} 个资源（来自 {orig_desc}）'
        if mf.get('unmatched_count'):
            msg += f'，另有 {mf["unmatched_count"]} 个文件未识别'
        self.log(msg, 'ok')
        return {'imported': mf['id'], 'assetCount': mf['asset_count'], 'unmatchedCount': mf.get('unmatched_count', 0),
                'origId': mf.get('orig_id'), 'state': self.state()}

    def set_mods_plan(self, items):
        from .core import norm_parts
        if not isinstance(items, list):
            raise ApiError('items 必须是列表')
        mdir = self._mods_dir()
        out, seen = [], set()
        for it in items:
            if not isinstance(it, dict):
                continue
            a = str(it.get('target', ''))
            mid = thirdmod.norm_mod_id(it.get('modId', ''))
            if not a or not mid or a in seen or not thirdmod.load_mod(mdir, mid):
                continue
            p = norm_parts(it.get('parts'))
            seen.add(a)
            out.append({'target': a, 'modId': mid, 'parts': list(p) if p else None})
        with self.lock:
            self.cfg['mods'] = out
            self._save_cfg()
        return self.state()

    def mod_action(self, body):
        act = str(body.get('action') or '')
        mid = thirdmod.norm_mod_id(body.get('modId', ''))
        if not mid:
            raise ApiError('缺少 modId')
        if act == 'rename':
            try:
                mf = thirdmod.rename_mod(self._mods_dir(), mid, body.get('name', ''))
                self.log(f'第三方 Mod 已改名为「{mf["name"]}」', 'info')
            except ValueError as ex:
                raise ApiError(str(ex))
            return self.state()
        if act == 'delete':
            name = self._mod_name(mid)
            with self.lock:
                thirdmod.delete_mod(self._mods_dir(), mid)
                self.cfg['mods'] = [x for x in (self.cfg.get('mods') or []) if thirdmod.norm_mod_id(x.get('modId')) != mid]
                self._save_cfg()
            self.log(f'已删除第三方 Mod：{name}', 'info')
            return self.state()
        raise ApiError(f'未知操作：{act}')

    def _card_style(self):
        return norm_styles(self.cfg.get('card_style'))

    def _card_style_applied(self):
        return norm_styles(self.sw.state.get('card_style')) if self.sw and not self.demo else {}

    def card_styles_payload(self):
        if not self.sw or self.demo:
            return {'cards': []}
        try:
            return {'cards': self.sw.card_style_list()}
        except Exception as ex:
            raise ApiError(f'读取卡牌风格失败：{ex}')

    def set_card_style(self, styles, keep_voice=None, voice=None, frame=None):
        """styles：{普通卡 ID: 风格 ID}；keep_voice：其中保留原版语音的卡（不传就保持原设置）；
        frame：暗金卡框（把所有卡的默认卡框换成暗金框，不传就保持原设置）。"""
        if not isinstance(styles, dict):
            raise ApiError('styles 必须是对象')
        st = {k: v for k, v in norm_styles(styles).items() if v}
        if keep_voice is None:
            keep_voice = self.cfg.get('card_style_keepvoice') or []
        if not isinstance(keep_voice, list):
            raise ApiError('keepVoice 必须是列表')
        keep_voice = sorted({int(x) for x in keep_voice if str(x).isdigit() and int(x) in st})
        if voice is None:
            voice = self.cfg.get('card_style_voice', True) is not False
        with self.lock:
            self.cfg['card_style'] = {str(k): v for k, v in st.items()}
            self.cfg['card_style_keepvoice'] = keep_voice
            self.cfg['card_style_voice'] = bool(voice)
            if frame is not None:
                self.cfg['frame_gold'] = bool(frame)
            self._save_cfg()
            if self.sw:
                self.sw.card_style = st
                self.sw.card_style_keepvoice = keep_voice
                self.sw.card_style_voice = bool(voice)
                if frame is not None:
                    self.sw.frame_gold = bool(frame)
        return self.state()

    def _card_faces(self):
        return norm_faces(self.cfg.get('card_faces'))

    def _card_faces_applied(self):
        return norm_faces(self.sw.state.get('card_faces')) if self.sw and not self.demo else []

    def card_faces_payload(self):
        if not self.sw or self.demo:
            return {'cards': [], 'classes': {}}
        try:
            return self.sw.card_face_list()
        except Exception as ex:
            raise ApiError(f'读取卡牌数据失败：{ex}')

    def set_card_faces(self, pairs):
        """pairs：[{target: 显示成别的卡面的卡, source: 用谁的卡面, voice: 语音也换, foil: 用来源卡的动态异画}]。"""
        if not isinstance(pairs, list):
            raise ApiError('pairs 必须是列表')
        faces = norm_faces([(p.get('target'), p.get('source'), p.get('voice', True) is not False, bool(p.get('foil')))
                            for p in pairs if isinstance(p, dict)])
        with self.lock:
            self.cfg['card_faces'] = faces
            self._save_cfg()
            if self.sw:
                self.sw.card_faces = faces
        return self.state()

    def _custom_cards_dir(self):
        return os.path.join(self.data_dir, 'custom_cards')

    def _custom_cards(self):
        return norm_custom_cards(self.cfg.get('custom_cards'))

    def _custom_cards_applied(self):
        return norm_custom_cards(self.sw.state.get('custom_cards')) if self.sw and not self.demo else {}

    def _custom_cards_state(self, data=None):
        cc = self._custom_cards() if data is None else norm_custom_cards(data)
        out = {}
        for cid_s, item in cc.items():
            out[cid_s] = {
                'cid': item['cid'],
                'fit': item['fit'],
                'evoSame': item['evoSame'],
                'normalUrl': f'/img/customcard/{item["normal"]["file"]}',
                'evoUrl': f'/img/customcard/{item["evo"]["file"]}' if item.get('evo') else '',
                'normalSha1': item['normal']['sha1'],
                'evoSha1': item['evo']['sha1'] if item.get('evo') else '',
            }
        return out

    def _prune_custom_card_files(self):
        d = self._custom_cards_dir()
        if not os.path.isdir(d):
            return
        keep = set()
        for src in (self._custom_cards(), self._custom_cards_applied()):
            for item in src.values():
                if item.get('normal') and item['normal'].get('file'):
                    keep.add(item['normal']['file'])
                if item.get('evo') and item['evo'].get('file'):
                    keep.add(item['evo']['file'])
        for fn in os.listdir(d):
            if fn not in keep:
                try:
                    os.remove(os.path.join(d, fn))
                except OSError:
                    pass

    def _card_name(self, cid):
        cid_s = str(cid)
        sw = self.sw
        if sw:
            try:
                labels, _ = sw._labels()
                if f'CN_{cid_s}' in labels:
                    return str(labels[f'CN_{cid_s}'])
            except Exception:
                pass
        return cid_s

    def custom_card_file(self, name):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+\.(png|jpg|jpeg|webp|bmp)', str(name or '')):
            return None
        p = os.path.join(self._custom_cards_dir(), name)
        return p if os.path.isfile(p) else None

    def set_custom_cards(self, body):
        """管理自定义卡面：action = set / update / remove / clear。"""
        import base64
        import hashlib
        import io
        from PIL import Image
        act = str(body.get('action') or 'set')
        if act == 'clear':
            with self.lock:
                self.cfg['custom_cards'] = {}
                self._save_cfg()
                if self.sw:
                    self.sw.custom_cards = {}
                self._prune_custom_card_files()
            self.log('已清空全部自定义卡面', 'info')
            return self.state()

        try:
            cid = int(body.get('cid'))
        except (TypeError, ValueError):
            raise ApiError('无效的卡牌 ID')
        cid_s = str(cid)
        cc = self._custom_cards()

        if act == 'remove':
            with self.lock:
                cc.pop(cid_s, None)
                self.cfg['custom_cards'] = cc
                self._save_cfg()
                if self.sw:
                    self.sw.custom_cards = cc
                self._prune_custom_card_files()
            self.log(f'已移除自定义卡面：{self._card_name(cid)}', 'info')
            return self.state()

        if act == 'update':
            item = cc.get(cid_s)
            if not item:
                raise ApiError('这张卡还没有自定义图片')
            if body.get('fit') in ('cover', 'contain'):
                item['fit'] = body['fit']
            if 'evoSame' in body:
                item['evoSame'] = bool(body['evoSame'])
            if body.get('clearSlot') == 'evo':
                item['evo'] = None
            with self.lock:
                self.cfg['custom_cards'] = norm_custom_cards(cc)
                self._save_cfg()
                if self.sw:
                    self.sw.custom_cards = self._custom_cards()
                self._prune_custom_card_files()
            return self.state()

        if act != 'set':
            raise ApiError(f'未知操作：{act}')

        slot = 'evo' if body.get('slot') == 'evo' else 'normal'
        data = str(body.get('data') or '')
        if ',' in data[:128]:
            data = data.split(',', 1)[1]
        try:
            raw = base64.b64decode(data, validate=False)
        except Exception:
            raise ApiError('图片数据损坏，请重新选择')
        if not raw:
            raise ApiError('没有收到图片内容')
        if len(raw) > self.BG_MAX:
            raise ApiError('图片太大了（请换 30 MB 以内的图片）')
        try:
            with Image.open(io.BytesIO(raw)) as im:
                im = im.convert('RGBA')
                if max(im.size) > 2048:
                    im.thumbnail((2048, 2048), Image.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format='PNG', optimize=False, compress_level=4)
                png_bytes = buf.getvalue()
        except Exception:
            raise ApiError('认不出这张图片，请使用 JPG、PNG、WebP 或 BMP 格式')

        digest = hashlib.sha1(png_bytes).hexdigest()
        fname = f'{cid_s}_{slot[0]}_{digest[:12]}.png'
        out_dir = self._custom_cards_dir()
        os.makedirs(out_dir, exist_ok=True)
        dst = os.path.join(out_dir, fname)
        if not os.path.isfile(dst):
            tmp = dst + '.tmp'
            with open(tmp, 'wb') as fp:
                fp.write(png_bytes)
            os.replace(tmp, dst)

        with self.lock:
            cc = self._custom_cards()
            cur = cc.get(cid_s) or {
                'cid': cid,
                'fit': 'contain' if body.get('fit') == 'contain' else 'cover',
                'evoSame': bool(body.get('evoSame', True)),
                'normal': None,
                'evo': None,
            }
            if body.get('fit') in ('cover', 'contain'):
                cur['fit'] = body['fit']
            if 'evoSame' in body:
                cur['evoSame'] = bool(body['evoSame'])
            cur[slot] = {'file': fname, 'sha1': digest}
            if slot == 'evo' and not cur.get('normal'):
                # 仅先传进化图时也先占位为主图，避免不完整结构
                cur['normal'] = dict(cur['evo'])
            cc[cid_s] = cur
            normed = norm_custom_cards(cc)
            self.cfg['custom_cards'] = normed
            self._save_cfg()
            if self.sw:
                self.sw.custom_cards = normed
            self._prune_custom_card_files()
        self.log(f'已设置自定义卡面（{self._card_name(cid)} · {"进化后" if slot == "evo" else "主卡面"}）', 'ok')
        return self.state()

    def _has_cards(self):
        return bool(self.cfg.get('card_art') or self.cfg.get('card_style') or self.cfg.get('card_faces')
                    or self.cfg.get('frame_gold') or self.cfg.get('foil_scenes')
                    or self.cfg.get('names') or self.cfg.get('custom_cards'))

    # ------------------------------------------------------------ 一代（怀旧服）主战者
    def _classic_pack(self):
        p = self.cfg.get('classic_pack')
        cur = getattr(self, '_cpack', None)
        if not p or not os.path.isfile(p):
            return None
        if cur is not None and cur.path == p:
            return cur
        try:
            self._cpack = classic.Pack(p)
        except Exception as ex:
            self.log(f'一代主战者数据包读不了：{ex}', 'error')
            self._cpack = None
        return self._cpack

    def _classic_plan(self):
        if not CLASSIC_ENABLED:
            return []                    # 入口隐藏期间：已存的一代主战者方案不生效，下次替换会把它们还原
        pk = self._classic_pack()
        out, seen = [], set()
        for x in self.cfg.get('classic') or []:
            a, c = str(x[0]), str(x[1])
            if a in seen or not pk or c not in pk.leaders or c in classic.EXCLUDED_IDS:
                continue
            seen.add(a)
            out.append([a, c])
        return out

    def _classic_noframe(self):
        """选了「不要边框」的目标皮肤（每一组单独选，2026-12-04）。以前只有全局开关：关过的话，当时方案里的各组都算不要。"""
        if 'classic_noframe' in self.cfg:
            return [str(x) for x in self.cfg.get('classic_noframe') or []]
        if self.cfg.get('classic_frames', True) is False:
            return [a for a, _c in self._classic_plan()]
        return []

    def _swap_evo1(self):
        """二代换皮里打开了「一代进化动画」（进化卡牌放左上角）的目标皮肤，默认关闭（2026-12-05）。"""
        return [str(x) for x in self.cfg.get('swap_evo1') or []]

    def set_swap_evo(self, target, on):
        """二代换皮的某一组要不要用一代进化动画。改完点「一键替换」生效。"""
        a = str(target or '')
        if not a.isdigit():
            raise ApiError('皮肤编号不对')
        with self.lock:
            cur = [x for x in self._swap_evo1() if x != a]
            if on:
                cur.append(a)
            self.cfg['swap_evo1'] = sorted(cur)
            self._save_cfg()
        self._sync_classic(self.sw)
        return self.state()

    def _classic_evo1(self):
        """打开了「一代进化动画」（进化卡牌放左上角）的目标皮肤；默认关闭，其余照二代原样（2026-12-05）。"""
        return [str(x) for x in self.cfg.get('classic_evo1') or []]

    def _classic_applied(self):
        if not self.sw or self.demo:
            return []
        return [[str(a), str(c)] for a, c in self.sw.state.get('classic') or []]

    def _sync_classic(self, sw):
        if sw is None:
            return
        sw.classic_pack = self._classic_pack()
        sw.classic = self._classic_plan()
        sw.classic_frames = True                 # 全局开关不用了，改成每一组单独选（classic_noframe）
        sw.classic_noframe = set(self._classic_noframe())
        sw.classic_evo1 = set(self._classic_evo1())
        sw.swap_evo1 = set(self._swap_evo1())
        sw.sleeve1 = self._sleeve1_pack()

    # ------------------------------------------------------------ 一代卡背数据包（卡背选项卡里当来源用）
    def _sleeve1_pack(self):
        p = self.cfg.get('sleeve1_pack')
        cur = getattr(self, '_s1pack', None)
        if not p or not os.path.isfile(p):
            return None
        if cur is not None and cur.path == p:
            return cur
        try:
            self._s1pack = sleeve1.SleevePack(p)
        except Exception as ex:
            self.log(f'一代卡背数据包读不了：{ex}', 'error')
            self._s1pack = None
        return self._s1pack

    def _sleeve1_state(self):
        pk = self._sleeve1_pack()
        return {'count': len(pk.items), 'size': os.path.getsize(pk.path), 'made': pk.meta.get('made', '')} if pk else None

    def _activate_sleeve1(self, dst, cur=''):
        try:
            pk = sleeve1.SleevePack(dst)
            n = len(pk.items)
            pk.close()
        except Exception as ex:
            raise ApiError(f'这不是一代卡背数据包，或文件已损坏：{ex}')
        dst_dir = os.path.join(self.data_dir, 'sleeve1')
        with self.lock:
            self.cfg['sleeve1_pack'] = dst
            self._save_cfg()
            old = getattr(self, '_s1pack', None)
            self._s1pack = None
            self.sleeve_names = None
        if old is not None and old.path != dst:
            old.close()
        self._sync_classic(self.sw)
        if cur and os.path.normcase(cur) != os.path.normcase(dst) and os.path.normcase(os.path.dirname(cur)) == os.path.normcase(dst_dir):
            try:
                os.remove(cur)
            except OSError:
                pass
        msg = f'已导入一代卡背数据包：{n} 个卡背'
        self.log(msg, 'ok')
        return msg, {}

    def import_sleeve1(self, path=None):
        """导入一代卡背数据包（.svsleeve）：复制到工具的数据目录（原文件可以删掉）。"""
        if not path:
            if os.name != 'nt':
                raise ApiError('手机版暂时不能导入一代卡背数据包，请在电脑版里使用')
            result = {}

            def dlg():
                try:
                    from .winpick import pick_file
                    result['path'] = pick_file('选择一代卡背数据包', (('一代卡背数据包', '*.svsleeve'), ('所有文件', '*.*')))
                except Exception as ex:
                    result['error'] = str(ex)
            t = threading.Thread(target=dlg, daemon=True)
            t.start()
            t.join()
            if result.get('error'):
                raise ApiError('无法打开文件选择框：' + result['error'], 500)
            path = result.get('path')
            if not path:
                return self.state()
        path = os.path.normpath(str(path).strip().strip('"'))
        try:
            pk = sleeve1.SleevePack(path)
            pk.close()
        except Exception as ex:
            raise ApiError(f'这不是一代卡背数据包，或文件已损坏：{ex}')
        dst_dir = os.path.join(self.data_dir, 'sleeve1')
        cur = self.cfg.get('sleeve1_pack') or ''

        def fn():
            os.makedirs(dst_dir, exist_ok=True)
            dst = path
            if os.path.normcase(os.path.dirname(os.path.abspath(path))) != os.path.normcase(os.path.abspath(dst_dir)):
                # 每次存成新文件名再切换：旧包这时多半还被打开着（界面在刷新缩略图），Windows 上覆盖会报拒绝访问
                stamp = time.strftime('%Y%m%d-%H%M%S')
                dst = os.path.join(dst_dir, f'sleeve1-{stamp}.svsleeve')
                dst = self._copy_pack(path, dst, '一代卡背数据包')
            return self._activate_sleeve1(dst, cur)
        return self._start_task('import', '导入数据包', fn)

    def _classic_name(self, cid):
        pk = self._classic_pack()
        L = pk.leaders.get(str(cid)) if pk else None
        return classic.leader_name(L) if L else str(cid)

    def _classic_state(self):
        pk = self._classic_pack()
        nf = set(self._classic_noframe())
        nf_done = set(self.sw.applied_noframe()) if self.sw and not self.demo else set()
        e1 = set(self._classic_evo1())
        e1_done = self.sw.applied_evo1() if self.sw and not self.demo else None
        e1_done = {str(x) for x in e1_done} if e1_done is not None else None
        intl = bool(self.sw and not self.demo and self.sw.is_intl())
        return {'pack': {'count': len(pk.leaders), 'made': pk.meta.get('made', ''), 'size': os.path.getsize(pk.path),
                         'texts': bool(pk.meta.get('texts')), 'upscaled': str(pk.meta.get('upscaled') or '')} if pk else None,
                'plan': [{'target': a, 'source': c, 'frame': a not in nf, 'evo1': a in e1} for a, c in self._classic_plan()],
                'applied': [{'target': a, 'source': c, 'frame': a not in nf_done,
                             'evo1': bool(e1_done is not None and a in e1_done)} for a, c in self._classic_applied()],
                'evoSupported': not intl,
                'importing': bool(self.task and self.task.get('kind') == 'import')}

    def classic_payload(self):
        pk = self._classic_pack()
        if not pk:
            return {'leaders': [], 'targets': []}
        leaders = []
        for L in pk.meta.get('leaders', []):
            if str(L['id']) in classic.EXCLUDED_IDS:
                continue
            leaders.append({'id': str(L['id']), 'name': classic.leader_name(L), 'nameJp': (L.get('name') or {}).get('jpn', ''),
                            'cls': L.get('clan', 0), 'clsName': classic.CLASS_ZH.get(L.get('clan', 0), '其他'),
                            'voices': len(L.get('voices') or {}), 'texts': len(L.get('text') or {}),
                            'imgs': sorted(k for k in ('head', 'thumb', 'profile', 'base') if k in L.get('files', {}))})
        # 全部已下载的皮肤都能放；特殊皮肤（豪华进化/专属边框/模型自带进化演出）会借普通皮肤的模型当底子
        targets = [s['id'] for s in self.skins if s.get('downloaded')]
        special = [s['id'] for s in self.skins if s.get('downloaded')
                   and not (s.get('skinType') in (0, 3) and not s.get('hasEvolve'))]
        # 一代边框：有专属边框的一代主战者（其余用一代通用边框），能挂边框的二代皮肤（只有独占专属边框的豪华皮肤）
        try:
            frame_targets = sorted(self.sw.classic_frame_targets()) if self.sw and not self.demo else []
        except Exception:
            frame_targets = []
        for x in leaders:
            fk = classic.frame_key(x['id'])
            x['frame'] = 'own' if fk == x['id'] else ('group' if fk in ('uma', 'sn') else 'default')
        return {'leaders': leaders, 'targets': targets, 'special': special, 'frameTargets': frame_targets,
                'framesOn': self.cfg.get('classic_frames', True) is not False}

    def classic_image(self, cid, key):
        pk = self._classic_pack()
        L = pk.leaders.get(str(cid)) if pk else None
        if not L or key not in ('head', 'thumb', 'profile', 'base', 'win', 'lose', 'log') or key not in L.get('files', {}):
            return None
        return pk.read(L['files'][key])

    def _check_env(self):
        """启动自检：原生组件能不能用、临时目录和数据目录所在的盘还剩多少空间。结果显示在界面顶部。"""
        import tempfile
        try:
            bad = check_components()
        except Exception as ex:
            bad = [repr(ex)]
        tmp = tempfile.gettempdir()
        ft, fd = _free_gb(tmp), _free_gb(self.data_dir)
        low = [(d, f) for d, f in ((tmp, ft), (self.data_dir, fd)) if f is not None and f < LOW_SPACE_GB]
        if bad:
            if ft is not None and ft >= LOW_SPACE_GB * 2:
                why = (f'工具每次启动都要先把组件解压到临时目录（{tmp}），这次没解压完整'
                       f'（{_drive_of(tmp)}现在剩 {ft:.1f} GB，可能是启动时空间不够，或被杀毒软件拦截）。'
                       '请完全关闭工具再重新打开；还不行就把工具加进杀毒软件的信任列表。')
            else:
                free = f'（现在只剩 {ft:.1f} GB）' if ft is not None else ''
                why = (f'多半是{_drive_of(tmp)}空间不足{free}：工具每次启动都要先把组件解压到临时目录（{tmp}），'
                       '空间不够就解压不全。请清理出至少 5 GB 空间，然后完全关闭工具再重新打开（只腾空间不重启没用）。')
            text = f'工具有组件没加载成功（{"；".join(bad)[:240]}）。{why}在这之前替换会大量失败。'
            self.env_problem = {'level': 'danger', 'text': text}
            self.log(text, 'error')
        elif low:
            d, f = min(low, key=lambda x: x[1])
            text = (f'{_drive_of(d)}只剩 {f:.1f} GB 空间。工具的临时文件、替换缓存和导入的数据包都放在这里，空间不够会导致替换失败。'
                    '建议清理出至少 5 GB；导入一代数据包时如果放不下，工具会直接使用原位置的文件，不再复制。')
            if fd is not None and fd < LOW_SPACE_GB and os.path.normcase(self.data_dir) != os.path.normcase(
                    os.path.join(app_dir(), 'data')):
                text += (f'工具的数据目录（{self.data_dir}）也在这个盘：可以先点「全部还原」，再在工具 exe 旁边新建一个叫 '
                         'data 的文件夹，重新打开工具后设置、备份和缓存就都放到 exe 所在的盘了（便携模式）。')
            self.env_problem = {'level': 'warn', 'text': text}
            self.log(text, 'warn')

    def _copy_pack(self, path, dst, label):
        """导入数据包：复制到工具的数据目录，返回最终要用的路径。目标盘空间不够、或复制到一半写满了，
        就不复制，直接用原位置的文件（2026-12-04 用户朋友 C 盘满，2.6 GB 的高清数据包导入失败 4 次）。"""
        import errno
        total = os.path.getsize(path)
        free = _free_gb(os.path.dirname(dst))
        need = total / 2 ** 30 + 0.5

        def in_place(why):
            self.log(f'{label}：{why}，没有复制，直接使用原位置的文件：{path}。'
                     '请不要删除或移动这个文件，否则要重新导入。', 'warn')
            return path
        if free is not None and free < need:
            return in_place(f'{_drive_of(dst)}只剩 {free:.1f} GB，复制需要约 {need:.1f} GB')
        tmp = dst + '.tmp'
        done = 0
        try:
            with open(path, 'rb') as fi, open(tmp, 'wb') as fo:
                while True:
                    b = fi.read(8 << 20)
                    if not b:
                        break
                    fo.write(b)
                    done += len(b)
                    self._progress(done, total, f'正在复制数据包 {done >> 20} / {total >> 20} MB')
            os.replace(tmp, dst)
            return dst
        except OSError as ex:
            try:
                os.remove(tmp)
            except OSError:
                pass
            if ex.errno == errno.ENOSPC:
                return in_place(f'复制到一半{_drive_of(dst)}写满了')
            raise

    def _clean_classic_dir(self, keep):
        """删掉工具目录里不再使用的旧数据包（删不掉的——还被打开着——下次启动时再删）。"""
        d = os.path.join(self.data_dir, 'classic')
        try:
            names = os.listdir(d)
        except OSError:
            return
        for n in names:
            p = os.path.join(d, n)
            if os.path.normcase(p) != os.path.normcase(keep or '') and (n.endswith('.svpack') or n.endswith('.svpack.tmp')):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def _activate_classic(self, dst, cur=''):
        try:
            pk = classic.Pack(dst)
            n = len(pk.leaders)
            pk.close()
        except Exception as ex:
            raise ApiError(f'这不是一代主战者数据包，或文件已损坏：{ex}')
        with self.lock:
            self.cfg['classic_pack'] = dst
            self._save_cfg()
            old = getattr(self, '_cpack', None)
            self._cpack = None
        if old is not None and old.path != dst:
            old.close()
        self._sync_classic(self.sw)
        if cur and os.path.normcase(cur) != os.path.normcase(dst):
            self._clean_classic_dir(dst)
        msg = f'已导入一代主战者数据包：{n} 个主战者'
        self.log(msg, 'ok')
        return msg, {}

    def import_classic(self, path=None):
        """导入一代主战者数据包：复制到工具的数据目录（原文件可以删掉）。"""
        if not path and os.name != 'nt':
            raise ApiError('手机版暂时不能导入一代主战者数据包，请在电脑版里使用')
        if not path:
            result = {}

            def dlg():
                try:
                    from .winpick import pick_file
                    result['path'] = pick_file('选择一代主战者数据包', (('一代主战者数据包', '*.svpack'), ('所有文件', '*.*')))
                except Exception as ex:
                    result['error'] = str(ex)
            t = threading.Thread(target=dlg, daemon=True)
            t.start()
            t.join()
            if result.get('error'):
                raise ApiError('无法打开文件选择框：' + result['error'], 500)
            path = result.get('path')
            if not path:
                return self.state()
        path = os.path.normpath(str(path).strip().strip('"'))
        try:
            pk = classic.Pack(path)
            pk.close()
        except Exception as ex:
            raise ApiError(f'这不是一代主战者数据包，或文件已损坏：{ex}')
        dst_dir = os.path.join(self.data_dir, 'classic')
        cur = self.cfg.get('classic_pack') or ''

        def fn():
            os.makedirs(dst_dir, exist_ok=True)
            dst = path
            if os.path.normcase(os.path.dirname(os.path.abspath(path))) != os.path.normcase(os.path.abspath(dst_dir)):
                # 每次导入存成新文件名再切换，不覆盖旧文件：旧数据包这时多半还被打开着（界面在刷新头像），
                # Windows 上覆盖打开中的文件会报「拒绝访问」（WinError 5）
                stamp = time.strftime("%Y%m%d-%H%M%S")
                dst = os.path.join(dst_dir, f'classic-{stamp}.svpack')
                k = 1
                while os.path.exists(dst):
                    k += 1
                    dst = os.path.join(dst_dir, f'classic-{stamp}-{k}.svpack')
                dst = self._copy_pack(path, dst, '一代主战者数据包')
            return self._activate_classic(dst, cur)
        return self._start_task('import', '导入数据包', fn)

    def set_classic_frames(self, on):
        """一代主战者是否连边框一起换（目标是独占专属边框的豪华皮肤时）。改完点「一键替换」生效。"""
        with self.lock:
            self.cfg['classic_frames'] = bool(on)
            self._save_cfg()
        self._sync_classic(self.sw)
        return self.state()

    def set_classic(self, pairs):
        if not isinstance(pairs, list):
            raise ApiError('pairs 必须是列表')
        pk = self._classic_pack()
        if not pk:
            raise ApiError('请先导入一代主战者数据包')
        ok_targets = set(self.classic_payload()['targets'])
        out, seen = [], set()
        for p in pairs:
            a, c = str(p.get('target', '')), str(p.get('source', ''))
            if not a or a in seen or c not in pk.leaders:
                continue
            if ok_targets and a not in ok_targets:
                raise ApiError(f'{self._name(a)} 不能放一代主战者（这个皮肤的模型还没下载）')
            seen.add(a)
            out.append([a, c])
        noframe = sorted({str(p.get('target')) for p in pairs if p.get('frame') is False} & {a for a, _c in out})
        evo1 = sorted({str(p.get('target')) for p in pairs if p.get('evo1') is True} & {a for a, _c in out})
        with self.lock:
            self.cfg['classic'] = out
            self.cfg['classic_noframe'] = noframe
            self.cfg['classic_evo1'] = evo1
            self._save_cfg()
        self._sync_classic(self.sw)
        return self.state()

    def _kick_precompute(self, swaps):
        """选好方案就在后台预先算好（结果进缓存），点“一键替换”时只剩写文件。"""
        if self.demo or not self.sw or not swaps:
            return

        def done(sec, sw_list):
            if sec >= 3:
                self.log(f'已在后台预先处理好当前方案（用时 {sec:.0f} 秒），点“一键替换”会很快完成', 'ok')

        try:
            self.sw.precompute([tuple(s) for s in swaps], on_done=done)
        except Exception as ex:
            self.log(f'后台预处理没能启动：{ex}', 'debug')

    def set_options(self, opts):
        with self.lock:
            if 'autoRescan' in opts:
                self.cfg['auto_rescan'] = bool(opts['autoRescan'])
            ui = opts.get('ui')
            if isinstance(ui, dict):
                cur = dict(self.cfg.get('ui') or {})
                if ui.get('theme') in ('dark', 'light'):
                    cur['theme'] = ui['theme']
                acc = str(ui.get('accent') or '')
                if re.fullmatch(r'#[0-9a-fA-F]{6}', acc):
                    cur['accent'] = acc.lower()
                if 'bgAlpha' in ui:
                    try:
                        cur['bgAlpha'] = max(0, min(95, int(ui['bgAlpha'])))
                    except (TypeError, ValueError):
                        pass
                # 有背景图片时，界面三块各自的透明度（0 = 不透明）：左侧菜单和顶栏 / 选择卡 / 右栏替换方案
                if isinstance(ui.get('glassA'), dict):
                    ga = dict(cur.get('glassA') or {})
                    for k in ('side', 'pick', 'rp'):
                        try:
                            if k in ui['glassA']:
                                ga[k] = max(0, min(90, int(ui['glassA'][k])))
                        except (TypeError, ValueError):
                            pass
                    cur['glassA'] = ga
                self.cfg['ui'] = cur
            self._save_cfg()
        return self.state()

    # ------------------------------------------------------------ tasks
    def _require_game(self):
        if not self.sw:
            raise ApiError('请先选择影之诗的安装目录')

    def _game_files_locked(self):
        """游戏进程如果只是没退干净、文件其实没被占用，就不该拦着不让替换。"""
        per = getattr(self.sw, 'persist', None) if self.sw else None
        if not per:
            return True
        paths = [os.path.join(per, 'meta')]
        try:
            for name in sorted(os.listdir(os.path.join(per, 'dat')))[:3]:
                paths.append(os.path.join(per, 'dat', name))
        except OSError:
            pass
        for q in paths:
            try:
                with open(q, 'r+b'):
                    pass
            except FileNotFoundError:
                continue
            except OSError:
                return True
        return False

    def _game_busy(self):
        """替换前实时复查游戏进程；刚关掉时缓存里可能还留着名字，所以这里要现场再查一次。"""
        if self.demo:
            return None
        try:
            name = game_running()
        except Exception:
            name = None
        with self.lock:
            self.running = name
        return name

    def _require_idle(self):
        busy = self._game_busy()
        if busy:
            raise ApiError(f'游戏正在运行（{busy}），请先完全退出游戏再操作', 409)
        if self.task:
            raise ApiError('正在执行：' + self.task['label'] + '，请稍候', 409)

    def _start_task(self, kind, label, fn):
        with self.lock:
            if self.task:
                raise ApiError('正在执行：' + self.task['label'] + '，请稍候', 409)
            self.task = {'kind': kind, 'label': label, 'done': 0, 'total': 0, 'text': '准备中…',
                         'started': time.time()}

        def run():
            ok, summary, extra = True, '', {}
            try:
                summary, extra = fn()
                if kind in ('apply', 'revert'):
                    self._set_health(False, '替换已是最新' if kind == 'apply' else '已还原')
            except Exception as ex:
                ok, summary = False, str(ex)
                self.log(f'{label}失败：{ex}', 'error')
                self.log(traceback.format_exc(), 'debug')
            if kind in ('apply', 'revert'):
                self.refresh_meta()
            with self.lock:
                self.task = None
                self.result_seq += 1
                self.result = {'seq': self.result_seq, 'kind': kind, 'ok': ok, 'summary': summary,
                               'time': time.time(), **(extra or {})}

        threading.Thread(target=run, daemon=True).start()
        return self.state()

    def _progress(self, k, n, text):
        with self.lock:
            if self.task:
                self.task.update(done=k, total=n, text=text)

    def _do_apply(self, swaps, only=None):
        if self.demo:
            return self._demo_apply(swaps)
        changed, report = self.sw.apply(swaps, progress=self._progress, only=only)
        for line in report:
            self.log(line.strip(), 'info')
        st = getattr(self.sw, 'last_stats', {}) or {}
        summary = f'替换完成：{changed} 个资源 · {st.get("labels", 0)} 条字幕'
        if st.get('evolve') or st.get('native'):
            summary += ' · 豪华进化演出已启用'
        if st.get('too_big'):
            summary += f' · {st["too_big"]} 个因体积放不下跳过'
        if st.get('no_target'):
            summary += f' · {st["no_target"]} 个原皮肤没有对应资源'
        if st.get('skipped'):
            summary += f' · {st["skipped"]} 个未下载已跳过'
        if st.get('failed'):
            summary += f' · {st["failed"]} 个失败'
        self.log(summary + '。启动游戏即可看到效果', 'ok')
        return summary, {k: st.get(k, 0) for k in ('changed', 'labels', 'skipped', 'failed', 'too_big', 'no_target')}

    def _do_revert(self):
        if self.demo:
            n = len(self.demo_applied)
            for k in range(20):
                self._progress(k, 20, '还原中…')
                time.sleep(0.03)
            self.demo_applied = []
            summary = f'已全部还原（演示模式，{n} 组方案）'
        else:
            reverted, skipped = self.sw.revert_all()
            summary = f'已全部还原：{reverted} 个条目' + (f'（{skipped} 个已被游戏更新，无需还原）' if skipped else '')
        self.log(summary, 'ok')
        return summary, {}

    # ------------------------------------------------------------ 按组替换
    def _group_label(self, kind, a, b, parts=None):
        if kind == 'home':
            return f'主页插画 {self._home_name(a)} ← {self._home_name(b)}'
        if kind == 'sleeve':
            return f'卡背 {self._sleeve_name(a)} ← {self._sleeve_name(b)}'
        if kind == 'classic':
            return f'{self._name(a)} ← 一代 {self._classic_name(b)}'
        if kind == 'mod' or str(b).startswith(thirdmod.MOD_PREFIX):
            note = '' if parts is None else f'（只换 {len(parts)} 部分）'
            return f'{self._name(a)} ← 第三方 Mod：{self._mod_name(b)}{note}'
        note = '' if parts is None else f'（只换 {len(parts)} 部分）'
        return f'{self._name(a)} ← {self._name(b)}{note}'

    def apply_groups(self):
        """替换方案按组列出（一组 = 一个目标皮肤 / 一张主页插画 / 卡面类设置），带状态：
        done 已生效、new 待应用、changed 有改动、remove 待取消（方案里删了、游戏里还是替换后的）。"""
        if not self.sw or self.demo:
            return {'groups': []}
        from .core import SkinSwapper as _S
        want, have = {}, {}
        kind_of = lambda b, parts: (
            'home' if parts == ('home',) else
            'sleeve' if parts == SLEEVE_PARTS else
            'mod' if str(b).startswith(thirdmod.MOD_PREFIX) else 'skin'
        )  # noqa: E731
        for a, b, parts in self._engine_swaps():
            want[_S.group_of(a, parts)] = (kind_of(b, parts), a, b, parts)
        for a, b, parts in swap_list(self._applied_all()):
            have[_S.group_of(a, parts)] = (kind_of(b, parts), a, b, parts)
        for a, c in self._classic_plan():
            want.setdefault(f'skin:{a}', ('classic', a, c, None))
        for a, c in self._classic_applied():
            have.setdefault(f'skin:{a}', ('classic', a, c, None))
        out = []
        for key in list(want) + [k for k in have if k not in want]:
            w, h = want.get(key), have.get(key)
            st = 'done' if w and h == w else 'new' if w and not h else 'changed' if w else 'remove'
            kind, a, b, parts = w or h
            out.append({'key': key, 'kind': kind, 'status': st, 'label': self._group_label(kind, a, b, parts),
                        'was': self._group_label(h[0], h[1], h[2], h[3]) if h and st == 'changed' else ''})
        # 卡面类设置（异画、风格、互换、普卡变闪卡）算一组
        keep_now = self.sw.keepvoice_effective() if self.sw else []
        keep_done = sorted(map(int, self.sw.state.get('card_style_keepvoice') or [])) if self.sw else []
        cw = (sorted(self._card_art()), self._card_style(), sorted(self._card_quiet()), self._card_faces(),
              keep_now, self._foil_scenes())
        ch = (sorted(self._card_art_applied()), self._card_style_applied(), sorted(self._card_quiet_applied()),
              self._card_faces_applied(), keep_done, self._foil_scenes_applied())
        n_w = len(cw[0]) + len(cw[1]) + len(cw[3]) + len(cw[5])
        n_h = len(ch[0]) + len(ch[1]) + len(ch[3]) + len(ch[5])
        if n_w or n_h:
            def desc(x):
                parts = [f'异画 {len(x[0])} 张'] if x[0] else []
                parts += [f'风格 {len(x[1])} 张'] if x[1] else []
                parts += [f'卡面互换 {len(x[3])} 张'] if x[3] else []
                if x[5]:
                    parts.append('普卡闪卡（' + '/'.join(FOIL_SCENE_LABELS.get(s, s) for s in x[5]) + '）')
                return '卡面：' + ('、'.join(parts) or '全部取消')
            st = 'done' if cw == ch else 'new' if not n_h else 'changed' if n_w else 'remove'
            out.append({'key': 'cards', 'kind': 'cards', 'status': st, 'label': desc(cw),
                        'was': desc(ch) if st == 'changed' else ''})
        cc_w = self._custom_cards()
        cc_h = self._custom_cards_applied()
        for cid_s in sorted(set(cc_w) | set(cc_h), key=lambda x: int(x) if x.isdigit() else 0):
            w_item, h_item = cc_w.get(cid_s), cc_h.get(cid_s)
            w_sig = custom_cards_sig({cid_s: w_item}) if w_item else []
            h_sig = custom_cards_sig({cid_s: h_item}) if h_item else []
            st = 'done' if w_item and w_sig == h_sig else 'new' if w_item and not h_item else 'changed' if w_item else 'remove'
            out.append({
                'key': f'customcard:{cid_s}',
                'kind': 'customcard',
                'status': st,
                'label': f'自定义卡面：{self._card_name(cid_s)}',
                'was': '',
            })
        stale = bool(self.sw.logic_stale()) if self.sw else False
        return {'groups': out, 'stale': stale}

    def apply(self, groups=None):
        if groups is not None:
            return self.apply_only(groups)
        self._require_game()
        self._require_idle()
        swaps = self._engine_swaps()
        self._sync_classic(self.sw)
        if not swaps and not self._has_cards() and not self._classic_plan():
            return self._start_task('revert', '还原', self._do_revert)
        art = self._card_art()
        sty = self._card_style()
        self.log('开始替换：' + '，'.join([(f'主页插画 {self._home_name(a)} → {self._home_name(b)}' if parts == ('home',) else
                                           f'卡背 {self._sleeve_name(a)} → {self._sleeve_name(b)}' if parts == SLEEVE_PARTS else
                                           f'{self._name(a)} ← 第三方 Mod：{self._mod_name(b)}' if str(b).startswith(thirdmod.MOD_PREFIX) else
                                           f'{self._name(a)} → {self._name(b)}' + ('' if parts is None else f'（只替换 {len(parts)} 部分）'))
                                          for a, b, parts in swap_list(swaps)] + ([f'卡面异画 {len(art)} 张'] if art else [])
                                         + ([f'卡牌风格 {len(sty)} 张'] if sty else [])
                                         + (['暗金卡框'] if self._frame_gold() else [])
                                         + ([f'普卡闪卡（{"/".join(FOIL_SCENE_LABELS.get(s, s) for s in self._foil_scenes())}）']
                                            if self._foil_scenes() else [])
                                         + ([f'卡牌改名 {len(self._names())} 张'] if self._names() else [])
                                         + ([f'卡面互换 {len(self._card_faces())} 张'] if self._card_faces() else [])
                                         + ([f'自定义卡面 {len(self._custom_cards())} 张'] if self._custom_cards() else [])
                                         + [f'一代主战者 {self._classic_name(c)} → {self._name(a)}' for a, c in self._classic_plan()]), 'info')
        return self._start_task('apply', '替换', lambda: self._do_apply(swaps))

    def apply_only(self, groups):
        """只替换选中的组，其它组在游戏里的文件原样不动。"""
        self._require_game()
        self._require_idle()
        if not isinstance(groups, list) or not groups:
            raise ApiError('先勾选要替换的项')
        valid = {g['key']: g for g in self.apply_groups()['groups']}
        only = [str(k) for k in groups if str(k) in valid]
        if not only:
            raise ApiError('选中的项已经不在方案里了，请刷新后重试')
        swaps = self._engine_swaps()
        self._sync_classic(self.sw)
        self.log('只替换选中的：' + '，'.join(('取消 ' if valid[k]['status'] == 'remove' else '') + valid[k]['label']
                                             for k in only), 'info')
        return self._start_task('apply', '替换', lambda: self._do_apply(swaps, only))

    def revert(self, clear_plan=True):
        self._require_game()
        self._require_idle()
        if clear_plan:
            with self.lock:
                self.cfg['swaps'] = []
                self.cfg['home_swaps'] = []
                self.cfg['sleeves'] = []
                self.cfg['card_art'] = []
                self.cfg['card_style'] = {}
                self.cfg['card_quiet'] = []
                self.cfg['card_style_keepvoice'] = []
                self.cfg['card_faces'] = []
                self.cfg['frame_gold'] = False
                self.cfg['foil_scenes'] = []
                self.cfg['names'] = {}
                self.cfg['custom_cards'] = {}
                self.cfg['mods'] = []
                if self.sw:
                    self.sw.card_art = []
                    self.sw.frame_gold = False
                    self.sw.foil_scenes = []
                    self.sw.names = {}
                    self.sw.card_style = {}
                    self.sw.card_quiet = []
                    self.sw.card_style_keepvoice = []
                    self.sw.card_faces = []
                    self.sw.custom_cards = {}
                self._prune_custom_card_files()
                self._save_cfg()
        return self._start_task('revert', '还原', self._do_revert)

    def _needs_update(self, swaps):
        if self.demo:
            need = sorted(map(list, swaps)) != sorted(self.demo_applied)
            return need, ('替换方案有变化' if need else '没有变化')
        if not swaps and not self._has_cards() and not self._applied_all() and not self._foil_scenes_applied():
            return False, '没有设置替换'
        return self.sw.needs_update(swaps)

    def _set_health(self, need, reason):
        with self.lock:
            self.health = {'need': bool(need), 'reason': reason, 'time': time.time()}

    def check(self):
        self._require_game()
        swaps = self._engine_swaps()
        need, why = self._needs_update(swaps)
        self._set_health(need, why)
        self.log(('需要更新：' if need else '检查完成：') + why, 'warn' if need else 'ok')
        return {'need': need, 'reason': why, 'state': self.state()}

    def auto_check(self, allow_apply=True):
        """载入后自动检查替换是否仍然有效；开启了自动扫描时，需要就自动重新替换。"""
        swaps = self._engine_swaps()
        if not self.sw:
            return
        try:
            need, why = self._needs_update(swaps)
        except Exception as ex:
            self.log(f'自动扫描失败：{ex}', 'error')
            return
        self._set_health(need, why)
        if not need:
            if swaps:
                self.log('启动检查：替换仍然有效，没有新增资源', 'ok')
            return
        self.log(f'启动检查：{why}', 'warn')
        if not allow_apply or not swaps:
            self.log('点“一键替换”即可重新应用', 'warn')
            return
        if self.running and not self.demo:
            self.log('游戏正在运行，暂不自动更新；退出游戏后点“一键替换”', 'warn')
            return
        try:
            self._start_task('apply', '自动更新', lambda: self._do_apply(swaps))
        except ApiError as ex:
            self.log(str(ex), 'warn')

    def _name(self, sid):
        for s in self.skins:
            if s['id'] == str(sid):
                return f'{s["name"]}({sid})'
        return str(sid)

    def _demo_apply(self, swaps):
        total = 0
        plans = []
        for a, b, _ in swap_list(swaps):
            p = self.sw.preview(a, b)
            plans.append(p)
            total += p['total']
        k = 0
        for p in plans:
            for c in p['categories']:
                for it in c['items']:
                    k += 1
                    self._progress(k, total, it['name'])
                    time.sleep(0.035)
        self.demo_applied = [list(s) for s in swaps]
        summary = f'替换完成（演示模式，未写入游戏）：{total} 项'
        self.log(summary, 'ok')
        return summary, {'changed': total, 'labels': 0, 'skipped': 0, 'failed': 0}

    # ------------------------------------------------------------ 120 帧
    def _intl_game(self):
        """现在选中的是不是国际服：国际服的 meta 是 SQLite3MC 加密的，国服/手机版是明文 SQLite。"""
        sw = self.sw
        meta = getattr(sw, 'meta', None) if sw else None
        if not meta or not os.path.isfile(meta):
            return False
        try:
            from . import intl
            return intl.is_encrypted(meta)
        except Exception:
            return False

    def refresh_fps(self):
        """重新读热更新代码的帧率状态（几份副本 × 2 个文件，零点几秒；载入目录、切换、游戏退出时调用）。"""
        g = self.cfg.get('game_dir') or ''
        info = None
        intl_game = self._intl_game()
        if g and not self.demo:
            try:
                if intl_game:
                    # 国际服没有 Hotfix 程序集，帧率函数编译在 GameAssembly.dll 里，走原生补丁
                    st = fps_intl.status(g)
                else:
                    st = fps.status(g)
                info = {'state': st['state'], 'version': st['version'], 'error': st['error'],
                        'canOn': st['can_on'], 'canOff': st['can_off'], 'intl': intl_game,
                        'phone': bool(st.get('phone')), 'needCap': bool(st.get('need_cap'))}
            except Exception as ex:
                info = {'state': 'unknown', 'version': '', 'error': str(ex), 'canOn': False, 'canOff': False,
                        'intl': intl_game}
            info['hz'] = fps.refresh_rate()
        with self.lock:
            self.fps = info
            if info and self.cfg.get('fps120') is None and info['state'] in ('120', '60'):
                # 第一次见到时以游戏文件为准（之前可能用独立的帧率工具开过）
                self.cfg['fps120'] = info['state'] == '120'
                self._save_cfg()
        return info

    def keep_fps(self, allow=True):
        """开关开着，但游戏下载新的热更新代码时把补丁盖掉了：自动重新开启（游戏下次启动才加载新代码）。"""
        try:
            info = self.refresh_fps()
        except Exception as ex:
            self.log(f'读取帧率状态失败：{ex}', 'debug')
            return
        if info and self.cfg.get('fps120') and info['state'] == '120' and info.get('needCap') and allow \
                and not self.task and not self.running and not fps.game_running(self.cfg.get('game_dir')):
            # 手机版：旧版工具开的 120 帧没有限制分辨率，补上（降低发热，帧率不变）
            try:
                lines = []
                fps.enable_120(self.cfg.get('game_dir'), log=lines.append)
                for x in lines:
                    self.log(x, 'debug')
                self.log('120 帧降发热：已把最高渲染分辨率限制在 894（游戏设置里「相机分辨率」100% 档原来是手机原生分辨率），帧率仍是 120', 'ok')
            except Exception as ex:
                self.log(f'120 帧降发热没能打上：{ex}', 'warn')
            self.refresh_fps()
            return
        if not info or not self.cfg.get('fps120') or info['state'] == '120':
            return
        if not info['canOn']:
            self.log(f'120 帧补丁被游戏更新覆盖了，但这一版游戏代码认不出来，暂时开不了（{info["error"] or "格式变了"}）', 'warn')
            return
        if not allow or not self.cfg.get('auto_rescan', True):
            self.log('游戏更新覆盖了 120 帧补丁，到「设置」里打开「120 帧」开关即可重新开启', 'warn')
            return
        if self.running or fps.game_running(self.cfg.get('game_dir')):
            self.log('游戏更新覆盖了 120 帧补丁，退出游戏后会自动重新开启', 'warn')
            return
        try:
            self._fps_switch(True, auto=True)
        except ApiError as ex:
            self.log(str(ex), 'warn')

    def launch_game(self):
        """不经过 MuMu 模拟器，直接用合作版启动器启动影之诗高清版（做法同桌面的「影之诗高清版（免模拟器）」快捷方式）。"""
        if os.name != 'nt' or self.demo:
            raise ApiError('只有电脑版能直接启动游戏')
        exe = find_launcher(self.cfg.get('launcher_path'))
        self.launcher = exe
        if not exe:
            raise ApiError('没找到影之诗高清版的启动器（MuMuGamePartnership\\Shadowverse\\launcher.exe），'
                           '请确认装过「MuMu模拟器x影之诗高清版」')
        if self.task:
            raise ApiError('正在替换或还原，等它完成后再启动游戏')
        run = game_running()
        if run:
            raise ApiError(f'游戏已经在运行了（{run}）')
        ver = self.cfg.get('launcher_ver') or LAUNCHER_VER
        arg = f'authToken=Shadowverse_{ver}_{launcher_token()}'
        try:
            subprocess.Popen([exe, arg], cwd=os.path.dirname(exe), env=clean_env(),
                             creationflags=0x00000008 | 0x00000200, close_fds=True,      # 独立进程，工具关了游戏照常
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as ex:
            raise ApiError(f'启动失败：{ex}')
        self.log(f'已启动游戏（免模拟器）：{exe}', 'ok')
        return self.state()

    def set_fps(self, on):
        g = self.cfg.get('game_dir') or ''
        if self.demo:
            raise ApiError('演示模式不能切换帧率')
        if not g:
            raise ApiError('请先选择影之诗的安装目录')
        if self._game_busy() or fps.game_running(g):
            raise ApiError('游戏正在运行，请先完全退出游戏再切换帧率', 409)
        self._fps_switch(bool(on))
        return self.state()

    def _fps_switch(self, on, auto=False):
        label = '开启 120 帧' if on else '恢复原版 60 帧'
        with self.lock:
            if self.task:
                raise ApiError('正在执行：' + self.task['label'] + '，请稍候', 409)
            # 占住任务位，免得和“一键替换”（卡面异画也改 View.bytes）同时写文件
            self.task = {'kind': 'fps', 'label': label, 'done': 0, 'total': 0, 'text': '', 'started': time.time()}
        lines = []
        intl_game = self._intl_game()
        try:
            mod = fps_intl if intl_game else fps
            (mod.enable_120 if on else mod.restore_60)(self.cfg.get('game_dir'), log=lines.append)
        except Exception as ex:
            for x in lines:
                self.log(x, 'debug')
            self.log(f'{label}失败：{ex}', 'error')
            self.log(traceback.format_exc(), 'debug')
            raise ApiError(f'{label}失败：{ex}', 500)
        finally:
            with self.lock:
                self.task = None
            self.refresh_fps()
        for x in lines:
            self.log(x, 'debug')
        with self.lock:
            self.cfg['fps120'] = on
            self._save_cfg()
        if on:
            if intl_game:
                self.log(('帧率补丁被游戏更新覆盖了，已自动重新开启' if auto else '已开启 120 帧')
                         + '。重新打开游戏，游戏设置里选「60」那一档实际就是 120 帧（国际服的档位文字改不了，界面上仍显示 60 / 30）', 'ok')
            else:
                self.log(('游戏更新覆盖了 120 帧补丁，已自动重新开启' if auto else '已开启 120 帧')
                         + '。重新打开游戏，在游戏设置里把「帧率」选成 120 即可', 'ok')
            if not intl_game and fps.is_android(self.cfg.get('game_dir')):
                self.log('为了降低发热，最高渲染分辨率限制在 894（游戏设置里「相机分辨率」100% 档原来是手机原生分辨率），帧率仍是 120', 'info')
            self.log('注意：游戏提示有版本更新时，请先关闭「120 帧」开关，更新完成后再开启', 'warn')
        else:
            self.log('已恢复原版 60 帧，重新打开游戏生效（游戏设置里的帧率回到 60 / 30 两档）', 'ok')

    # ------------------------------------------------------------ 国际服口令（动态解密）
    def intl_info(self):
        """国际服 meta 的口令状态（国服/手机版返回 encrypted=False，界面上不显示这一块）。"""
        from . import intl
        info = {'encrypted': False, 'keyFile': False, 'builtin': True, 'canAuto': False}
        sw = self.sw
        if not sw or self.demo:
            return info
        meta = getattr(sw, 'meta', None)
        if not meta or not os.path.isfile(meta):
            return info
        try:
            info['encrypted'] = intl.is_encrypted(meta)
        except Exception:
            return info
        if not info['encrypted']:
            return info
        try:
            info['keyFile'] = os.path.isfile(os.path.join(self.data_dir, intl.KEY_FILE))
            info['builtin'] = intl.read_key(self.data_dir) == intl.BUILTIN_KEY
            info['canAuto'] = bool(intl.libnative_path(meta)) and os.name == 'nt'
        except Exception:
            info['canAuto'] = False
        return info

    def capture_intl_key(self):
        """国际服口令过期/失效：让游戏自己启动一次，从 libnative!sqlite3_key_v2 读出 44 字节口令。

        做法见 metakey 模块：只在启动瞬间下一次性断点，读到口令后恢复断点、立刻脱离调试并关掉游戏。"""
        if self.demo:
            raise ApiError('演示模式不能自动获取口令')
        if os.name != 'nt':
            raise ApiError('自动获取口令只支持 Windows 电脑版')
        self._require_game()
        from . import intl
        meta = getattr(self.sw, 'meta', None)
        if not meta or not intl.is_encrypted(meta):
            raise ApiError('当前用的不是加密的国际服 meta，不需要获取口令')
        if not intl.libnative_path(meta):
            raise ApiError('找不到游戏自带的 libnative.dll（应在 …_Data\\Plugins\\x86_64 下）')
        if self.task:
            raise ApiError('正在执行：' + self.task['label'] + '，请稍候', 409)
        if self._game_busy() or game_running():
            raise ApiError('游戏正在运行，请先完全退出游戏再自动获取口令', 409)
        dat = os.path.join(os.path.dirname(meta), 'dat')
        if not os.path.isdir(dat):
            raise ApiError('找不到国际服的缓存目录：' + dat)
        sw = self.sw

        def fn():
            self.log('自动获取国际服口令：会启动游戏一次（通常半分钟内），拿到口令后自动关掉游戏', 'warn')
            key = intl.capture_key(dat, self.data_dir, timeout=90.0, restart=False,
                                   log=lambda m: self.log(m, 'info'))
            self.refresh_meta()
            self.log('国际服口令已更新，现在可以正常读取资源索引了', 'ok')
            if sw is self.sw:
                self._start_catalogue(auto_check=False)     # 用新口令重新读一遍皮肤列表
            return '已获取国际服口令（%d 字节）' % len(key), {}

        return self._start_task('intlkey', '获取国际服口令', fn)

    # ------------------------------------------------------------ 工具新版本
    def check_app_update(self, auto=False):
        """后台对比 GitHub 上的版本（启动时自动查一次；界面上点版本号可以再查）。"""
        with self.lock:
            if self.app_update_checking:
                return self.state()
            self.app_update_checking = True

        def run():
            try:
                info = updates.check(VERSION, f'Shadowverse-Toolbox/{VERSION}')
                info['time'] = time.time()
                if info['newer']:
                    self.log(f'发现新版本 v{info["latest"]}（当前 v{VERSION}），点左上角的版本号即可自动更新', 'warn')
                elif not auto:
                    self.log(f'已是最新版本（v{VERSION}）', 'ok')
            except Exception as ex:
                info = {'error': str(ex), 'time': time.time()}
                if not auto:
                    self.log(f'检查新版本失败：{ex}', 'warn')
            with self.lock:
                self.app_update = info
                self.app_update_checking = False

        threading.Thread(target=run, daemon=True).start()
        return self.state()

    def can_install(self):
        """能不能一键更新：返回 (能否, 不能的原因)。"""
        info = self.app_update or {}
        if not info.get('newer'):
            return False, '已是最新版本'
        if not getattr(sys, 'frozen', False):
            return False, '从源码运行时不能自动更新'
        if not info.get('download'):
            return False, '这个版本在 GitHub 上还没有可下载的 exe'
        return True, ''

    def install_update(self):
        """下载新版 exe → 校验 → 旧 exe 改名成 .old（运行中的 exe 不能覆盖，但能改名）→ 新 exe 放到原来的名字 → 重启。"""
        ok, why = self.can_install()
        if not ok:
            raise ApiError(why)
        exe = sys.executable
        folder = os.path.dirname(exe)
        if not _writable(folder):
            raise ApiError(f'工具所在的文件夹不能写入（{folder}），没法自动更新。请打开更新页面手动下载')
        info = dict(self.app_update)
        ver = info['latest']
        self.log(f'开始下载新版本 v{ver}' + (f'（{info["size"] / 1048576:.1f} MB）' if info.get('size') else ''), 'info')

        def prog(done, total):
            mb = done / 1048576
            self._progress(done, total, f'{mb:.1f} / {total / 1048576:.1f} MB' if total else f'{mb:.1f} MB')

        def fn():
            new = exe + '.download'
            updates.download_exe(info, new, f'Shadowverse-Toolbox/{VERSION}', prog)
            self._progress(1, 1, '下载完成，正在替换…')
            old = exe + '.old'
            try:
                if os.path.exists(old):
                    os.remove(old)
            except OSError:
                old = f'{exe}.old-{int(time.time())}'
            os.replace(exe, old)
            try:
                os.replace(new, exe)
            except OSError:
                os.replace(old, exe)            # 新的放不上去就把旧的改回来
                raise
            self.log(f'已下载并替换成 v{ver}（校验通过），正在重新打开工具…', 'ok')
            threading.Thread(target=self._restart, args=(exe,), daemon=True).start()
            return f'已更新到 v{ver}，正在重新打开…', {'restart': True, 'version': ver}

        return self._start_task('update', '更新工具', fn)

    def _restart(self, exe):
        """关掉本进程的 HTTP 服务（让出端口），启动新版 exe，然后退出。界面窗口会自己连上新版并刷新。"""
        time.sleep(1.5)                         # 让界面先收到“正在重新打开”的结果
        try:
            if self.httpd:
                self.httpd.shutdown()
                self.httpd.server_close()
        except Exception:
            pass
        try:
            launch_exe(exe, restart_args(self.port), os.path.join(self.data_dir, 'restart.log'))
        except Exception as ex:
            print(f'启动新版本失败：{ex}', flush=True)
            try:
                os.startfile(exe)
            except OSError:
                pass
        self.quit_event.set()

    def open_path(self, what):
        if what == 'release':
            # 只打开本仓库的页面（地址来自版本检查结果）
            info = self.app_update or {}
            url = info.get('url') or updates.RELEASES_URL
            if not str(url).startswith(updates.REPO_URL):
                url = updates.RELEASES_URL
            os.startfile(url)
            return {'ok': True}
        path = {'game': self.cfg.get('game_dir'), 'data': self.data_dir}.get(what)
        if not path or not os.path.isdir(path):
            raise ApiError('目录不存在')
        os.startfile(path)
        return {'ok': True}


# ======================================================================= HTTP
class Handler(BaseHTTPRequestHandler):
    backend: Backend = None
    web_dir: str = None
    server_version = 'Shadowverse-Toolbox/' + VERSION
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    # ---------------------------------------------------------------- helpers
    def _send(self, status, body: bytes, ctype, headers=None):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self._send(status, body, 'application/json; charset=utf-8', {'Cache-Control': 'no-store'})

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if not n:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode('utf-8') or '{}')
        except Exception:
            raise ApiError('请求格式错误')

    def _touch(self):
        self.backend.last_seen = time.time()
        self.backend.bye_at = None          # 页面刷新时会先发 bye 再重新连上，连上了就不算关闭

    # ---------------------------------------------------------------- GET
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        qs = urllib.parse.parse_qs(url.query)
        b = self.backend
        try:
            if path.startswith('/api/'):
                self._touch()
                if path == '/api/ping':
                    return self._json({'app': APP_ID, 'version': VERSION, 'build': build_id()})
                if path == '/api/state':
                    return self._json(b.state())
                if path == '/api/skins':
                    return self._json(b.skins_payload())
                if path == '/api/homes':
                    return self._json(b.homes_payload())
                if path == '/api/sleeve_list':
                    return self._json(b.sleeves_payload())
                if path == '/api/card_styles':
                    return self._json(b.card_styles_payload())
                if path == '/api/names':
                    return self._json(b.names_payload())
                if path == '/api/avatar_thumb':
                    nm = (qs.get('name') or [''])[0]
                    return self._send(200, b.avatar_thumb_bytes(nm), 'image/webp', {'Cache-Control': 'no-store'})
                if path == '/api/avatar':
                    return self._json(b.avatar_payload())

                if path == '/api/card_faces':
                    return self._json(b.card_faces_payload())
                if path == '/api/cards':
                    return self._json(b.cards_payload())
                if path == '/api/log':
                    return self._json(b.logs_after(int((qs.get('after') or ['0'])[0] or 0)))
                if path == '/api/log/export':
                    txt = b.export_logs().encode('utf-8-sig')
                    fname = f'svwb-toolbox-log-{time.strftime("%Y%m%d-%H%M%S")}.txt'
                    return self._send(200, txt, 'text/plain; charset=utf-8', {
                        'Cache-Control': 'no-store',
                        'Content-Disposition': f'attachment; filename="{fname}"',
                    })
                if path == '/api/preview':
                    return self._json(b.preview((qs.get('target') or [''])[0], (qs.get('source') or [''])[0]))
                if path == '/api/profiles':
                    return self._json(b.profiles())
                if path == '/api/groups':
                    return self._json(b.apply_groups())
                if path == '/api/detect':
                    return self._json({'dirs': b.detect()})
                if path == '/api/classic':
                    return self._json(b.classic_payload())
                if path == '/api/mods':
                    return self._json(b.mods_payload())
                raise ApiError('未知接口', 404)
            m = re.fullmatch(r'/img/mod/(m_[A-Za-z0-9_-]+)', path)
            if m:
                p = thirdmod.thumb_path(b._mods_dir(), m.group(1))
                if not p:
                    return self._send(404, b'', 'image/webp', {'Cache-Control': 'no-cache'})
                with open(p, 'rb') as fp:
                    ctype = 'image/png' if p.endswith('.png') else 'image/webp'
                    return self._send(200, fp.read(), ctype, {'Cache-Control': 'max-age=86400'})
            m = re.fullmatch(r'/classic/([a-z]+)/(\d{1,10})\.webp', path)
            if m:
                data = b.classic_image(m.group(2), m.group(1))
                if data is None:
                    return self._send(404, b'', 'image/webp')
                return self._send(200, data, 'image/webp', {'Cache-Control': 'max-age=86400'})
            if path == '/bg':
                f, ctype = b.bg_file()
                if not f:
                    return self._send(404, b'', 'text/plain')
                with open(f, 'rb') as fp:
                    return self._send(200, fp.read(), ctype, {'Cache-Control': 'no-cache'})
            m = re.fullmatch(r'/img/customcard/([A-Za-z0-9_.-]+\.(?:png|jpg|jpeg|webp|bmp))', path)
            if m:
                p = b.custom_card_file(m.group(1))
                if not p:
                    return self._send(404, b'', 'image/png', {'Cache-Control': 'no-cache'})
                with open(p, 'rb') as fp:
                    return self._send(200, fp.read(), 'image/png', {'Cache-Control': 'max-age=86400'})
            m = re.fullmatch(r'/img/([a-z]+)/((?:c1_)?\d{1,10})(?:\.webp)?', path)
            if m:
                return self._image(m.group(1), m.group(2))
            return self._static(path)
        except ApiError as ex:
            self._json({'error': str(ex)}, ex.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as ex:
            traceback.print_exc()
            try:
                self._json({'error': f'内部错误：{ex}'}, 500)
            except Exception:
                pass

    def _image(self, kind, sid):
        p = self.backend.image(kind, sid)
        if not p:
            return self._send(404, b'', 'image/webp', {'Cache-Control': 'max-age=60'})
        etag = '"' + os.path.basename(p) + '"'
        if self.headers.get('If-None-Match') == etag:
            self.send_response(304)
            self.send_header('ETag', etag)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        with open(p, 'rb') as fp:
            data = fp.read()
        ctype = 'image/png' if p.endswith('.png') else 'image/webp'      # 手机版的 Pillow 存不了 WebP，存的是 PNG
        self._send(200, data, ctype, {'Cache-Control': 'max-age=86400', 'ETag': etag})

    def _static(self, path):
        if path in ('', '/'):
            path = '/index.html'
        root = os.path.abspath(self.web_dir)
        full = os.path.abspath(os.path.join(root, path.lstrip('/').replace('/', os.sep)))
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return self._send(404, '找不到页面'.encode('utf-8'), 'text/plain; charset=utf-8')
        ext = os.path.splitext(full)[1].lower()
        ctype = STATIC_TYPES.get(ext) or mimetypes.guess_type(full)[0] or 'application/octet-stream'
        with open(full, 'rb') as fp:
            data = fp.read()
        self._send(200, data, ctype, {'Cache-Control': 'no-cache'})

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        b = self.backend
        self._touch()
        try:
            if path == '/api/bye':
                b.bye_at = time.time()
                return self._json({'ok': True})
            body = self._body()
            if path == '/api/dir':
                return self._json(b.set_game_dir(body.get('path', ''), auto_check=False))
            if path == '/api/browse':
                return self._json(b.browse())
            if path == '/api/plan':
                return self._json(b.set_plan(body.get('plan')))
            if path == '/api/fps':
                return self._json(b.set_fps(bool(body.get('on'))))
            if path == '/api/intl_key':
                return self._json(b.capture_intl_key())
            if path == '/api/launch':
                return self._json(b.launch_game())
            if path == '/api/options':
                return self._json(b.set_options(body))
            if path == '/api/bg':
                return self._json(b.set_background(body))
            if path == '/api/server':
                return self._json(b.switch_server(body.get('kind')))
            if path == '/api/profiles':
                return self._json(b.profile_action(body))
            if path == '/api/classic/import':
                return self._json(b.import_classic(body.get('path')))
            if path == '/api/classic/plan':
                return self._json(b.set_classic(body.get('pairs')))
            if path == '/api/swap_evo':
                return self._json(b.set_swap_evo(body.get('target'), bool(body.get('on'))))
            if path == '/api/classic/frames':
                return self._json(b.set_classic_frames(body.get('on')))
            if path == '/api/home_swaps':
                return self._json(b.set_home_swaps(body.get('pairs')))
            if path == '/api/sleeves':
                return self._json(b.set_sleeves(body.get('pairs')))
            if path == '/api/sleeve1/import':
                return self._json(b.import_sleeve1(body.get('path')))
            if path == '/api/card_faces':
                return self._json(b.set_card_faces(body.get('pairs')))
            if path == '/api/custom_cards':
                return self._json(b.set_custom_cards(body))
            if path == '/api/mods/import':
                return self._json(b.import_mod(body))
            if path == '/api/mods/plan':
                return self._json(b.set_mods_plan(body.get('items')))
            if path == '/api/mods/act':
                return self._json(b.mod_action(body))
            if path == '/api/card_style':
                return self._json(b.set_card_style(body.get('styles'), body.get('keepVoice'), body.get('voice'),
                                                   body.get('frame')))
            if path == '/api/names':
                return self._json(b.set_names(body.get('names')))
            if path == '/api/avatar':
                return self._json(b.set_avatar(body.get('list')))
            if path == '/api/card_art':
                return self._json(b.set_card_art(body.get('ids'), body.get('quiet')))
            if path == '/api/foil_scenes':
                return self._json(b.set_foil_scenes(body.get('scenes')))
            if path == '/api/apply':
                return self._json(b.apply(body.get('groups')))
            if path == '/api/revert':
                return self._json(b.revert(clear_plan=body.get('clearPlan', True)))
            if path == '/api/check':
                return self._json(b.check())
            if path == '/api/app_update':
                return self._json(b.check_app_update())
            if path == '/api/app_update/install':
                return self._json(b.install_update())
            if path == '/api/whats_new/ack':
                return self._json(b.ack_whats_new())
            if path == '/api/diag':
                return self._json(b.diag())
            if path == '/api/restore_meta':
                return self._json(b.restore_meta())
            if path == '/api/open':
                return self._json(b.open_path(body.get('what')))
            if path == '/api/quit':
                b.quit_event.set()
                return self._json({'ok': True})
            raise ApiError('未知接口', 404)
        except ApiError as ex:
            self._json({'error': str(ex)}, ex.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as ex:
            traceback.print_exc()
            try:
                self._json({'error': f'内部错误：{ex}'}, 500)
            except Exception:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        # 页面刷新/关闭时浏览器会直接掐断正在处理的请求（10053/10054），
        # 这是正常现象，别把 traceback 写进日志刷屏（2026-12-03 用户报每次替换都有一堆）。
        ex = sys.exc_info()[1]
        if isinstance(ex, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


# ======================================================================= window
def game_kind(path):
    """游戏目录是国服（网易 MuMu模拟器x影之诗高清版）还是国际服（Steam/Epic 的 ShadowverseWB）；认不出返回 None。"""
    import glob as _glob
    try:
        base = os.path.abspath(path)
        datas = [os.path.basename(x).lower() for x in _glob.glob(os.path.join(base, '*_Data'))]
        if base.lower().endswith('_data'):
            datas.append(os.path.basename(base).lower())
        if any(x.startswith('shadowversewb') for x in datas) or os.path.isfile(os.path.join(base, 'ShadowverseWB.exe')):
            return 'intl'
        if any('mumu' in x or '影之诗' in x for x in datas):
            return 'cn'
        per = find_persistent(path)
        if per:
            from . import intl
            return 'intl' if intl.is_encrypted(os.path.join(per, 'meta')) else 'cn'
    except Exception:
        pass
    return None


def find_browser():
    cands = []
    for env in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, 'Microsoft', 'Edge', 'Application', 'msedge.exe'))
    for env in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, 'Google', 'Chrome', 'Application', 'chrome.exe'))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def open_window(url, data_dir):
    """用 Edge/Chrome 的应用模式打开（像独立程序一样的窗口）；没有就用默认浏览器。返回进程或 None。"""
    exe = find_browser()
    if exe:
        profile = os.path.join(data_dir, 'window')
        args = [exe, f'--app={url}', f'--user-data-dir={profile}', '--no-first-run', '--no-default-browser-check',
                '--disable-features=Translate,msEdgeSidebarV2,msHubApps', '--disable-background-mode',
                '--window-size=1400,900']
        try:
            return subprocess.Popen(args, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError:
            pass
    import webbrowser
    webbrowser.open(url)
    return None


def close_window(proc):
    """关掉 open_window 开的浏览器窗口（连同它的子进程）。

    不关的话：后台退出（关程序、更新、被新实例接管）以后那个窗口还留着，
    页面只会反复显示“与工具后台的连接中断 / 已重新连接到后台”，像出了故障一样。
    """
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    try:
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        return
    except Exception:
        pass
    try:
        proc.terminate()
    except OSError:
        pass


def build_id():
    """这一份程序的打包标识：exe 的大小和修改时间（源码运行时是版本号）。同版本号重新打包也能区分。"""
    if getattr(sys, 'frozen', False):
        try:
            st = os.stat(sys.executable)
            return f'{VERSION}-{st.st_size}-{int(st.st_mtime)}'
        except OSError:
            pass
    return VERSION


def _ping_info(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/ping', timeout=1.5) as r:
            d = json.loads(r.read().decode('utf-8'))
            return d if d.get('app') == APP_ID else None
    except Exception:
        return None


def _ping(port):
    return _ping_info(port) is not None


def _replace_old_instance(port):
    """已经开着的是另一份程序（比如 exe 换成了新打包的、旧的还在后台）：没在替换的话让它退出，返回 True 由这份接手。
    旧的正在替换/还原就不打断，返回 False（照旧只开个窗口连过去）。"""
    info = _ping_info(port)
    if not info or info.get('build') == build_id():
        return False
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=3) as r:
            if json.loads(r.read().decode('utf-8')).get('task'):
                return False
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/quit', data=b'{}', method='POST',
                                     headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        return False
    for _ in range(40):                   # 等旧的让出端口
        time.sleep(0.25)
        if not _ping(port):
            return True
    return False


# ======================================================================= 自动更新后重启
def restart_args(port):
    """新版本用的命令行：沿用这次的参数，端口固定成现在这个（窗口才能直接连上新版本）。
    只用老版本也认识的参数，从任何版本更新过去都能启动。"""
    args, skip = [], False
    for a in sys.argv[1:]:
        if skip:
            skip = False
        elif a == '--port':
            skip = True
        elif not a.startswith('--port='):
            args.append(a)
    return args + (['--port', str(port)] if port else [])


LAUNCHER_SUB = os.path.join('MuMuGamePartnership', 'Shadowverse', 'launcher.exe')
LAUNCHER_VER = '1.0.5'            # authToken 里的版本号（照用户桌面「影之诗高清版（免模拟器）」快捷方式），可在配置 launcher_ver 改


def find_launcher(saved=None):
    """MuMu 合作版影之诗的启动器：配置里记的 → Program Files 各目录 → 各盘根目录 / Program Files / Games 下。"""
    cands = [saved] if saved else []
    for env in ('ProgramFiles(x86)', 'ProgramFiles', 'ProgramW6432'):
        v = os.environ.get(env)
        if v:
            cands.append(os.path.join(v, LAUNCHER_SUB))
    import string
    for letter in string.ascii_uppercase[2:]:
        root = f'{letter}:\\'
        if not os.path.exists(root):
            continue
        for sub in ('', 'Program Files (x86)', 'Program Files', 'Games'):
            cands.append(os.path.join(root, sub, LAUNCHER_SUB))
    for p in cands:
        if p and os.path.isfile(p):
            return os.path.normpath(p)
    return None


def launcher_token(t=None):
    """启动器的口令：当天日期 yyyyMMdd 的每个字符和 0x5A 异或后写成两位十六进制（大写）。"""
    day = time.strftime('%Y%m%d', time.localtime(t))
    return ''.join('%02X' % (ord(c) ^ 0x5A) for c in day)


def clean_env():
    """给新启动的 exe 用的环境变量。PyInstaller 单文件程序把解包目录等信息放在环境变量里（_PYI_*），
    运行时钩子还可能把解包目录加进 PATH 等变量；新 exe 继承了会去用本进程的解包目录（本进程退出时就删掉），
    所以凡是指向它的都去掉。"""
    mei = os.path.normcase(getattr(sys, '_MEIPASS', '') or '')
    env = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if ku.startswith('_PYI') or ku == '_MEIPASS2' or ku == 'SVWB_RESTARTED':
            continue
        if mei and mei in os.path.normcase(v):
            if ku != 'PATH':
                continue
            v = os.pathsep.join(p for p in v.split(os.pathsep) if mei not in os.path.normcase(p))
        env[k] = v
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return env


def launch_exe(exe, args, log_path=None):
    """以独立进程启动新版 exe（本进程马上要退出）。新进程的输出记在 log_path，方便排查。"""
    env = clean_env()
    env['SVWB_RESTARTED'] = '1'
    log = None
    if log_path:
        try:
            log = open(log_path, 'ab')
            log.write(f'\n===== {time.strftime("%Y-%m-%d %H:%M:%S")} 从 v{VERSION} 启动新版本：{exe} {args}\n'.encode('utf-8'))
            log.flush()
        except OSError:
            log = None
    out = log or subprocess.DEVNULL
    flags = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        for extra in (0x01000000, 0):        # CREATE_BREAKAWAY_FROM_JOB：能脱离就脱离本进程所在的作业
            try:
                return subprocess.Popen([exe] + args, env=env, cwd=os.path.dirname(exe), creationflags=flags | extra,
                                        close_fds=True, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
            except OSError:
                if not extra:
                    raise
    finally:
        if log:
            log.close()


def _alt_tmp_dir(need_gb=2.0):
    """临时目录所在盘空间不够时换一个：优先 exe 所在盘，其次剩余空间最多的本地盘。返回可写的目录或 None。"""
    import shutil
    import string
    import tempfile
    cur = os.path.splitdrive(os.path.abspath(tempfile.gettempdir()))[0].upper()
    cands = [os.path.join(app_dir(), 'svtoolbox_tmp')]
    drives = []
    for c in string.ascii_uppercase[2:]:
        root = c + ':' + os.sep
        try:
            drives.append((shutil.disk_usage(root).free, root))
        except OSError:
            pass
    cands += [os.path.join(r, 'svtoolbox_tmp') for _f, r in sorted(drives, reverse=True)]
    for d in cands:
        if os.path.splitdrive(d)[0].upper() == cur:
            continue
        free = _free_gb(os.path.splitdrive(d)[0] + os.sep)
        if free is None or free < need_gb:
            continue
        try:
            os.makedirs(d, exist_ok=True)
            if _writable(d):
                return d
        except OSError:
            pass
    return None


def relaunch_with_alt_tmp(argv=None):
    """单文件 exe 每次启动都把组件解压到临时目录（默认在 C 盘）。C 盘满了会解压不全，之后替换时一堆
    「No module named 'etcpak._etcpak_none'」/「xxhash._xxhash」（2026-12-04 两位用户的日志，85 项全部失败）。
    这里在启动最早检查：组件加载不了、或临时目录所在盘不到 1 GB，就把 TMP/TEMP 指到别的盘（exe 所在盘优先）
    重新启动自己，新进程会解压到那里。只重启一次（SVWB_ALT_TMP 标记），换不了就照常启动，由界面顶部提示。
    返回 True 表示已经启动了新进程、本进程应直接退出。"""
    if not getattr(sys, 'frozen', False) or os.name != 'nt' or os.environ.get('SVWB_ALT_TMP'):
        return False
    import tempfile
    free = _free_gb(tempfile.gettempdir())
    try:
        bad = check_components()
    except Exception as ex:
        bad = [repr(ex)]
    if not bad and (free is None or free >= 1.0):
        return False
    alt = _alt_tmp_dir()
    if not alt:
        return False
    env = clean_env()                             # 已带 PYINSTALLER_RESET_ENVIRONMENT=1：新进程重新解压
    env['TMP'] = env['TEMP'] = alt
    env['SVWB_ALT_TMP'] = alt
    try:
        subprocess.Popen([sys.executable] + list(sys.argv[1:] if argv is None else argv), env=env,
                         cwd=os.path.dirname(sys.executable), close_fds=True,
                         creationflags=0x00000008 | 0x00000200)
        return True
    except OSError:
        return False


def cleanup_old_exe():
    """删掉自动更新留下的旧版本（xxx.exe.old）和没下完的文件。旧进程可能还没完全退出，多试几次。"""
    exe = sys.executable
    folder, name = os.path.split(exe)
    for _ in range(40):
        left = 0
        try:
            names = os.listdir(folder)
        except OSError:
            return
        for n in names:
            if n.startswith(name + '.old') or n == name + '.download':
                try:
                    os.remove(os.path.join(folder, n))
                except OSError:
                    left += 1
        if not left:
            return
        time.sleep(1.5)


def selftest(args):
    """不开窗口：载入游戏、读皮肤列表、导出一张图并记录完整报错，用于排查打包/环境问题。"""
    data_dir = args.data_dir or pick_data_dir()
    os.makedirs(data_dir, exist_ok=True)
    out = os.path.join(data_dir, 'selftest.txt')
    lines = [f'{APP_NAME} v{VERSION} 自检 {time.strftime("%Y-%m-%d %H:%M:%S")}', f'frozen={getattr(sys, "frozen", False)}',
             f'python={sys.version}']
    try:
        from . import xxforge, wwvorbis, classic as _classic
        cp = Backend(data_dir)._load_cfg().get('classic_pack')
        emb_idle = bool(cp and os.path.isfile(cp) and _classic.Pack(cp).meta.get('idle'))
        lines.append(f'xxclaw={"有" if xxforge._claw_dll() else "没有"} wb_fx={"有" if _classic._wb_fx_zip() else "没有"} '
                     f'vorbis={"有" if wwvorbis.available() else "没有"} classic_bg={"有" if _classic._classic_bg_zip() else "没有"} classic_pfx={"有" if _classic._classic_pfx_zip() else "没有"} '
                     f'classic_idle={"有(内嵌)" if emb_idle else "有" if _classic._classic_idle_zip() else "没有"}')
    except Exception as ex:
        lines.append(f'xxclaw/wb_fx 检查失败：{ex!r}')
    try:
        game = args.game or Backend(data_dir)._load_cfg().get('game_dir') or (detect_game_dirs() or [''])[0]
        lines.append(f'game={game}')
        sw = SkinSwapper(game, data_dir)
        skins = sw.catalogue()
        lines.append(f'skins={len(skins)}')
        sid = next(s['id'] for s in skins if s['downloaded'])
        from PIL import features
        lines.append(f'webp={features.check("webp")}')
        from .core import IMAGE_KINDS
        rows = sw._orig_rows()
        tpl, _ = IMAGE_KINDS['thumb'][0]
        row = rows[tpl.format(id=sid)]
        import UnityPy
        env = UnityPy.load(sw._read_row_file(row))
        for obj in env.objects:
            if obj.type.name == 'Texture2D':
                tex = obj.read()
                lines.append(f'texture={tex.m_Name} {tex.m_Width}x{tex.m_Height} fmt={tex.m_TextureFormat}')
                img = tex.image
                lines.append(f'decoded={img.size} {img.mode}')
                p = os.path.join(data_dir, 'selftest.webp')
                img.save(p, 'WEBP')
                lines.append(f'saved={p}')
                break
        # Spine 骨骼解析（嘴部修正要用）
        from . import spine
        from .core import _split_textasset
        for s in skins:
            row = rows.get(f'Prefabs/LeaderSkin/class_{s["id"]}')
            if not s['downloaded'] or not row:
                continue
            env = UnityPy.load(sw._read_row_file(row))
            for obj in env.objects:
                if obj.type.name == 'TextAsset':
                    name, script, _ = _split_textasset(obj.get_raw_data())
                    if name == f'class_{s["id"]}.skel':
                        sk = spine.Skel(script)
                        lines.append(f'spine={name} {sk.version} skins={sk.skin_names()} anims={len(sk.animations)}')
            break
        # 一代主战者：语音解码（HCA，要 numpy）和骨骼转换（Spine 3.8 → 4.2）
        try:
            import numpy
            from . import classic as _classic, hca as _hca
            lines.append(f'numpy={numpy.__version__}')
            cp = Backend(data_dir)._load_cfg().get('classic_pack')
            if cp and os.path.isfile(cp):
                pk = _classic.Pack(cp)
                L = next(iter(pk.leaders.values()))
                sr, pcm = _hca.decode_acb(pk.read(next(iter(L['voices'].values()))), _hca.SHADOWVERSE_KEY)
                sk = _classic.build_skeleton(json.loads(pk.read(L['files']['skel']).decode('utf-8-sig')),
                                             (L.get('frame') or {}).get('head'), 'class', ['00_idle'])
                lines.append(f'classic={len(pk.leaders)} 个；语音 {sr}Hz {len(pcm) / sr:.1f}s；骨骼 {len(sk["bones"])} 根')
            else:
                lines.append('classic=没有导入数据包')
        except Exception as ex:
            lines.append(f'classic 失败：{ex!r}')
        # 模型自带的进化时间轴/特效并进模型主文件：导演组件要能在文件内找到时间轴
        from .core import model_bound
        from .texfit import merge_cabs
        deps = sw._deps()
        for s in skins:
            bound, mb = model_bound(rows, deps, s['id'])
            if not s['downloaded'] or not bound or not all(sw._file_ok(rows[d]) for d in bound):
                continue
            t0 = time.time()
            merged = merge_cabs(sw._read_row_file(rows[mb]), [sw._read_row_file(rows[d]) for d in sorted(bound)])
            env = UnityPy.load(merged)
            linked, preload = [], set()
            for obj in env.objects:
                if obj.type.name == 'PlayableDirector':
                    pa = obj.read_typetree()['m_PlayableAsset']
                    linked.append(pa['m_FileID'] == 0 and pa['m_PathID'] in obj.assets_file.objects)
                elif obj.type.name == 'AssetBundle':
                    preload = {p['m_PathID'] for p in obj.read_typetree()['m_PreloadTable'] if p['m_FileID'] == 0}
            unlisted = sum(1 for o in env.objects if o.type.name != 'AssetBundle' and o.path_id not in preload)
            lines.append(f'merge={mb} +{len(bound)} directors={len(linked)} linked={all(linked) and bool(linked)} '
                         f'unlisted={unlisted} {time.time() - t0:.1f}s')
            break
        # 卡面异画：改主数据后放得下，普通卡指向异画资源
        from .core import MASTER_NAME, MasterMemory, fit_size
        cards = sw.card_art_list()
        if cards:
            mrow = rows[MASTER_NAME]
            sw.card_art = [cards[0]['id']]
            mout, _, n_card = sw._rewrite_master(sw._read_orig(mrow), [])
            sw.card_art = []
            cm = {r[0]: r for r in MasterMemory(mout).table('CardMaster')}
            patch = sw._code_patch()
            sts = patch.status(sw.data_dir)
            mp = {r[0]: r[1] for r in MasterMemory(mout).table('StarterCardIdMapper')}
            lines.append(f'cardart={len(cards)} first={cards[0]["id"]} foil={cm[cards[0]["id"]][5]} '
                         f'map={mp.get(cards[0]["id"])} fits={fit_size("master", mout, mrow["l"]) is not None} '
                         f'code={[s["state"] for s in sts]} homecode={[s["home"] for s in sts]}')
        try:
            st = (fps_intl if sw.is_intl() else fps).status(game)
            copies = [c['state'] for c in st.get('copies') or []]
            lines.append(f'fps={st["state"]} ver={st["version"]} copies={copies}')
        except Exception as ex:
            lines.append(f'fps=error {ex}')
        # 视频重编码：游戏里找一个 USM，解码几帧再编码成 VP9
        from . import usm
        import av
        from av.video.frame import PictureType
        lines.append(f'av={av.__version__}')
        for n, r in sorted(rows.items()):
            if n.endswith('.usm') and '/Low/BattleDungeon/' in n:
                try:
                    ch = usm.parse(sw._read_row_file(r))
                except Exception:
                    continue
                ht = usm.UtfTable(usm._section(ch, b'@SFV', 1, b'VIDEO_HDRINFO').body)
                info = {c[0]: ht.get(c[0]) for c in ht.cols}
                cc = av.CodecContext.create('libvpx-vp9', 'w')
                cc.width, cc.height, cc.pix_fmt = info[b'width'], info[b'height'], 'yuv420p'
                from fractions import Fraction
                cc.time_base = Fraction(1, 30)
                got = 0
                for i, f in enumerate(usm._decode_frames(ch, info)):
                    if i >= 3:
                        break
                    f.pts, f.pict_type = i, PictureType.NONE
                    got += len(cc.encode(f))
                got += len(cc.encode(None))
                lines.append(f'usm={n} codec={info[b"mpeg_codec"]} {info[b"width"]}x{info[b"height"]} vp9_packets={got}')
                break
        # 多进程 BC7 编码：结果必须和单进程逐字节一致
        from . import texfit
        from UnityPy.export.Texture2DConverter import image_to_texture2d
        from PIL import Image
        probe = Image.frombytes('RGBA', (2048, 2048), bytes((i * 37) & 0xFF for i in range(2048 * 2048 * 4)))
        t0 = time.time()
        par = texfit.encode_image(probe, 25)
        t1 = time.time()
        single, _ = image_to_texture2d(probe, 25)
        texfit.shutdown_pool()
        lines.append(f'bc7_parallel={"identical" if par == single else "MISMATCH"} {t1 - t0:.1f}s')
        lines.append('OK')
    except Exception:
        lines.append(traceback.format_exc())
    with open(out, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(lines) + '\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument('--game', help='影之诗安装目录')
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--web-dir')
    ap.add_argument('--data-dir')
    ap.add_argument('--demo', action='store_true')
    ap.add_argument('--no-browser', action='store_true')
    ap.add_argument('--selftest', action='store_true', help='自检：读取皮肤并导出图片，结果写入 data/selftest.txt')
    args, _unknown = ap.parse_known_args(argv)     # 不认识的参数忽略（自动更新时新旧版本互相启动）
    if args.selftest:
        return selftest(args)
    if relaunch_with_alt_tmp(argv):
        return                                    # 已换到空间够的盘重新启动
    restarted = os.environ.pop('SVWB_RESTARTED', '') == '1'      # 自动更新后由旧版本启动
    os.environ.pop('PYINSTALLER_RESET_ENVIRONMENT', None)
    if getattr(sys, 'frozen', False):
        threading.Thread(target=cleanup_old_exe, daemon=True).start()

    data_dir = args.data_dir or pick_data_dir()
    os.makedirs(data_dir, exist_ok=True)
    web_dir = args.web_dir or os.path.join(resource_dir(), 'web')
    if sys.stdout is None or sys.stderr is None:
        # 无控制台的 exe：把输出写进日志文件，方便排查
        try:
            fp = open(os.path.join(data_dir, 'app.log'), 'a', encoding='utf-8', buffering=1)
            fp.write(f'\n===== {time.strftime("%Y-%m-%d %H:%M:%S")} 启动 =====\n')
            sys.stdout = sys.stdout or fp
            sys.stderr = sys.stderr or fp
        except OSError:
            pass

    port = args.port or PREFERRED_PORT
    # 后台自动化（--no-browser，脚本/自检用）不许抢正在用的窗口实例：端口被占就另开一个端口，
    # 否则每跑一次脚本都会把用户开着的工具箱后台踢掉（窗口里就会不停弹“连接中断 / 已重新连接”）。
    if (not args.port and not args.no_browser and _ping(port)
            and not _replace_old_instance(port)):
        # 已经开着一个（同一份程序，或旧的正在替换中）：直接再打开一个窗口
        open_window(f'http://127.0.0.1:{port}/', data_dir)
        return
    httpd = None
    for attempt in range(20 if restarted else 1):        # 刚更新完：旧版本可能还没让出端口，等一会儿
        try:
            httpd = Server(('127.0.0.1', port), Handler)
            break
        except OSError:
            if restarted and attempt < 19:
                time.sleep(0.5)
            elif args.port and not restarted:
                raise
    if httpd is None:
        httpd = Server(('127.0.0.1', 0), Handler)
    port = httpd.server_address[1]
    backend = Backend(data_dir, demo=args.demo)
    backend.httpd, backend.port = httpd, port
    Handler.backend = backend
    Handler.web_dir = web_dir
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{port}/'
    backend.log(f'{APP_NAME} v{VERSION} 已启动' + ('（演示模式：不会写入游戏文件）' if args.demo else ''), 'info')
    if os.environ.get('SVWB_ALT_TMP'):
        backend.log(f'C 盘空间不够或组件没解压完整，这次把临时文件放到了 {os.environ["SVWB_ALT_TMP"]}（自动选的空间够的盘）', 'warn')

    # 载入游戏目录：命令行 > 上次使用 > 自动检测
    try:
        if args.game:
            backend.set_game_dir(args.game, auto_check=True)
        elif backend.cfg.get('game_dir') and find_persistent(backend.cfg['game_dir']):
            backend.set_game_dir(backend.cfg['game_dir'], auto_check=True)
        else:
            dirs = detect_game_dirs()
            if len(dirs) == 1:
                backend.log('自动检测到游戏目录：' + dirs[0], 'ok')
                backend.set_game_dir(dirs[0], auto_check=True, quiet=True)
            elif dirs:
                backend.log('检测到多个影之诗目录，请在界面里选择要用的那个', 'warn')
            else:
                backend.log('请先选择影之诗的安装目录', 'warn')
    except Exception as ex:
        backend.game_error = str(ex)
        backend.log(str(ex), 'error')

    if args.no_browser:
        print(url, flush=True)
        backend.quit_event.wait()
    else:
        proc, t0 = None, time.time()
        if restarted:
            # 自动更新后：原来的窗口还开着的话会自己连上来并刷新，不用再开一个
            while time.time() - t0 < 8 and backend.last_seen <= t0 and not backend.quit_event.is_set():
                time.sleep(0.25)
        if not (restarted and backend.last_seen > t0):
            proc = open_window(url, data_dir)
            backend.win_proc = proc
        started = time.time()
        while not backend.quit_event.wait(1.0):
            idle = time.time() - backend.last_seen
            if time.time() - started < 20:
                continue                      # 给窗口启动/握手留时间
            if backend.task:
                continue                      # 正在替换时不退出
            # 窗口是不是还开着，以页面心跳为准，不看那个浏览器进程：
            # Edge/Chrome 用 --app 打开时会把手上的活交给已经存在的浏览器进程，
            # 我们 spawn 的进程马上退出，proc.poll() 却会在窗口好好开着时报“已退出”。
            # 旧逻辑据此 10 秒没心跳就自杀，用户最小化/切走一会儿后台就没了
            # （2026-12-03 01:33 用户：替换完窗口还在，但工具提示连不上后台）。
            bye_idle = 15
            live_idle = 600        # 页面被 Edge 压到后台时轮询会被降频，阈值放宽到 10 分钟
            if backend.bye_at and idle > bye_idle:
                backend.log(f'后台退出：页面已关闭（{idle:.0f}s 没有心跳）', 'info')
                break
            if idle > live_idle:
                backend.log(f'后台退出：{idle:.0f}s 没有心跳'
                            + ('（默认浏览器模式）' if proc is None else ''), 'info')
                break
    backend.quit_event.set()
    # 退出前把自己开的窗口关掉，别让窗口留下来一直弹“连接中断”
    close_window(getattr(backend, 'win_proc', None))
    httpd.shutdown()


if __name__ == '__main__':
    main()
