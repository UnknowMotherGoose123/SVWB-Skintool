"""影之诗 Worlds Beyond 主战者皮肤替换 —— 核心逻辑。

思路：游戏的资源索引是 Persistent/meta（SQLite），按资源名找到 dat/ 下的缓存文件。
把「来源皮肤 B」的每个资源改写成「目标皮肤 A」的名字（包内容器路径、Wwise 银行/事件 ID、
口型数据名、CAB 名等），然后**原地**写进 A 自己的缓存文件（大小保持完全一致），meta 一字不改。
被改的原文件先备份，还原时原样拷回。字幕在 Master/mastermemory.bytes 中同理处理。
"""
import base64
import functools
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import threading
import time
import warnings

warnings.filterwarnings('ignore')

import UnityPy  # noqa: E402

import math  # noqa: E402

from .crypto import xor_file, checksum  # noqa: E402
from .texfit import repaint_bundle, repaint_bundle_image, shrink_bundle, merge_cabs, has_textures, can_resize, has_bg_texture, shutdown_pool  # noqa: E402
from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: E402
import threading  # noqa: E402
from .texfit import estimate_lzma_size  # noqa: E402
from .master import MasterMemory  # noqa: E402
from . import wwise  # noqa: E402
from . import spine  # noqa: E402
from . import usm  # noqa: E402
from . import hotfix  # noqa: E402
from . import hotfix_intl  # noqa: E402  国际服没有 Hotfix 程序集，异画补丁要打在 GameAssembly.dll 的原生代码上
from . import gamefs  # noqa: E402   游戏目录的读写都经过它（手机版换成走 Shizuku 的实现）
from . import intl  # noqa: E402     国际服：meta 是加密的，先解出一份普通 SQLite 副本再读
from . import classic  # noqa: E402  初代（怀旧服）主战者移植
from . import sleeve1  # noqa: E402  一代卡背
from . import xxforge  # noqa: E402  语音包要让整个文件的 xxHash64 和资源索引里记的一样，游戏才会用
from . import darkframe  # noqa: E402  暗金卡框：把默认卡框资源换成暗金框的
from . import thirdmod  # noqa: E402   第三方主战者 Mod 自动扫描与读取

UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"

MASTER_NAME = 'Master/mastermemory.bytes'

# 皮肤相关资源（名字里必须同时带有皮肤 ID）
ASSET_PATTERNS = [re.compile(p) for p in (
    r'^Prefabs/LeaderSkin/',
    r'^Battle/Textures/LeaderSkin',
    r'^Battle/Effect/Prefab/(cmn_high_evo|cmn_high_evo_wipe|skn_class)_\d+(_|$)',
    r'^Battle/Timeline/(Evolve_\d+$|Excite_\d+$|skin_class_\d+_)',
    r'^Battle/BattleDungeon/',
    r'^Card/Header/log_leader_\d+$',
    r'^UI/(ClassChar|Deck|LeaderSkinThumbnail|LeaderSkinFrame|BattleLeaderSkinBG|LeaderSkinHologram|'
    r'Shop/ShopLeaderSkinThumbnail|ArtCollection/Textures/LeaderConfront|BattleDungeon|BattlePass)/',
    r'^movie/[^/]+/BattleDungeon/BossSkinMovie_\d+\.usm$',
    r'^Sv2Warchess/(SkillIcon/HeroSkill_|UI/HeroEmblem/)',
    r'^Prefabs/UI/HomeIllustration/hi_\d+$',
    r'^UI/Home/utx_pict_Illustration_\d+$',
    r'^UI/ArtCollection/Textures/BG/bg_artcollection_home_illustration_\d+$',
    r'^sound/(?:Windows|Android)/d/[^/]+/(dx_btl|dx_fesbattle_button|dx_fesbattle_npc|dx_home)_\d+\.pck$',
    r'^sound/(?:Windows|Android)/f/(fx_evo|fx_mt_cl|bg_oneshot_home|bg_oneshot_home02|bg_loop_home)_\d+\.pck$',
)]
ASSET_ANY = re.compile('|'.join(p.pattern for p in ASSET_PATTERNS))
TOKEN_NUM_RE = re.compile(r'(?<!\d)(\d{3,10})(?!\d)')
LABEL_NUM_RE = re.compile(r'\d{3,10}')

# 字幕/名字等文本标签
LABEL_PATTERN = r'^(ET_[A-Za-z0-9]+_|ET_[A-Za-z0-9]+_[A-Za-z0-9]+_|LSPT_[NCI]|HomeIllustMessageText_dx_home_|HomeIllustrationName_){id}(_ENG|_\d+)?$'


CLASS_NAMES = {0: '中立', 1: '精灵', 2: '皇家护卫', 3: '巫师', 4: '龙族', 5: '梦魇', 6: '主教', 7: '超越者', 99: '特殊'}

# 资源分类（预览和界面展示用），按顺序匹配
HOME_ASSET = re.compile(r'^(Prefabs/UI/HomeIllustration/|UI/Home/utx_pict_Illustration_|'
                        r'UI/ArtCollection/Textures/BG/bg_artcollection_home_illustration_|sound/(?:Windows|Android)/d/[^/]+/dx_home_|'
                        r'sound/(?:Windows|Android)/f/(bg_oneshot_home|bg_oneshot_home02|bg_loop_home)_)')
HOME_LABEL = ('HomeIllustMessageText_', 'HomeIllustrationName_')   # 主页台词、主页插画名字：归「主页插画」部分
HOME_PREFAB = 'Prefabs/UI/HomeIllustration/hi_'
HOME_BANK = re.compile(r'^sound/(?:Windows|Android)/d/[^/]+/dx_home_(\d+)\.pck$')    # 主页插画语音包（游戏按插画 ID 加载）

CATEGORIES = [
    ('home', '主页插画', HOME_ASSET),                 # 放最前：主页的图/语音/音效不算进其它分类
    ('model', '主战者模型', re.compile(r'^Prefabs/LeaderSkin/class_')),
    ('vs', '对战立绘', re.compile(r'^(Prefabs/LeaderSkin/vs_|Battle/Textures/LeaderSkinVs)')),
    ('evolve', '进化演出', re.compile(r'^Battle/(Effect/Prefab|Timeline)/')),
    ('evo_point', '进化点插图', re.compile(r'^UI/LeaderSkinFrame/utx_base_btl_evo_frame_')),
    ('battle_ui', '战斗界面', re.compile(r'^(UI/LeaderSkinFrame/utx_base_btl_leader_|UI/BattleLeaderSkinBG/|Battle/Textures/LeaderSkin(Low|/Mask))')),
    ('portrait', '头像与卡组', re.compile(r'^(UI/(ClassChar|Deck|LeaderSkinThumbnail|LeaderSkinHologram|Shop|ArtCollection)/|Card/Header/)')),
    ('voice', '语音', re.compile(r'^sound/(?:Windows|Android)/d/')),
    ('sfx', '音效', re.compile(r'^sound/(?:Windows|Android)/f/')),
    ('other', '其他', re.compile(r'.')),
]

# 可以单独选择是否替换的“部分”：资源类别 + 字幕与名字（主数据）
PART_KEYS = [k for k, _, _ in CATEGORIES] + ['subtitle']


SLEEVE_PARTS = ('sleeve',)   # 卡背替换：A、B 是卡背 ID（Sleeve 表），资源是 Sleeve/Materials/sleeve_<ID>_M（整包换，见 _compute）


def norm_parts(parts):
    """None / 全选 → None（全部替换）；否则排好序的元组（只保留认识的部分）。卡背方案固定是 ('sleeve',)。"""
    if parts is None:
        return None
    if 'sleeve' in [str(x) for x in parts]:
        return SLEEVE_PARTS
    sel = {str(x) for x in parts} & set(PART_KEYS)
    return None if sel == set(PART_KEYS) else tuple(sorted(sel))


def wants(parts, key):
    return parts is None or key in parts


def swap_list(swaps):
    """[(A, B) 或 (A, B, parts)] → [(A, B, parts)]，去掉 A==B。"""
    out = []
    for s in swaps:
        a, b = str(s[0]), str(s[1])
        if a != b:
            out.append((a, b, norm_parts(s[2] if len(s) > 2 else None)))
    return out


def swap_record(a, b, parts):
    """写进配置/状态文件的形式：全部替换时仍是 [A, B]（兼容旧版）。"""
    return [a, b] if parts is None else [a, b, list(parts)]


# 界面用图片：kind -> [(资源名模板, 最大尺寸或 None)]，按顺序找第一个存在的
def norm_styles(d):
    """卡牌风格设置统一成 {int 卡 ID: int 风格 ID}，方便比较。"""
    out = {}
    for k, v in (d or {}).items():
        try:
            out[int(k)] = int(v)
        except (TypeError, ValueError):
            pass
    return out


def norm_faces(x):
    """卡面互换设置统一成 [[目标卡 ID, 来源卡 ID, 语音也换(bool), 用来源卡的动态异画(bool)], ...]
    （按目标卡排序，同一张目标卡只留第一条）。"""
    out, seen = [], set()
    for p in x or []:
        try:
            a, b = int(p[0]), int(p[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if a == b or a in seen:
            continue
        seen.add(a)
        out.append([a, b, bool(p[2]) if len(p) > 2 else True, bool(p[3]) if len(p) > 3 else False])
    return sorted(out)


FOIL_SCENE_LABELS = {'battle': '战斗中', 'deck': '查看与编辑牌组', 'collection': '收藏与卡牌详情'}


def norm_foil_scenes(x):
    """普卡显示为闪卡的生效场景列表：按固定顺序去重保留合法场景 key。"""
    s = set(x or ()) if isinstance(x, (list, tuple, set)) else set()
    return [k for k in hotfix.FOIL_SCENES if k in s]


def norm_custom_cards(d):
    """自定义卡面设置统一成 {str 卡 ID: {'cid': int, 'fit': 'cover'|'contain', 'evoSame': bool,
    'normal': {'file': str, 'sha1': str}, 'evo': {'file': str, 'sha1': str}|None}}。"""
    out = {}
    if not isinstance(d, dict):
        return out
    for k in sorted(d.keys(), key=lambda x: int(x) if str(x).isdigit() else 0):
        v = d.get(k)
        if not isinstance(v, dict):
            continue
        try:
            cid = int(v.get('cid', k))
        except (TypeError, ValueError):
            continue
        norm = v.get('normal')
        if not isinstance(norm, dict) or not norm.get('file') or not norm.get('sha1'):
            continue
        evo = v.get('evo')
        evo_clean = {'file': str(evo['file']), 'sha1': str(evo['sha1'])} if (
            isinstance(evo, dict) and evo.get('file') and evo.get('sha1')) else None
        fit = 'contain' if v.get('fit') == 'contain' else 'cover'
        out[str(cid)] = {
            'cid': cid,
            'fit': fit,
            'evoSame': bool(v.get('evoSame', True)),
            'normal': {'file': str(norm['file']), 'sha1': str(norm['sha1'])},
            'evo': evo_clean,
        }
    return out


def custom_cards_sig(d):
    """返回自定义卡面的不可变比较签名列表，忽略本地路径变化，仅比对配置与图片摘要。"""
    nc = norm_custom_cards(d)
    return [(k, v['fit'], v['evoSame'], v['normal']['sha1'], v['evo']['sha1'] if v['evo'] else '')
            for k, v in nc.items()]


IMAGE_KINDS = {
    'thumb': [('UI/LeaderSkinThumbnail/utx_base_leaderskin_thumbnail_{id}', (342, 370)),
              ('UI/ClassChar/utx_pict_leader_{id}_00', (370, 370))],
    'art': [('UI/ClassChar/utx_pict_leader_{id}_00', None),
            ('Battle/Textures/LeaderSkinVs/vs_{id}_left', None)],
    'icon': [('UI/ClassChar/utx_btn_class_leader_{id}', None),
             ('UI/ClassChar/utx_btn_leader_skin_{id}', (200, 200))],
    'medal': [('UI/ClassChar/utx_btn_leader_skin_{id}', (290, 290))],
    'vs': [('Battle/Textures/LeaderSkinVs/vs_{id}_left', None)],
    'evo': [('UI/LeaderSkinFrame/utx_base_btl_evo_frame_{id}_active', None)],
    'evosuper': [('UI/LeaderSkinFrame/utx_base_btl_evo_frame_{id}_super_active', None)],
    'deck': [('UI/Deck/utx_tex_deck_set_leader_{id}_char', None)],
    'header': [('Card/Header/log_leader_{id}', None)],
    'card': [('Card/Header/log_{id}0', None)],                 # 卡牌在卡组列表里的横条图（普通卡 ID）
    'home': [('UI/Home/utx_pict_Illustration_{id}', (480, 480))],               # 主页插画（插画 ID）
    'cardtex': [('Assets/_Wizard2Resources/Card/Textures/{id}', (300, 300))],   # 卡面贴图（卡面资源 ID）
    'sleeve': [('Sleeve/Materials/sleeve_{id}_M', (360, 360)),                  # 卡背（卡背 ID）
               ('Assets/_Wizard2Resources/Sleeve/Textures/sleeve_{id}', (360, 360))],
}


# 主数据里按皮肤 ID 记录立绘摆放参数的表：表名 -> (模式, 跟随的部分)
#   RandomMatchLeaderSkinTransform：匹配/练习/大奖赛等界面摆放的是“对战立绘”（vs_ 图），参数跟着它走
#   HomeIllustrationMaster：主界面看板（hi_ 预制体，归在“其他”）
#   mirror：来源没有专门参数时，原皮肤也去掉（用默认）；copy：只在来源有参数时照抄
TRANSFORM_TABLES = {'RandomMatchLeaderSkinTransform': ('mirror', 'vs'), 'HomeIllustrationMaster': ('copy', 'home')}

# LeaderSkinMaster[6] SkinType：1=豪华进化（带专属边框） 2=只有专属边框 其它=普通。
# 专属边框时，战斗边框/遮罩/进化点框/进化音效库都按 BaseSkinId（为 0 时用自身 ID）加载（反编译 View.dll 确认）
SPECIAL_FRAME_TYPES = (1, 2)
FRAME_TYPE_ONLY = 2
FRAME_ASSET = re.compile(r'^(UI/LeaderSkinFrame/utx_base_btl_(leader|evo_frame)_\d+(_|$)|'
                         r'Battle/Textures/LeaderSkin/Mask/utx_encampment_mask_\d+$)')
FRAME_PARTS = ('battle_ui', 'evo_point')

# 替换逻辑的版本：改法变了就加一，已替换过的方案会被提示/自动重新替换
#   2：战斗边框/立绘摆放（只比主数据）
#   3：模型自带的进化时间轴/特效改为并进模型主文件（旧版单独塞进包里，游戏找不到）
#   4：并进来的对象补进模型包的预加载表（v2.1.3 漏了，游戏里时间轴建不起来）
#   5：图片 Sprite 区域/网格跟着来源换；放不下先降分辨率（旧版降颜色精度，卡面出色块）
#   6：卡牌风格和卡面异画同时选时，风格的改动被异画那步覆盖（v2.2.0 的 bug，只比主数据）
#   7：主页插画原本没有语音时借用来源插画的语音包（主数据加映射行，只比主数据）
#   8：卡面异画不再改 FoilType（改了会合成不了没有的卡），改用代码补丁判断高级异画
#   9：暗金卡框不再给纹章/激奏等关联卡补「默认暗金框」（它们不管从哪来都变成暗金框，只比主数据）
#  12：默认主战者（1001～1007）换皮时按来源的关联卡/回归插画 ID 自动替换主页插画，修复同 ID 冲突报错
#  13：支持自定义卡面贴图包替换（Assets/_Wizard2Resources/Card/Textures、MaterialsLow、Header）
APPLY_LOGIC = 13
MERGE_LOGIC = 4
IMAGE_LOGIC = 5

# 初代回归主战者（1101～1115）在 HomeIllustrationMaster 里的插画 ID（亚里莎..伊昂对应 2001..2008）
CLASSIC_RETURN_HOME = {
    '1101': '2001', '1102': '2002', '1103': '2003', '1104': '2004',
    '1105': '2005', '1115': '2006', '1106': '2007', '1107': '2008',
}


def is_special(row):
    return bool(row) and len(row) > 9 and row[6] in SPECIAL_FRAME_TYPES


def frame_target(ra, rb, parts):
    """原皮肤 ra 按来源 rb 显示时，主数据里 (SkinType, BaseSkinId) 应该是什么；不需要管返回 None。
    - 选了进化演出：照搬来源的类型，并指向来源（豪华进化会连带专属边框）
    - 只选了战斗界面/进化点插图：原皮肤自己没有专属边框而来源有 → 改成“只有专属边框”并指向来源，
      这样边框、遮罩、进化点框都直接用来源的原生资源，进化演出保持原样
      （原皮肤本来就有专属边框时，直接把它自己的边框图片换掉即可，不用改主数据）"""
    if not ra or not rb or len(ra) < 10 or len(rb) < 10:
        return None
    base_b = rb[9] or rb[0]
    base = base_b if base_b != ra[0] else 0
    if wants(parts, 'evolve'):
        return rb[6], base
    if any(wants(parts, k) for k in FRAME_PARTS) and is_special(rb) and not is_special(ra):
        return FRAME_TYPE_ONLY, base
    return None


def frame_native(ra, rb, parts):
    """来源的专属边框类资源（战斗边框/遮罩/进化点框）是否会经 BaseSkinId 直接被原皮肤用上。"""
    t = frame_target(ra, rb, parts)
    return bool(t) and t[0] in SPECIAL_FRAME_TYPES and bool(t[1])

# 图片类资源（用“重绘”写进原皮肤自己的纹理）
IMAGE_PREFIXES = ('UI/', 'Card/', 'Battle/Textures/', 'Battle/BattleDungeon/', 'Sv2Warchess/')

# 对战时按 BaseSkinId 加载的进化特效：改了主数据的 BaseSkinId 后，游戏直接用来源皮肤自己的这些资源
BASE_ID_ASSET = re.compile(r'^(Battle/Effect/Prefab/cmn_high_evo_\d+_\d+|sound/(?:Windows|Android)/f/fx_evo_\d+\.pck)$')


def model_bound(rows, deps, b):
    """来源模型引用的皮肤资源（进化时间轴 Evolve_B、时间轴里生成的特效 skn_class_B_* 等）。
    游戏不按名字加载它们，而是模型里的导演组件直接引用，所以它们算模型的一部分：
    跟着“主战者模型”一起换，并进模型的主文件（原皮肤多半没有位置放，有也常常放不下）。
    返回 (资源名集合, 来源模型名)。"""
    mb = f'Prefabs/LeaderSkin/class_{b}'
    return {d for d in deps.get(mb, ()) if d in rows and d != mb and is_skin_asset(d, b)}, mb


SHARED_MAX = 12 * 1024 * 1024       # 并进来的共享依赖包总大小上限（再大原文件也放不下）


def shared_deps(rows, deps, nb, na, b):
    """来源包 nb 依赖、但目标 na 的依赖清单里没有的共享包（不是皮肤自己的资源，也不是公共的 shader 包）。
    游戏加载资源时按 meta 的依赖表（r）先加载依赖包，用的是目标资源名，所以这些包不会被加载。"""
    if not nb.startswith(('Prefabs/', 'Sleeve/')):
        return []
    have = deps.get(na, set())
    out = sorted(d for d in deps.get(nb, ()) if d in rows and d not in have and d != 'shader'
                 and not is_skin_asset(d, b))
    total = sum(rows[d]['l'] for d in out)
    return out if out and total <= SHARED_MAX else []


def short(name):
    """资源名的最后两段，日志里用（避免同名资源混淆）。"""
    return '/'.join(str(name).split('/')[-2:])


def categorize(name):
    for key, _, pat in CATEGORIES:
        if pat.search(name):
            return key
    return 'other'


@functools.lru_cache(maxsize=2048)
def tok(sid):
    return re.compile(r'(?<!\d)' + re.escape(str(sid)) + r'(?!\d)')


def rep(s, b, a):
    return tok(b).sub(str(a), s)


def is_skin_asset(name, sid):
    return bool(tok(sid).search(name)) and bool(ASSET_ANY.search(name))


# ======================================================================= game paths
def find_persistent(game_dir):
    """接受游戏根目录 / *_Data 目录 / Persistent 目录，返回 Persistent 路径。"""
    game_dir = os.path.abspath(game_dir)
    cands = [game_dir, os.path.join(game_dir, 'Persistent')]
    cands += glob.glob(os.path.join(game_dir, '*_Data', 'Persistent'))
    for c in cands:
        if gamefs.FS.isfile(os.path.join(c, 'meta')) and gamefs.FS.isdir(os.path.join(c, 'dat')):
            return c
    return None


def game_running():
    """返回正在运行的游戏进程名，没有则 None。"""
    try:
        import subprocess
        import sys
        own = os.path.basename(sys.executable).lower()
        out = subprocess.run(['tasklist', '/fo', 'csv', '/nh'], capture_output=True, text=True,
                             encoding='mbcs', errors='ignore', timeout=10,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        skip = ('unitycrashhandler', 'unicrashreporter', 'crashhunter', 'crashpad', 'werfault')
        for line in out.splitlines():
            parts = [x.strip('"') for x in line.split('","')]
            name = parts[0] if parts else ''
            low = name.lower()
            if low == own or '换皮' in name or '工具' in name or 'skinswap' in low or 'toolbox' in low:
                continue          # 本工具自己（Shadowverse-Toolbox / 旧名“影之诗WB换皮工具”）、独立的“影之诗WB帧率工具”
            if low.startswith(skip):
                continue          # Unity 崩溃报告/错误上报进程，游戏退出后可能还挂一会儿
            if '影之诗' in name or 'shadowverse' in low:
                return name
    except Exception:
        pass
    return None


def detect_game_dirs():
    """在各个盘的前两层目录里找影之诗（含 *_Data/Persistent/meta 的目录）。"""
    import string
    found = []
    keys = ('shadowverse', '影之诗', 'svwb')
    for letter in string.ascii_uppercase[2:]:
        root = f'{letter}:\\'
        if not os.path.isdir(root):
            continue
        try:
            level1 = [os.path.join(root, d) for d in os.listdir(root)]
        except OSError:
            continue
        cands = []
        for d in level1:
            low = os.path.basename(d).lower()
            if any(k in low for k in keys):
                cands.append(d)
            elif os.path.isdir(d) and low in ('games', 'game', 'program files', 'program files (x86)', 'netease', 'mumu', '游戏'):
                try:
                    cands += [os.path.join(d, x) for x in os.listdir(d) if any(k in x.lower() for k in keys)]
                except OSError:
                    pass
        for c in cands:
            if os.path.isdir(c) and find_persistent(c):
                found.append(os.path.normpath(c))
    # 国际服：Epic 的已装游戏清单里记着安装位置（默认在 C:\Program Files\Epic Games 下，上面的扫描找不到）；Steam 库同理
    for p in _launcher_game_dirs():
        if p not in found and find_persistent(p):
            found.append(p)
    return found


def _launcher_game_dirs():
    """Epic / Steam 启动器登记的影之诗安装目录（国际服）。读不到就返回空列表。"""
    out = []
    try:
        import json
        mani = os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'), 'Epic', 'EpicGamesLauncher', 'Data', 'Manifests')
        if os.path.isdir(mani):
            for f in os.listdir(mani):
                if not f.endswith('.item'):
                    continue
                try:
                    with open(os.path.join(mani, f), encoding='utf-8') as fp:
                        j = json.load(fp)
                except Exception:
                    continue
                name = f"{j.get('DisplayName', '')} {j.get('AppName', '')} {j.get('InstallLocation', '')}".lower()
                if 'shadowverse' in name and j.get('InstallLocation'):
                    out.append(os.path.normpath(j['InstallLocation']))
    except Exception:
        pass
    import string
    for letter in string.ascii_uppercase[2:]:
        for sub in (r'Program Files (x86)\Steam', 'SteamLibrary', 'Steam'):
            common = os.path.join(f'{letter}:\\', sub, 'steamapps', 'common')
            try:
                for x in os.listdir(common):
                    if 'shadowverse' in x.lower():
                        out.append(os.path.normpath(os.path.join(common, x)))
            except OSError:
                continue
    return out


# ======================================================================= helpers
def new_hash(content: bytes, salt: str) -> str:
    d = hashlib.sha1(salt.encode() + content).digest()
    return base64.b32encode(d).decode()[:26]


def _rename_raw_name(raw: bytes, new_name: str) -> bytes:
    """Object whose first field is m_Name (string, 4-aligned)."""
    n = struct.unpack_from('<i', raw, 0)[0]
    end = 4 + n
    end += (-end) % 4
    nb = new_name.encode('utf-8')
    head = struct.pack('<i', len(nb)) + nb
    head += b'\x00' * ((-len(head)) % 4)
    return head + raw[end:]


def _split_textasset(raw: bytes):
    """TextAsset 原始数据 → (名字, 内容, 内容之后的剩余字节)。"""
    n = struct.unpack_from('<i', raw, 0)[0]
    p = 4 + n
    p += (-p) % 4
    m = struct.unpack_from('<i', raw, p)[0]
    script = raw[p + 4:p + 4 + m]
    q = p + 4 + m
    q += (-q) % 4
    return raw[4:4 + n].decode('utf-8', 'ignore'), script, raw[q:]


def _join_textasset(name: str, script: bytes, rest: bytes) -> bytes:
    nb = name.encode('utf-8')
    out = struct.pack('<i', len(nb)) + nb
    out += b'\x00' * ((-len(out)) % 4)
    out += struct.pack('<i', len(script)) + script
    out += b'\x00' * ((-len(out)) % 4)
    return out + rest


def rename_spine_strings(skel: bytes, b, a) -> bytes:
    """Spine 二进制骨骼里按皮肤 ID 命名的口型动画（dx_btl_{id}_xx_x_jpn 等）改成目标 ID。
    Spine 字符串是“长度+1（变长整数）+ UTF-8”，改名会改变长度，所以按长度前缀精确改写。"""
    t = tok(b)
    printable = re.compile(rb'[\x21-\x7e]+')
    out = bytearray()
    i = 0
    while True:
        p = skel.find(b'dx_', i)
        if p < 0:
            break
        done = False
        # 字符串可能带前缀（如 “1_JP/dx_btl_1242_01_1_jpn”），向前找长度字节
        for k in range(1, 48):
            q = p - k
            if q < i:
                break
            L = skel[q] - 1
            end = q + 1 + L
            if L <= 0 or L >= 127 or end <= p + 3 or end > len(skel):
                continue
            s = skel[q + 1:end]
            if not printable.fullmatch(s):
                continue
            text = s.decode('ascii')
            if not t.search(text):
                break
            new = rep(text, b, a).encode('ascii')
            if len(new) >= 127:
                break
            out += skel[i:q] + bytes([len(new) + 1]) + new
            i = end
            done = True
            break
        if not done:
            out += skel[i:p + 3]
            i = p + 3
    out += skel[i:]
    return bytes(out)


def bundle_cabs(data: bytes):
    env = UnityPy.load(data)
    return [k for k in env.file.files.keys() if k.upper().startswith('CAB-') and '.' not in k]


def rewrite_bundle(data: bytes, b, a, cab_map, keep_voice=False) -> bytes:
    """keep_voice：台词/口型名保持来源的（主页插画借用来源插画的语音包时，事件名要和来源的语音包对得上）。"""
    env = UnityPy.load(data)
    f = env.file
    flags = (int(f.dataflags), int(getattr(f, '_block_info_flags', 3)))
    t = tok(b)
    for obj in env.objects:
        tn = obj.type.name
        if tn == 'AssetBundle':
            tt = obj.read_typetree()
            tt['m_Name'] = rep(tt['m_Name'], b, a)
            if 'm_AssetBundleName' in tt:
                tt['m_AssetBundleName'] = rep(tt['m_AssetBundleName'], b, a)
            tt['m_Container'] = [(rep(k, b, a), v) for k, v in tt['m_Container']]
            obj.save_typetree(tt)
        elif tn == 'TextAsset':
            raw = obj.get_raw_data()
            name, script, rest = _split_textasset(raw)
            if name.startswith('dx_') and t.search(name):   # 口型/台词数据，代码按台词名查找
                if not keep_voice:
                    obj.set_raw_data(_join_textasset(rep(name, b, a), script, rest))
            elif name.endswith('.skel'):
                new_script = script
                if b'dx_' in new_script and not keep_voice:
                    # Spine 骨骼里的口型事件名（游戏按“当前皮肤 ID”拼台词名）
                    new_script = rename_spine_strings(new_script, b, a)
                if name == f'class_{b}.skel':
                    # 对战/进化里游戏按 A 的 ID 写死 Spine 皮肤名（default 或 JP），
                    # B 的嘴只在 JP/US 皮肤里时会整张嘴消失，这里把皮肤结构调成 A 的规则能用的样子
                    try:
                        fitted, _note = spine.fit_language_skins(new_script, a)
                        if fitted is not None:
                            new_script = fitted
                    except Exception:
                        pass
                    # 来源是只在剧情/地城出现的主战者时，骨骼里缺玩家进化、表情、结算用的动作，
                    # 游戏找不到动作时模型直接消失 → 用最接近的已有动作补上同名动作
                    try:
                        filled, _added = spine.add_missing_animations(new_script)
                        if filled is not None:
                            new_script = filled
                    except Exception:
                        pass
                if new_script != script:
                    obj.set_raw_data(_join_textasset(name, new_script, rest))
    raw = f.save(packer='none')
    for old, new in cab_map.items():
        raw = raw.replace(old.encode(), new.encode())
        raw = raw.replace(old.lower().encode(), new.lower().encode())
    env2 = UnityPy.load(raw)
    try:
        return env2.file.save(packer=flags)
    except Exception:
        return env2.file.save(packer='lz4')


def _bank_name(asset_name):
    return os.path.basename(asset_name)[:-4]  # strip .pck


def rewrite_pck(data_b: bytes, name_b, name_a, b, a, data_a=None):
    """把 B 的 Wwise 包改写成 A 的银行 ID，并为 A 的事件名添加别名。返回 (bytes, 统计)。"""
    pk = wwise.Pck(data_b)
    bank_b, bank_a = _bank_name(name_b), _bank_name(name_a)
    new_bank_id = wwise.fnv1(bank_a)
    old_bank_id = wwise.fnv1(bank_b)
    a_events = []
    if data_a:
        try:
            pa = wwise.Pck(data_a)
            for bk in pa.banks:
                a_events += wwise.bank_event_ids(bk['payload'])
        except Exception:
            a_events = []
    stats = {'events': 0, 'mapped': 0, 'fallback': 0}
    for bk in pk.banks:
        ev_b = wwise.bank_event_ids(bk['payload'])
        res_b = wwise.resolve_events(bank_b, str(b), ev_b)          # id -> template
        res_a = wwise.resolve_events(bank_a, str(a), a_events)      # id -> template
        tpl_to_b = {tpl: i for i, tpl in res_b.items()}
        aliases = {}
        for i, tpl in res_b.items():
            aliases[wwise.fnv1(tpl.replace('{id}', str(a)))] = i
        # A 有而 B 没有的台词：用 B 同一句的第 1 个变体顶上
        for i, tpl in res_a.items():
            nid = i
            if nid in aliases:
                continue
            m = re.match(r'(.*_\d+)_\d+$', tpl)
            src = None
            if m:
                for k in range(1, 10):
                    src = tpl_to_b.get(f'{m.group(1)}_{k}')
                    if src:
                        break
            if src:
                aliases[nid] = src
                stats['fallback'] += 1
        # 无法解析名字的事件：数量一致时按顺序一一对应
        un_b = sorted(set(ev_b) - set(res_b))
        un_a = sorted(set(a_events) - set(res_a))
        if un_b and len(un_a) == len(un_b):
            for x, y in zip(un_a, un_b):
                aliases.setdefault(x, y)
        stats['events'] += len(ev_b)
        stats['mapped'] += len(res_b)
        if bk['id'] == old_bank_id or len(pk.banks) == 1:
            bk['id'] = new_bank_id
        bk['payload'] = wwise.rewrite_bank(bk['payload'], bk['id'], aliases)
    # 按用户要求：语音一句都不删。放不下时由调用方完整写入（允许比原文件大）。
    return pk.build(), stats


# ======================================================================= 原地替换（不改 meta）
# 教训：直接改 meta（资源索引）会被游戏发现——游戏拿 meta 条目和服务器清单的数据哈希比对，
# 对不上就整库重建并要求重新下载全部资源。所以这里绝不写 meta：
#   * 只改「目标皮肤 A」已经存在的缓存文件的内容；
#   * 新内容必须和原文件一样大（短了补零，长了改用 LZMA 重压，仍放不下就跳过）；
#   * 每个被改的原文件先完整备份，还原时原样拷回。
BACKUP_DIRNAME = 'backup'


from .usm import Cancelled, _check  # noqa: E402,F401  后台预计算的取消信号


FIT_CACHE_VER = 'fit-2026.12.04-1'      # 处理算法有变化时改这里，让旧缓存失效（12-04：战斗模型补齐缺少的动作）
FIT_CACHE_LIMIT = 3 * 1024 ** 3          # 结果缓存最多占 3GB，超出删最久没用的


def fit_size(kind, plain: bytes, size: int):
    """把内容调整到正好 size 字节；放不下返回 None。"""
    if len(plain) > size and kind == 'bundle':
        try:
            env = UnityPy.load(plain)
            plain = env.file.save(packer='lzma')
        except Exception:
            return None
    if len(plain) > size and kind == 'master':
        # 主数据放不下时，把最大的几张表重新用高强度 LZ4 压一遍（内容不变，只是压缩率更高），
        # 通常能腾出几百 KB。典型场景：暗金卡框要往 CardStyleResource 里补几百行。
        try:
            mm = MasterMemory(plain)
            for name in sorted(mm.header, key=lambda n: -mm.header[n][1])[:8]:
                mm.set_table(name, mm.table(name), high=True)
                plain = mm.build()
                if len(plain) <= size:
                    break
        except Exception:
            return None
    if len(plain) > size:
        return None
    if kind == 'raw' and len(plain) != size:
        return None                        # 不认识格式的文件（如 CRI 视频）只在大小完全一致时替换
    return plain + b'\x00' * (size - len(plain))


def pck_room(size):
    """大小为 size 的语音包里，内容最多能有多长（后面要留出伪造校验值的 8 字节段）；做不到返回 None。"""
    # 尾部有完整 8 字节段时直接解；没有（长度除以 32 余数不到 8，180 个对战语音包里 40 个）时改最后一个整块、
    # 用 xxclaw.dll 搜索（几秒到几十秒），内容要在那一块之前结束
    return xxforge.room(size)


def forge_pck(plain: bytes, content_len: int, row):
    """语音/音效包（Wwise .pck）写进游戏前：让加密后整个文件的 xxHash64 等于资源索引（meta 的 c 列）里记的值。
    2026-11-30 实测：游戏读 .pck 时会核对这个哈希，对不上整个包都不用（换皮后整包无声，连没改的原版台词也没声音）；
    图片、模型不核对。做法：内容后面是补零区，改补零区里最后一个 8 字节段（xxforge）。
    返回 (伪造后的明文, None) 或 (None, 原因)。文件长度除以 32 余数不到 8、或补零区不够时做不到。"""
    l = row['l']
    if len(plain) != l:
        return None, '大小和原文件不一样'
    enc = xor_file(plain, row['e'])
    try:
        forged = xxforge.forge(enc, row['c'] & ((1 << 64) - 1), max(content_len, 257))
    except xxforge.ForgeError:
        return None, '这个语音包的长度没法让游戏的校验通过'
    if checksum(forged) != row['c']:
        return None, '校验值没对上'
    return xor_file(forged, row['e']), None


def sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def content_name(b: bytes) -> str:
    """游戏缓存文件按内容命名：索引里的名字 h = 文件（加密后）MD5 的 base32 前 26 位。和 h 对不上就是被改过。"""
    import base64
    return base64.b32encode(hashlib.md5(b).digest()).decode()[:26]


# 手机版：卸载工具也不丢的备份放在哪（persist 目录, 存档键）→ 目录；电脑版为 None（备份就在工具数据目录里）
MIRROR = None
MIRROR_STATE = 'state.json'


def _level_log(log):
    """核心模块里有的日志带级别（log(文字, 'warn')），调用方传进来的回调有的只收一个参数
    （2026-12-04：乐园小人的配色提醒带了 'warn'，界面那边的回调只收文字，整个一键替换报 TypeError 中断）。
    包一层：回调收得下级别就传，收不下就只传文字。"""
    import inspect
    try:
        sig = inspect.signature(log)
        two = any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values()) or len(
            [p for p in sig.parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]) >= 2
    except (TypeError, ValueError):
        two = True

    def out(text, level=None):
        if level is not None and two and log is not print:
            return log(text, level)
        return log(text)
    return out


class SkinSwapper:
    def __init__(self, game_dir, state_dir, log=print):
        self.persist = find_persistent(game_dir)
        if not self.persist:
            raise FileNotFoundError('在该目录下没有找到 Persistent/meta，请选择影之诗的安装目录')
        self.data_dir = os.path.dirname(self.persist)     # …_Data（热更新代码在它下面的 StreamingAssets）
        self.meta = os.path.join(self.persist, 'meta')
        self.dat = os.path.join(self.persist, 'dat')
        self.log = _level_log(log)
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        key = hashlib.md5(self.persist.lower().encode()).hexdigest()[:12]
        self.state_path = os.path.join(state_dir, f'state_{key}.json')
        self.backup_dir = os.path.join(state_dir, BACKUP_DIRNAME, key)
        self.cache_dir = os.path.join(state_dir, 'fitcache')
        self._io_lock = threading.RLock()      # 读写游戏文件互斥：替换/还原 与 后台预计算 不能同时进行
        self._meta_cache_lock = threading.Lock()
        self._pre_lock = threading.Lock()
        self._pre = None
        self.card_art = []                      # 卡面换成动态异画的卡（普通卡 ID），见 _rewrite_cards
        self.card_style = {}                    # 卡牌风格：{普通卡 ID: 风格 ID}，见 _rewrite_card_styles
        self.card_quiet = []                    # 卡面异画里关掉入场立绘演出的卡（普通卡 ID），见 _quiet_summons
        self.card_style_keepvoice = []          # 卡牌风格里保留原版语音的卡（普通卡 ID），见 _rewrite_card_styles
        self.card_style_voice = True            # 总开关：风格的语音也一起换；关掉 = 所有风格都保留原版语音
        self.frame_gold = False                 # 暗金卡框：让有暗金框版本的卡显示官方暗金框，见 darkframe
        self._gold_rows = 0
        self.foil_scenes = []                   # 普卡显示为闪卡的生效场景（'battle'|'deck'|'collection'）
        self.names = {}                         # 卡牌改名：{基础卡 ID: 新名字}，见 _rewrite_master
        # 乐园小人：[(槽位, 原来的模型名, 显示成的模型名)]，只改 master 表里对应行的模型名，
        # 让同一个装扮部件直接加载另一个已有模型；见 _rewrite_master / AVATAR_SLOTS
        self.avatar = []
        self.card_faces = []                    # 卡面互换：[[目标卡, 来源卡, 语音也换]]（普通卡 ID），见 _rewrite_card_faces
        self.custom_cards = {}                  # 自定义卡面：{卡 ID: {'cid', 'fit', 'evoSame', 'normal', 'evo'}}
        self.custom_cards_dir = os.path.join(state_dir, 'custom_cards')
        self.mods_dir = os.path.join(state_dir, 'mods')
        self.classic_pack = None                # 一代主战者数据包（classic.Pack），由界面后端设置
        self.sleeve1 = None                     # 一代卡背数据包（sleeve1.SleevePack），由界面后端设置
        self.classic = []                       # 一代主战者：[[目标皮肤 ID, 一代主战者 ID]]，见 _classic_files
        self.classic_frames = True              # 一代主战者要不要连边框一起换（2026-12-04 用户要开关）
        # 每一组单独选：这些目标皮肤上的一代主战者不要边框（2026-12-04 用户：有边框的一代主战者可以选要不要边框）
        self.classic_noframe = set()
        # 每一组单独选：这些目标皮肤上的一代主战者进化时卡牌照二代原样放中间；其余放左上角（2026-12-05 用户要开关）
        self.classic_evo1 = set()
        self.swap_evo1 = set()      # 二代换皮里打开了「一代进化动画」的目标皮肤（按我装备的那个皮肤编号）
        self.last_stats = {}
        self.mirror_dir = MIRROR(self.persist, key) if MIRROR else None
        self.state = self._load_state()
        self.adopted = 0
        if self.mirror_dir:
            try:
                self.adopted = self._adopt_mirror()
            except Exception as ex:
                self.log(f'读取保留的备份失败：{ex}')

    # ------------------------------------------------------------ 卸载重装也不丢的备份（手机版）
    # 手机版的配置、备份都在 App 自己的目录里，卸载 App 会被系统删掉：新装的 App 不知道游戏文件被改过，
    # 把改过的文件当原版读（皮肤列表出现重复的图），也没法还原。所以每份备份和状态再存一份到
    # 游戏数据目录旁边（MIRROR 给出，经游戏文件的读写通道）：卸载工具不会删它，卸载游戏时跟着删。
    # 备份文件按原文件的名字存，游戏索引里的名字就是原文件内容的 MD5（base32），所以不需要别的记录也能自证是原版。
    def _mirror_put(self, h, data):
        if self.mirror_dir:
            try:
                gamefs.FS.makedirs(self.mirror_dir)
                gamefs.FS.write_atomic(f'{self.mirror_dir}/{h}', data)
            except Exception as ex:
                self.log(f'保留备份失败（{h}）：{ex}')

    def _mirror_drop(self, h):
        if self.mirror_dir:
            try:
                gamefs.FS.remove(f'{self.mirror_dir}/{h}')
            except Exception:
                pass

    def _adopt_mirror(self):
        """启动时：本地没有记录、但保留的备份还在的改动，接回来（本地补上备份和记录）。返回接回了几个文件。"""
        names = gamefs.FS.listdir(self.mirror_dir)
        if not names:
            return 0
        if not self.state.get('files') and MIRROR_STATE in names:
            try:
                st = json.loads(gamefs.FS.read(f'{self.mirror_dir}/{MIRROR_STATE}').decode('utf-8'))
                if st.get('engine') == 'inplace':
                    self.state = st
            except Exception:
                pass
        files = self.state.setdefault('files', {})
        by_h = None
        n = 0
        os.makedirs(self.backup_dir, exist_ok=True)
        for h in names:
            if not re.fullmatch(r'[A-Z2-7]{26}', h):
                continue
            mp, p, bp = f'{self.mirror_dir}/{h}', self._path(h), self._backup_path(h)
            if h in files and os.path.exists(bp):
                continue
            try:
                cur = gamefs.FS.read(p) if gamefs.FS.getsize(p) >= 0 else None
            except OSError:
                cur = None
            if cur is None or content_name(cur) == h:
                if h not in files:
                    self._mirror_drop(h)              # 游戏文件已经是原版（游戏重新下载过）或没了：保留的备份没用了
                continue
            orig = gamefs.FS.read(mp)
            if content_name(orig) != h:
                continue                              # 备份本身不完整，不能用
            with open(bp, 'wb') as fp:
                fp.write(orig)
            if h not in files:
                if by_h is None:
                    by_h = {r['h']: name for name, r in self._rows().items()}
                files[h] = {'name': by_h.get(h, h), 'new': sha1(cur)}
            n += 1
        if n:
            self._save_state()
            self.log(f'找回了卸载前保留的 {n} 份原版备份：皮肤列表显示原版，「全部还原」也能把它们还原')
        return n

    def untracked_changes(self, rows=None):
        """被改过、但工具既没有记录也没有备份的皮肤缩略图（多半是卸载了旧版工具）。返回 [(皮肤 ID, 资源名)]。
        只查缩略图（每个皮肤一张，很快）：它们被改过，皮肤列表就会显示错的图。"""
        rows = rows or self._rows()
        tracked = set(self.state.get('files', {}))
        out = []
        for name, r in rows.items():
            m = re.fullmatch(r'UI/LeaderSkinThumbnail/utx_base_leaderskin_thumbnail_(\d+)', name)
            if not m or r['h'] in tracked or not self._file_ok(r):
                continue
            try:
                if content_name(gamefs.FS.read(self._path(r['h']))) != r['h']:
                    out.append((m.group(1), name))
            except OSError:
                pass
        return out

    # ------------------------------------------------------------ state
    def _load_state(self):
        try:
            with open(self.state_path, encoding='utf-8') as fp:
                st = json.load(fp)
        except Exception:
            st = {}
        if st.get('engine') != 'inplace':
            # 旧版（改 meta 的）记录：不再使用，只保留已应用列表为空
            st = {'engine': 'inplace', 'files': {}, 'applied': []}
        return st

    def _save_state(self):
        tmp = self.state_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fp:
            json.dump(self.state, fp, ensure_ascii=False, indent=1)
        os.replace(tmp, self.state_path)
        if self.mirror_dir:
            try:
                gamefs.FS.makedirs(self.mirror_dir)
                gamefs.FS.write_atomic(f'{self.mirror_dir}/{MIRROR_STATE}',
                                       json.dumps(self.state, ensure_ascii=False).encode('utf-8'))
            except Exception as ex:
                self.log(f'保留状态失败：{ex}')

    # ------------------------------------------------------------ io（meta 只读）
    def _path(self, h):
        return os.path.join(self.dat, h[:2], h)

    def _connect(self):
        from pathlib import Path
        meta = self._meta_local()          # 手机版：拷一份到本地再打开；国际服：解出普通 SQLite 副本
        con = sqlite3.connect(Path(meta).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def _rows(self, con=None):
        """meta 的资源表（只读）。按 meta 文件的修改时间/大小缓存，游戏改了 meta 才重新读。"""
        key = gamefs.FS.stat_key(self.meta)
        cached = getattr(self, '_rows_cache', None)
        if con is None and key and cached and cached[0] == key:
            return cached[1]
        own = con is None
        con = con or self._connect()
        try:
            rows = {r['n']: dict(r) for r in con.execute('select i,n,g,l,c,h,k,s,e from a')}
        finally:
            if own:
                con.close()
        if key:
            self._rows_cache = (key, rows)
        return rows

    def _file_ok(self, row):
        return gamefs.FS.getsize(self._path(row['h'])) == row['l']

    def _backup_path(self, h):
        return os.path.join(self.backup_dir, h)

    def _read_orig(self, row):
        """读取资源的原始内容（被本工具改过的文件从备份读）。返回解密后的数据或 None。
        备份用不了（丢了/大小不对）时，游戏里那份只要不是本工具写进去的，也算原版。"""
        h = row['h']
        rec = self.state.get('files', {}).get(h)
        bp = self._backup_path(h)
        if rec and os.path.exists(bp) and os.path.getsize(bp) == row['l']:
            return xor_file(open(bp, 'rb').read(), row['e'])
        p = self._path(h)
        if gamefs.FS.getsize(p) != row['l']:
            return None
        raw = gamefs.FS.read(p)
        if rec and sha1(raw) == rec.get('new'):
            return None                         # 游戏里是本工具改过的版本，原版只在（已损坏的）备份里
        return xor_file(raw, row['e'])

    def _read_master(self, rows=None):
        """读原版主数据；读不到时抛出说明原因和解决办法的 RuntimeError（界面会直接显示）。"""
        rows = rows or self._rows()
        row = rows.get(MASTER_NAME)
        tips = '请先启动游戏，进到主界面等资源下载完成，完全退出游戏后再打开本工具。'
        if not row:
            raise RuntimeError('资源索引里没有游戏主数据，可能选的不是影之诗的安装目录，或游戏还没下载过资源。' + tips)
        data = self._read_orig(row)
        if data:
            return data
        h, need = row['h'], row['l']
        p, bp = self._path(h), self._backup_path(h)
        if h in self.state.get('files', {}) and os.path.exists(bp) and os.path.getsize(bp) != need:
            why = f'主数据的备份已损坏（备份 {os.path.getsize(bp)} 字节，应为 {need} 字节），游戏里那份是本工具改过的'
        elif gamefs.FS.getsize(p) < 0:
            why = f'游戏主数据文件还没下载（{p}）'
        else:
            why = (f'游戏主数据文件和资源索引对不上（文件 {gamefs.FS.getsize(p)} 字节，索引记录 {need} 字节），'
                   '通常是游戏刚更新、新数据还没下载完')
        try:
            if self.meta_status().get('broken'):
                tips = '资源索引处于被重置的状态，可以先点顶部的「一键恢复」；不行的话' + tips
        except Exception:
            pass
        raise RuntimeError(f'{why}。{tips}')

    # 兼容旧接口
    def _orig_rows(self):
        return self._rows()

    def _read_row_file(self, row):
        return self._read_orig(row)

    def _master(self, rows=None):
        """只读 MasterMemory 实例（按主数据哈希缓存，避免各个列表接口重复反序列化）。"""
        rows = rows or self._rows()
        mrow = rows.get(MASTER_NAME)
        if not mrow:
            return None
        with self._meta_cache_lock:
            c = getattr(self, '_master_cache', None)
            if c and c[0] == mrow['h']:
                return c[1]
        data = self._read_orig(mrow)
        if not data:
            return None
        mm = MasterMemory(data)
        with self._meta_cache_lock:
            self._master_cache = (mrow['h'], mm)
        return mm

    def _labels(self, rows=None):
        """缓存标签字典 {key: text} 及按数字分桶的标签键列表，加速 catalogue/preview 查询。"""
        rows = rows or self._rows()
        mrow = rows.get(MASTER_NAME)
        if not mrow:
            return {}, {}
        with self._meta_cache_lock:
            c = getattr(self, '_labels_cache', None)
            if c and c[0] == mrow['h']:
                return c[1], c[2]
        mm = self._master(rows)
        if not mm:
            return {}, {}
        labels = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
        by_id = {}
        for k in labels:
            for m in LABEL_NUM_RE.finditer(k):
                by_id.setdefault(m.group(0), []).append(k)
        with self._meta_cache_lock:
            self._labels_cache = (mrow['h'], labels, by_id)
        return labels, by_id

    def _asset_index(self, rows=None):
        """一次性扫描 rows，建立按皮肤 ID / 主页插画 ID 索引的资源列表（按 id(rows) 缓存）。"""
        rows = rows or self._rows()
        with self._meta_cache_lock:
            c = getattr(self, '_asset_idx_cache', None)
            if c and c[0] is rows:
                return c[1], c[2]
        skin_by_id, home_by_id = {}, {}
        for n in rows:
            is_skin = bool(ASSET_ANY.search(n))
            is_home = bool(HOME_ASSET.search(n)) and not n.startswith('sound/')
            if not is_skin and not is_home:
                continue
            for m in TOKEN_NUM_RE.finditer(n):
                sid = m.group(1)
                if is_skin:
                    skin_by_id.setdefault(sid, []).append(n)
                if is_home:
                    home_by_id.setdefault(sid, []).append(n)
        with self._meta_cache_lock:
            self._asset_idx_cache = (rows, skin_by_id, home_by_id)
        return skin_by_id, home_by_id

    def _lsm(self, rows=None):
        """原始主数据里的 LeaderSkinMaster：{皮肤 ID: 行}（按主数据文件缓存）。"""
        rows = rows or self._rows()
        mrow = rows.get(MASTER_NAME)
        if not mrow:
            return {}
        with self._meta_cache_lock:
            c = getattr(self, '_lsm_cache', None)
            if c and c[0] == mrow['h']:
                return c[1]
        mm = self._master(rows)
        lsm = {str(r[0]): r for r in mm.table('LeaderSkinMaster')} if mm else {}
        with self._meta_cache_lock:
            self._lsm_cache = (mrow['h'], lsm)
        return lsm

    def _him_ids(self, rows=None):
        """原始主数据里 HomeIllustrationMaster 的插画 ID 集合（按主数据文件缓存）。"""
        rows = rows or self._rows()
        mrow = rows.get(MASTER_NAME)
        if not mrow:
            return set()
        with self._meta_cache_lock:
            c = getattr(self, '_him_cache', None)
            if c and c[0] == mrow['h']:
                return c[1]
        mm = self._master(rows)
        him = {str(r[0]) for r in mm.table('HomeIllustrationMaster')} if mm else set()
        with self._meta_cache_lock:
            self._him_cache = (mrow['h'], him)
        return him

    def _home_source(self, rows, b, lsm=None, him_ids=None):
        """解析主战者皮肤 b 对应的主页插画 ID（卡池主战者靠 LeaderSkinMaster[10]，初代回归靠 CLASSIC_RETURN_HOME）。
        来源本身没有对应主页插画时返回 None。"""
        b = str(b)
        if HOME_PREFAB + b in rows:
            return b
        lsm = lsm if lsm is not None else self._lsm(rows)
        him_ids = him_ids if him_ids is not None else self._him_ids(rows)
        rb = lsm.get(b)
        if rb and len(rb) > 10 and rb[10]:
            c10 = str(rb[10])
            if c10 in him_ids and HOME_PREFAB + c10 in rows:
                return c10
        cr = CLASSIC_RETURN_HOME.get(b)
        if cr and cr in him_ids and HOME_PREFAB + cr in rows:
            return cr
        return None

    def logic_stale(self):
        """已应用的替换是旧版替换逻辑做的、而且新逻辑做出来会不一样（需要重新替换一次）：
        来源模型带进化时间轴/特效的组合一定要重做；其它组合只有主数据的改法变了，只比主数据。
        结果按状态缓存（界面会频繁查询）。"""
        applied = self.state.get('applied') or []
        has_cards = (self.state.get('card_art') or self.state.get('card_style')
                     or self.state.get('card_faces') or self.state.get('frame_gold')
                     or self.state.get('custom_cards') or self.state.get('foil_scenes'))
        if not (applied or has_cards) or self.state.get('logic') == APPLY_LOGIC:
            return False
        rows = self._rows()
        mrow = rows.get(MASTER_NAME)
        if not mrow:
            return False
        key = (json.dumps(applied), self.state.get('time'), mrow['h'])
        c = getattr(self, '_stale_cache', None)
        if c and c[0] == key:
            return c[1]
        stale = True
        try:
            swaps = swap_list(applied)
            deps = self._deps()
            lsm = self._lsm(rows)
            him_ids = self._him_ids(rows)
            if (self.state.get('logic') or 0) < IMAGE_LOGIC:
                pass                       # 图片（卡面、立绘等）的写法变了，所有方案都要重做
            elif (self.state.get('logic') or 0) < MERGE_LOGIC and any(
                    wants(parts, 'model') and model_bound(rows, deps, b)[0]
                    and rep(f'Prefabs/LeaderSkin/class_{b}', b, a) in rows for a, b, parts in swaps):
                pass                       # 模型带进化时间轴/特效的组合：旧版做法游戏加载不到，要重做
            elif (self.state.get('logic') or 0) < 12 and any(
                    parts not in (('home',), SLEEVE_PARTS) and wants(parts, 'home')
                    and HOME_PREFAB + a in rows
                    and (hb := self._home_source(rows, b, lsm, him_ids)) and hb != b
                    for a, b, parts in swaps):
                pass                       # 默认主战者换皮旧版漏换关联主页插画，要重做一次
            elif (mdata := self._read_orig(mrow)):
                out, n, m = self._rewrite_master(mdata, swaps)
                rec = self.state.get('files', {}).get(mrow['h'])
                if not n and not m:
                    stale = rec is not None
                else:
                    fitted = fit_size('master', out, mrow['l'])
                    stale = fitted is None or not rec or rec.get('new') != sha1(xor_file(fitted, mrow['e']))
        except Exception:
            stale = True
        self._stale_cache = (key, stale)
        return stale

    # ------------------------------------------------------------ catalogue
    def catalogue(self):
        """全部主战者皮肤的信息（取原始资源，不受当前替换影响）。"""
        rows = self._rows()
        mm = self._master(rows)
        if mm is None:
            self._read_master(rows)
        labels, lab_by_id = self._labels(rows)
        lsm = mm.table('LeaderSkinMaster')
        by_id, _ = self._asset_index(rows)
        out = []
        for r in lsm:
            sid = str(r[0])
            names = by_id.get(sid, ())
            cats, missing = {}, 0
            for n in names:
                c = categorize(n)
                cats[c] = cats.get(c, 0) + 1
                if not self._file_ok(rows[n]):
                    missing += 1
            pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(sid)))
            n_labels = sum(1 for k in lab_by_id.get(sid, ()) if pat.match(k))
            model = rows.get(f'Prefabs/LeaderSkin/class_{sid}')
            cv = (labels.get(f'LSPT_C{sid}') or '').replace('声优：', '').strip()
            cls = int(r[3]) if isinstance(r[3], int) else 0
            out.append({
                'id': sid, 'name': labels.get(f'LSPT_N{sid}') or r[2], 'nameJp': r[2], 'order': r[1],
                'cls': cls, 'clsName': CLASS_NAMES.get(cls) or labels.get(f'ClassName_{cls:04d}') or '特殊',
                'cv': '' if cv in ('——', '-', '—') else cv, 'cvEn': labels.get(f'LSPT_C{sid}_ENG') or '',
                'downloaded': bool(model) and self._file_ok(model),
                'assets': cats, 'assetTotal': len(names), 'missing': missing, 'labels': n_labels,
                'hasVoice': cats.get('voice', 0) > 0, 'hasEvolve': cats.get('evolve', 0) > 0,
                'hasEvoPoint': cats.get('evo_point', 0) > 0,
                'skinType': r[6] if len(r) > 6 else 0, 'deluxe': len(r) > 6 and r[6] == 1,
            })
        return out

    def preview(self, a, b):
        """预览把 a 显示为 b 时会替换哪些资源。原皮肤没有对应资源的项目无法替换（不能往索引里加东西）。"""
        a, b = str(a), str(b)
        rows = self._rows()
        lsm = self._lsm(rows)
        him_ids = self._him_ids(rows)
        ra, rb = lsm.get(a), lsm.get(b)
        frames = frame_native(ra, rb, None)
        bound, mb = model_bound(rows, self._deps(), b)
        hb = self._home_source(rows, b, lsm, him_ids)
        a_has_home = HOME_PREFAB + a in rows
        mapped_home = bool(a_has_home and hb and hb != b)
        items = []
        replaced_a = set()
        skin_by_id, home_by_id = self._asset_index(rows)
        for nb in sorted(skin_by_id.get(b, ())):
            if HOME_ASSET.search(nb) and (hb != b or not a_has_home):
                continue
            na = rep(nb, b, a)
            cat = categorize(nb)
            if BASE_ID_ASSET.search(nb):
                status = 'native'                  # 进化特效：改 BaseSkinId 后直接用来源原生资源
            elif nb in bound:
                cat = 'model'                      # 模型自己的进化时间轴/特效：并进模型主文件
                status = ('skip' if rep(mb, b, a) not in rows else
                          'missing' if not self._file_ok(rows[nb]) else 'merge')
            elif na not in rows and frames and FRAME_ASSET.search(nb):
                status = 'native'                  # 战斗边框/遮罩/进化点框：同样按 BaseSkinId 加载来源的
            elif na not in rows:
                status = 'skip'                    # A 没有这个资源，无法替换
            elif not self._file_ok(rows[nb]):
                status = 'missing'                 # 来源没下载
            elif not self._file_ok(rows[na]):
                status = 'target_missing'          # 目标没下载
            else:
                status = 'replace'
                replaced_a.add(na)
            # 并进模型的项目在原皮肤里不一定有同名资源，显示来源的名字
            items.append({'name': nb if status == 'merge' else na, 'from': nb, 'cat': cat, 'status': status})
        if mapped_home:
            for nb in sorted(home_by_id.get(hb, ())):
                na = rep(nb, hb, a)
                if na not in rows:
                    continue
                status = ('missing' if not self._file_ok(rows[nb]) else
                          'target_missing' if not self._file_ok(rows[na]) else 'replace')
                if status == 'replace':
                    replaced_a.add(na)
                items.append({'name': na, 'from': nb, 'cat': 'home', 'status': status})
        keep = sorted(n for n in skin_by_id.get(a, ()) if n not in replaced_a
                      and rep(n, a, b) not in rows)
        labels, lab_by_id = self._labels(rows)
        evolve = None
        if rb and len(rb) > 9:
            evolve = {'skinType': rb[6], 'deluxe': rb[6] == 1, 'base': str(rb[9] or rb[0]),
                      # 原皮肤没有专属边框、来源有：战斗边框和进化点插图只能一起换（游戏按同一个编号加载）
                      'frameLink': is_special(rb) and not is_special(ra),
                      # 换进化演出会连带换掉战斗边框和进化点插图
                      'evolveFrames': frame_native(ra, rb, ('evolve',)) or (is_special(ra) and not is_special(rb))}
        pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(b)))
        subs = [{'key': rep(k, b, a), 'text': labels[k]} for k in lab_by_id.get(b, ())
                if pat.match(k) and not k.startswith(HOME_LABEL)]
        h_pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(hb))) if hb else None
        homes = ([{'name': rep(k, hb, a), 'text': labels[k], 'cat': 'home', 'status': 'replace'}
                  for k in lab_by_id.get(hb, ()) if h_pat.match(k) and k.startswith(HOME_LABEL) and rep(k, hb, a) in labels]
                 if h_pat else [])
        items += homes
        cats = []
        for key, label, _ in CATEGORIES:
            its = [x for x in items if x['cat'] == key]
            if its:
                good = ('replace', 'native', 'merge')
                cats.append({'key': key, 'label': label, 'count': sum(1 for x in its if x['status'] in good),
                             'missing': sum(1 for x in its if x['status'] not in good), 'items': its})
        if subs:
            cats.append({'key': 'subtitle', 'label': '字幕与名字', 'count': len(subs), 'missing': 0,
                         'items': [{'name': s['key'], 'text': s['text'], 'cat': 'subtitle', 'status': 'replace'} for s in subs]})
        good = ('replace', 'native', 'merge')
        ok = sum(1 for x in items if x['status'] in good)
        return {'target': a, 'source': b, 'categories': cats, 'total': ok + len(subs), 'evolve': evolve,
                'homeUnavail': bool(a_has_home and not hb),
                'missing': sum(1 for x in items if x['status'] not in good),
                'keep': [{'name': n, 'cat': categorize(n)} for n in keep]}

    @staticmethod
    def _img_fmt():
        """预览图存什么格式：优先 WebP；手机版（Chaquopy）的 Pillow 没编进 WebP（存图报 KeyError('WEBP')，
        2026-11-30 朋友手机上图片全不显示就是它），改存 PNG。"""
        try:
            from PIL import features
            if features.check('webp'):
                return 'webp', 'WEBP', {'quality': 88, 'method': 2}
        except Exception:
            pass
        return 'png', 'PNG', {'compress_level': 3}

    def export_image(self, kind, sid, cache_dir):
        """把皮肤的某张图导出为 WebP（带缓存），返回文件路径或 None。"""
        srcs = IMAGE_KINDS.get(kind)
        if not srcs:
            return None
        if kind == 'sleeve' and sleeve1.is_classic(sid):
            if not self.sleeve1:
                return None
            os.makedirs(cache_dir, exist_ok=True)
            ext, fmt, opts = self._img_fmt()
            out = os.path.join(cache_dir, f'sleeve_{sid}_{self.sleeve1.ident[:12]}.{ext}')
            if not os.path.exists(out):
                try:
                    img = self.sleeve1.image(sid)
                    img.thumbnail(srcs[0][1])
                    tmp = out + f'.{threading.get_ident()}.tmp'
                    img.save(tmp, fmt, **opts)
                    os.replace(tmp, out)
                except Exception as ex:
                    self.last_image_error = f'sleeve/{sid}：{ex!r}'
                    return None
            return out
        rows = self._rows()
        for tpl, size in srcs:
            row = rows.get(tpl.format(id=sid))
            if not row or not self._file_ok(row):
                continue
            os.makedirs(cache_dir, exist_ok=True)
            ext, fmt, opts = self._img_fmt()
            out = os.path.join(cache_dir, f'{kind}_{sid}_{row["h"][:10]}.{ext}')
            if os.path.exists(out):
                return out
            try:
                env = UnityPy.load(self._read_orig(row))
                texs = [o for o in env.objects if o.type.name == 'Texture2D']
                if kind == 'sleeve':
                    texs.sort(key=lambda o: o.read().m_Name != f'sleeve_{sid}')
                for obj in texs:
                    if obj.type.name == 'Texture2D':
                        img = obj.read().image.convert('RGBA')
                        if size:
                            img.thumbnail(size)
                        tmp = out + f'.{threading.get_ident()}.tmp'
                        img.save(tmp, fmt, **opts)
                        os.replace(tmp, out)
                        return out
            except Exception as ex:
                # 记下原因（界面后端会写进日志一次；手机上图片全不显示时靠它排查）
                import traceback
                self.last_image_error = f'{kind}/{sid}（{tpl.format(id=sid)}）：{ex!r}\n{traceback.format_exc()}'
                continue
        return None

    # ------------------------------------------------------------ meta 健康检查 / 一键恢复
    @staticmethod
    def meta_stats(path):
        from pathlib import Path
        con = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        try:
            total, done = con.execute('select count(*), coalesce(sum(s=1),0) from a').fetchone()
            need = con.execute('select coalesce(sum(l),0) from a where s=0').fetchone()[0]
            root = (con.execute("select h from c where n='//root'").fetchone() or [''])[0]
            return {'total': total, 'done': done, 'needGb': round(need / 2 ** 30, 1), 'root': root,
                    'healthy': bool(total) and done >= total * 0.5}
        finally:
            con.close()

    def _meta_backups(self):
        """可用的健康 meta 备份（新的在前）：本工具的备份、旧版工具留在游戏目录的备份。"""
        out = []
        for p in (os.path.join(self.backup_dir, 'meta.good'), os.path.join(self.persist, 'meta.skinswap.bak')):
            if os.path.isfile(p):
                try:
                    st = self.meta_stats(p)
                    if st['healthy']:
                        out.append((os.path.getmtime(p), p, st))
                except Exception:
                    pass
        return [(p, st) for _, p, st in sorted(out, reverse=True)]

    def _meta_local(self):
        """当前 meta 的本地可读路径（电脑版就是游戏里那份；手机版是拷到本地的副本；
        国际服的 meta 是加密的，换成解密后的普通 SQLite 副本——只读，游戏里的 meta 不动）。"""
        p = gamefs.FS.local_path(self.meta, self.cache_dir)
        try:
            return intl.plain_meta(p, self.state_dir, self.cache_dir)
        except intl.IntlError as ex:
            raise RuntimeError(f'读不了国际服的资源索引：{ex}。')

    def backup_meta_if_healthy(self):
        try:
            if not self.meta_stats(self._meta_local())['healthy']:
                return False
            os.makedirs(self.backup_dir, exist_ok=True)
            dst = os.path.join(self.backup_dir, 'meta.good')
            tmp = dst + '.tmp'
            gamefs.FS.copy_out(self.meta, tmp)
            os.replace(tmp, dst)
            return True
        except Exception:
            return False

    def meta_status(self):
        """{'broken': 游戏是否把索引重置了, 'needGb', 'canRestore'}"""
        try:
            cur = self.meta_stats(self._meta_local())
        except Exception as ex:
            # 读不出来（游戏正在更新/占用、国际服解密失败等）不等于被重置：单独报，带上原因
            # （旧版这里报成“被重置了，要重新下载约 0 GB”，用户看不出真正的问题）
            return {'broken': False, 'unreadable': True, 'needGb': 0, 'canRestore': False, 'error': str(ex)}
        if cur['healthy']:
            return {'broken': False, 'needGb': cur['needGb'], 'canRestore': False}
        return {'broken': True, 'needGb': cur['needGb'], 'canRestore': bool(self._meta_backups())}

    def restore_meta(self):
        """用健康的备份恢复 meta；备份里标为已下载但文件已不在的条目改回未下载（让游戏补下）。"""
        backs = self._meta_backups()
        if not backs:
            raise RuntimeError('没有找到可用的索引备份')
        src, st = backs[0]
        os.makedirs(self.backup_dir, exist_ok=True)
        gamefs.FS.copy_out(self.meta, os.path.join(self.backup_dir, f'meta.before-restore-{time.strftime("%Y%m%d-%H%M%S")}'))
        # 先在本地副本上改好，再整个替换游戏里的 meta
        work = os.path.join(self.backup_dir, 'meta.restore.tmp')
        shutil.copyfile(src, work)
        con = sqlite3.connect(work, timeout=30)
        try:
            bad = []
            for i, h, l in con.execute('select i,h,l from a where s=1 and h<>""'):
                if gamefs.FS.getsize(self._path(h)) == l or (h in self.state.get('files', {})):
                    continue
                bad.append(i)
            if bad:
                con.executemany('update a set s=0 where i=?', [(i,) for i in bad])
                con.commit()
        finally:
            con.close()
        gamefs.FS.copy_in(work, self.meta)
        os.remove(work)
        self._rows_cache = None
        now = self.meta_stats(self._meta_local())
        return {'from': src, 'done': now['done'], 'total': now['total'], 'needGb': now['needGb'], 'fixed': len(bad)}

    # ------------------------------------------------------------ revert
    def revert_all(self):
        """把本工具改过的缓存文件原样拷回。被游戏重新下载/更新过的文件不动。"""
        self._wait_precompute(None)
        with self._io_lock:
            return self._revert_locked()

    def _revert_locked(self):
        reverted, skipped = 0, 0
        for h, rec in list(self.state.get('files', {}).items()):
            p, bp = self._path(h), self._backup_path(h)
            try:
                cur = gamefs.FS.read(p) if gamefs.FS.getsize(p) >= 0 else None
            except OSError:
                cur = None
            if cur is not None and sha1(cur) == rec['new'] and os.path.exists(bp):
                gamefs.FS.copy_in(bp, p)
                reverted += 1
            else:
                skipped += 1
            if os.path.exists(bp):
                os.remove(bp)
            self._mirror_drop(h)
        if self.state.get('hotfix'):
            reverted += self._code_patch().revert(self.state['hotfix'])
        try:
            # 旧版（v2.3.4）先打异画补丁、后开 120 帧时，还原会把判断高级异画的入口弄坏（游戏打开牌组/手牌卡死），
            # 没有记录也查一遍所有代码副本，坏了就指回原版
            for p in hotfix.repair(self.data_dir):
                self.log(f'已修复游戏代码 {p}：判断高级异画的函数入口损坏（会导致打开牌组/手牌时卡死）')
        except Exception:
            pass
        self.state = {'engine': 'inplace', 'files': {}, 'applied': []}
        self._save_state()
        return reverted, skipped

    # ------------------------------------------------------------ intl
    def is_intl(self):
        """国际服的 meta 是加密的（国服是明文 SQLite）。"""
        try:
            return intl.is_encrypted(self.meta)
        except OSError:
            return False

    def _code_patch(self):
        """要改的游戏代码：国服是 Hotfix 程序集（View.bytes），国际服是 GameAssembly.dll 的原生代码。"""
        return hotfix_intl if self.is_intl() else hotfix

    # ------------------------------------------------------------ apply
    @classmethod
    def _norm_swaps(cls, swaps):
        swaps = swap_list(swaps)
        keys = [cls.group_of(a, parts) for a, _, parts in swaps]
        if len(set(keys)) != len(keys):
            raise ValueError('同一个目标皮肤只能设置一个来源')
        return swaps

    def apply(self, swaps, progress=None, only=None):
        """swaps: [(目标A, 来源B)]。先还原旧改动，再按当前资源重新生成。
        only：只替换这些组（{'skin:A', 'home:A', 'cards'}），其它组的文件原样不动（见 _apply_locked）。"""
        swaps = self._norm_swaps(swaps)
        self._wait_precompute(swaps, progress)
        with self._io_lock:
            return self._apply_locked(swaps, progress, set(only) if only is not None else None)

    @staticmethod
    def group_of(a, parts):
        """一组替换的键：主页插画替换是 home:插画ID，其它（主战者换皮、一代主战者、借底子）是 skin:皮肤ID。"""
        if parts == SLEEVE_PARTS:
            return f'sleeve:{a}'
        return f'home:{a}' if parts == ('home',) else f'skin:{a}'

    def _guess_group(self, name, applied, classic_pairs):
        """旧版记录里没写组：按资源名和当时的方案推断。认不出返回 None（只在全部替换时处理）。"""
        if name == MASTER_NAME:
            return 'master'
        home = HOME_ASSET.search(name) is not None
        homes = [a for a, _, parts in applied if parts == ('home',)]
        skins = [a for a, _, parts in applied if parts != ('home',)] + [str(a) for a, _ in classic_pairs]
        if home:
            for a in homes:
                if is_skin_asset(name, a):
                    return f'home:{a}'
        for a in skins:
            if is_skin_asset(name, a):
                return f'skin:{a}'
        return None

    def _revert_files(self, hs):
        """把这些缓存文件原样拷回（被游戏更新过的不动）。返回拷回的个数。"""
        n = 0
        files = self.state.get('files', {})
        for h in hs:
            rec = files.get(h)
            if not rec:
                continue
            p, bp = self._path(h), self._backup_path(h)
            try:
                cur = gamefs.FS.read(p) if gamefs.FS.getsize(p) >= 0 else None
            except OSError:
                cur = None
            if cur is not None and sha1(cur) == rec['new'] and os.path.exists(bp):
                gamefs.FS.copy_in(bp, p)
                n += 1
            if os.path.exists(bp):
                os.remove(bp)
            self._mirror_drop(h)
            files.pop(h, None)
        return n

    def _apply_locked(self, swaps, progress, only=None):
        prev = json.loads(json.dumps(self.state or {}))
        keep = {}                       # 部分替换时没选中、原样保留的文件记录
        saved = None                    # 部分替换时临时换掉的设置（结束后恢复）
        if only is None:
            self.revert_all()
            eff = swaps
            sel = swaps
        else:
            prev_applied = swap_list(prev.get('applied') or [])
            prev_classic = [(str(a), str(c)) for a, c in prev.get('classic') or []]
            # 没选中的组保持现在游戏里的样子，选中的组按新方案
            eff = [x for x in prev_applied if self.group_of(x[0], x[2]) not in only] + \
                  [x for x in swaps if self.group_of(x[0], x[2]) in only]
            home_targets = {x[0] for x in eff if x[2] == ('home',)}
            eff_clean = []
            for a, b, parts in eff:
                if parts not in (('home',), SLEEVE_PARTS) and a in home_targets and wants(parts, 'home'):
                    keep_p = tuple(k for k in (parts or PART_KEYS) if k != 'home')
                    if not keep_p:
                        continue
                    eff_clean.append((a, b, keep_p))
                else:
                    eff_clean.append((a, b, parts))
            eff = eff_clean
            sel = [x for x in eff if self.group_of(x[0], x[2]) in only]
            saved = {k: getattr(self, k) for k in ('classic', 'card_art', 'card_style', 'card_quiet',
                                                   'card_style_keepvoice', 'card_style_voice', 'card_faces',
                                                   'custom_cards', 'foil_scenes')}
            self.classic = [x for x in prev_classic if f'skin:{x[0]}' not in only] + \
                           [(str(a), str(c)) for a, c in (saved['classic'] or []) if f'skin:{a}' in only]
            prev_custom = norm_custom_cards(prev.get('custom_cards'))
            eff_custom = {cid: v for cid, v in prev_custom.items() if f'customcard:{cid}' not in only}
            eff_custom.update({cid: v for cid, v in norm_custom_cards(saved['custom_cards']).items()
                               if f'customcard:{cid}' in only})
            self.custom_cards = {cid: v for cid, v in eff_custom.items() if f'customcard:{cid}' in only}
            self._eff_custom_cards = eff_custom
            if 'cards' not in only:
                self.card_art = [int(c) for c in prev.get('card_art') or []]
                self.card_style = norm_styles(prev.get('card_style'))
                self.card_quiet = [int(c) for c in prev.get('card_quiet') or []]
                self.card_style_keepvoice = [int(c) for c in prev.get('card_style_keepvoice') or []]
                self.card_style_voice = True
                self.card_faces = norm_faces(prev.get('card_faces'))
                self.foil_scenes = norm_foil_scenes(prev.get('foil_scenes'))
            # 只还原选中组的文件 + 主数据（所有组共用，每次按完整方案重算）+ 游戏代码补丁
            files = self.state.get('files', {})
            drop = []
            for h, rec in files.items():
                g = rec.get('group') or self._guess_group(rec['name'], prev_applied, prev_classic)
                if rec['name'] == MASTER_NAME or g in only:
                    drop.append(h)
                else:
                    keep[h] = dict(rec, group=g) if g else dict(rec)
            self._revert_files(drop)
            if self.state.get('hotfix'):
                self._code_patch().revert(self.state['hotfix'])
                self.state['hotfix'] = {}
            try:
                hotfix.repair(self.data_dir)
            except Exception:
                pass
            self._save_state()
        try:
            return self._apply_inner(swaps if only is None else eff, sel, progress, only, keep, prev)
        finally:
            if saved:
                for k, v in saved.items():
                    setattr(self, k, v)

    def _apply_inner(self, swaps, sel, progress, only, keep, prev):
        """swaps：完整生效的方案（主数据、代码补丁按它算）；sel：这次要重新生成文件的部分。"""
        if self.meta_status()['broken']:
            raise RuntimeError('游戏的资源索引现在处于被重置的状态，请先在顶部点“一键恢复”，再进行替换')
        self.backup_meta_if_healthy()
        rows = self._rows()
        os.makedirs(self.backup_dir, exist_ok=True)
        report = []
        stats = {'changed': 0, 'skipped': 0, 'failed': 0, 'too_big': 0, 'labels': 0, 'no_target': 0, 'native': 0}
        # 普通换皮包含主战者模型的目标，一代主战者整个让出来；只换了一部分（比如只换「对战立绘」用二代原生的开战立绘，
        # 2026-12-01 用户：「让一代的巴巴洛丝兼容二代的巴巴洛丝的开战立绘」）时一代照常做，只跳过那几部分
        user_targets = {a for a, _, parts in swaps if parts not in (('home',), SLEEVE_PARTS) and wants(parts, 'model')}
        self._classic_yield = {}
        for a, _, parts in swaps:
            if parts and parts not in (('home',), SLEEVE_PARTS) and not wants(parts, 'model'):
                self._classic_yield.setdefault(str(a), set()).update(p for p in parts if p != 'subtitle')
        donors = self._classic_donor_swaps(user_targets)
        sel_donors = donors if only is None else [d for d in donors if f'skin:{d[0]}' in only]
        self._plan_groups = []
        plan, results, total = self._compute(sel + sel_donors, rows, stats, progress)
        plan_groups = getattr(self, '_plan_groups', [])
        groups = {}                     # 哈希 → 组（写进状态记录，下次可以只替换某一组）

        # 借来的模型包（一代骨骼写在它上面）：{A: (底子 ID, 明文 或 None)}
        donor_models = {}
        for k, (a, b, nb, na) in enumerate(plan):
            if (a, b, self.CLASSIC_DONOR_PARTS) in donors and na == f'Prefabs/LeaderSkin/class_{a}':
                donor_models[a] = (b, results.get(k, (None,))[0])
        files = {}
        for k in sorted(results):
            a, b, nb, na = plan[k]
            fitted, notes, add = results[k]
            report.extend(notes)
            for sk, v in add.items():
                stats[sk] = stats.get(sk, 0) + v
            if fitted is not None:
                dst = rows[na]
                files[dst['h']] = (na, xor_file(fitted, dst['e']))
                if k < len(plan_groups):
                    groups[dst['h']] = plan_groups[k]
                else:
                    parts = next((p for x, y, p in sel + sel_donors if x == a and y == b), None)
                    groups[dst['h']] = self.group_of(a, parts)
        self._cache_prune()
        frame_groups = {}
        frame_slots = self._classic_frame_slots(rows, user_targets, swaps)
        kept = []
        if only is None:
            classic_done = self._classic_files(rows, user_targets, files, stats, report, progress, total,
                                               donor_models, frame_slots, frame_groups)
        else:
            all_classic = list(self.classic or [])
            self.classic = [x for x in all_classic if f'skin:{x[0]}' in only]
            before = set(files)
            try:
                classic_done = self._classic_files(rows, user_targets, files, stats, report, progress, total,
                                                   donor_models, frame_slots, frame_groups)
            finally:
                self.classic = all_classic
            kept = [x for x in (prev.get('classic') or []) if f'skin:{x[0]}' not in only]
            classic_done = kept + list(classic_done)
        for h, (na, _) in files.items():
            if h not in groups:
                if h in frame_groups:
                    groups[h] = frame_groups[h]
                else:
                    a = next((str(x[0]) for x in classic_done if is_skin_asset(na, str(x[0]))), None)
                    groups[h] = f'skin:{a}' if a else None
        self._custom_card_files(rows, files, groups, stats, report, progress, total)
        for a, b, _ in (donors if only is None else sel_donors):
            report.append(f'一代主战者：{self._skin_label(a)} 是特殊皮肤，模型借用了普通皮肤 {self._skin_label(b)} 的底子，'
                          f'进化和超进化改用通用效果')

        # 主数据：字幕/名字 + 让原皮肤按来源的豪华进化方式演出（BaseSkinId/SkinType），保持文件大小不变
        mrow = rows.get(MASTER_NAME)
        if mrow:
            mdata = self._read_orig(mrow)
            if mdata:
                out, n_labels, n_evo = self._rewrite_master(mdata, swaps + donors, classic_done, donors, frame_slots)
                if n_labels or n_evo:
                    fitted = fit_size('master', out, mrow['l'])
                    if fitted is None:
                        report.append('主数据：改完后放不下，跳过字幕与进化演出设置')
                    else:
                        files[mrow['h']] = (MASTER_NAME, xor_file(fitted, mrow['e']))
                        stats['labels'] = n_labels
                        stats['evolve'] = n_evo
                        if n_evo and swaps:
                            report.append('主数据：已让原皮肤按来源皮肤的方式加载进化演出/战斗边框/进化点插图，并同步立绘摆放位置')
                        if self.card_art:
                            report.append(f'卡面：{len(self.card_art)} 张卡显示成动态异画（普通版和闪卡版都换）')
                            if self.quiet_effective():
                                report.append(f'卡面：其中 {len(self.quiet_effective())} 张关掉了入场立绘演出')
                        if self.card_style:
                            report.append(f'卡牌风格：{len(self.card_style)} 张卡换成了指定的风格')
                        if self.names:
                            report.append(f'卡牌改名：{len(self.names)} 张卡的卡名已改')
                        if self.avatar and getattr(self, '_avatar_rows', 0):
                            report.append(f'乐园小人：{getattr(self, "_avatar_rows", 0)} 处装扮显示成了别的模型')
                        if self.frame_gold and getattr(self, '_gold_rows', 0):
                            report.append('暗金卡框：已让有暗金框版本的卡显示官方暗金框（其它卡保持默认）')
                        if self.faces_effective():
                            report.append(f'卡面互换：{len(self.faces_effective())} 张卡显示成了别的卡的卡面')
                        for a, b in getattr(self, 'faces_skipped', []):
                            report.append(f'卡面互换：{a} 是随从（有进化后的卡面），{b} 没有进化卡面，这组跳过了')

        # 写入：先备份原文件，再原子替换
        if progress:
            progress(total - 1, total, '写入游戏文件…')
        written = {}
        code_rec = {}
        try:
            card_code = self.uses_foil_code()
            home_voice = self.home_voice_map(swaps, rows)
            gold_code = bool(self.frame_gold and getattr(self, '_gold_rows', 0))
            foil_scenes = norm_foil_scenes(self.foil_scenes)
            if foil_scenes and self.is_intl():
                # 国际服还没有「普卡显示为闪卡」的补丁（界面上已灰掉），配置里带着国服的设置时直接忽略
                self.log('普卡显示为闪卡：国际服暂不支持，这次没有生效')
                foil_scenes = ()
            has_master = MASTER_NAME in {n for n, _ in files.values()}
            evo_ids = self.evo1_ids(swaps, classic_done)
            if ((card_code or home_voice or gold_code) and has_master) or foil_scenes or evo_ids:
                # 卡面异画的人物动画按卡 ID 加载：改游戏代码让普通卡按主数据里的映射去找异画的动画；
                # 主页插画的语音包按插画 ID 加载：同一张映射表，让没有语音的插画去加载来源插画的语音包；
                # 暗金卡框：战场上只按 StyleId 查表改成带 CardId 校验，阻止未装备风格的普通卡变暗金框；
                # 普卡变闪卡：仅拦截指定场景的视觉展示与全金卡组牌堆特效，不动抽卡包与合成数据
                patch = self._code_patch()
                code_rec, bad, skipped = patch.apply(
                    self.data_dir,
                    card=bool(card_code and has_master),
                    home=bool(home_voice and has_master),
                    frame_gold=bool(gold_code and has_master),
                    foil_scenes=foil_scenes,
                    evo_ids=evo_ids,
                )
                for p, why in bad:
                    report.append(f'游戏代码：认不出 {p}（{why}），这份没改，卡面效果或主页语音可能不完整')
                for p, ver, why in skipped:
                    # 旧版本热更新副本（游戏按版本号只加载最新的那份），改不动不影响游戏，不当失败报给用户
                    self.log(f'游戏代码：旧版本副本 {".".join(map(str, ver)) if ver else "?"} 当前游戏不会加载，'
                             f'已跳过（{why}）')
                if code_rec:
                    parts_desc = []
                    if card_code and has_master:
                        parts_desc.append('让普通卡也加载异画的人物动画')
                    if home_voice and has_master:
                        parts_desc.append('让没有语音的主页插画加载来源插画的语音')
                    if gold_code and has_master:
                        parts_desc.append('修复战场非暗金卡误变暗金边框')
                    if foil_scenes:
                        sc_txt = '、'.join(FOIL_SCENE_LABELS.get(s, s) for s in foil_scenes)
                        parts_desc.append(f'普卡显示为官方闪卡（仅生效于：{sc_txt}，不影响抽卡包）')
                    if evo_ids:
                        parts_desc.append(f'{len(evo_ids)} 个主战者使用一代进化动画（进化卡牌放左上角）')
                    report.append(f'游戏代码：已修改 {len(code_rec)} 份（{"；".join(parts_desc)}）')
                if home_voice and has_master:
                    report.append(f'主页插画：{len(home_voice)} 张原本没有语音（{"、".join(home_voice)}），'
                                  f'已改成直接播放来源插画的语音和台词')
            for h, (name, enc) in files.items():
                p, bp = self._path(h), self._backup_path(h)
                if not os.path.exists(bp):
                    gamefs.FS.copy_out(p, bp)
                    if self.mirror_dir:
                        with open(bp, 'rb') as fp:
                            self._mirror_put(h, fp.read())
                gamefs.FS.write_atomic(p, enc)
                written[h] = {'name': name, 'new': sha1(enc), 'group': 'master' if name == MASTER_NAME else groups.get(h)}
        finally:
            fresh = [v for v in written.values() if v['name'] != MASTER_NAME]
            written = dict(keep, **written)
            self.state = {'engine': 'inplace', 'files': written, 'applied': [swap_record(*s) for s in swaps],
                          'card_art': [int(c) for c in self.card_art] if MASTER_NAME in
                          {v['name'] for v in written.values()} else [],
                          'card_style': {str(k): int(v) for k, v in self.card_style.items()} if MASTER_NAME in
                          {v['name'] for v in written.values()} else {},
                          'card_style_keepvoice': self.keepvoice_effective() if MASTER_NAME in
                          {v['name'] for v in written.values()} else [],
                          'card_quiet': sorted(int(c) for c in self.card_quiet if int(c) in {int(x) for x in self.card_art})
                          if MASTER_NAME in {v['name'] for v in written.values()} else [],
                          'card_faces': self.faces_effective() if MASTER_NAME in
                          {v['name'] for v in written.values()} else [],
                          'hotfix': code_rec,
                          'foil_scenes': foil_scenes if code_rec else [],
                          'classic_evo1': evo_ids if code_rec else [],
                          'frame_gold': bool(self.frame_gold),
                          'names': {str(k): str(v) for k, v in (self.names or {}).items()},
                          'avatar': [list(x) for x in (self.avatar or [])]
                          if MASTER_NAME in {v['name'] for v in written.values()} else [],
                          'classic': [list(x) for x in classic_done],
                          'classic_frames': bool(self.classic_frames),
                          'classic_noframe': self.classic_noframe_effective(classic_done),
                          'custom_cards': norm_custom_cards(
                              getattr(self, '_eff_custom_cards', None) if only is not None else self.custom_cards),
                          # 部分替换时没重做的一代主战者还是旧生成方式做的，版本号沿用之前的
                          'classic_algo': (prev.get('classic_algo', '') if kept else classic.ALGO_VER) if classic_done else '',
                          'sleeve1_algo': sleeve1.VER,
                          'logic': APPLY_LOGIC, 'time': time.time()}
            self._save_state()
        stats['changed'] = len(fresh)
        if stats['native']:
            report.append(f'豪华进化演出：直接使用来源皮肤的原生进化特效（{stats["native"]} 项）、进化音效和战斗边框')
        if stats.get('native_frame'):
            report.append(f'战斗边框与进化点插图：直接使用来源皮肤的原生资源（{stats["native_frame"]} 项）')
        if stats.get('merged'):
            report.append(f'模型自带的进化动作/特效：{stats["merged"]} 个包已并入模型，随模型一起加载')
        if stats['no_target']:
            report.append(f'{stats["no_target"]} 项来源资源在原皮肤里没有对应位置（多为其它模式的图片），保持原样')
        if progress:
            progress(total, total, '完成')
        self.last_stats = stats
        return stats['changed'], report

    def _compute(self, swaps, rows, stats, progress=None, cancel=None):
        """生成每一项要写入的内容（不碰游戏文件，结果进缓存）。返回 (plan, {k: (明文, 日志, 统计)}, total)。"""
        plan, plan_groups = [], []
        self._sleeve_fx = {}   # (目标卡背, c1_一代卡背) -> {一代贴图名: (二代贴图名, 是否借来当载体)}（_fit_item 用）
        merges = {}            # (A, 来源模型) -> [并进模型的来源依赖包]
        shares = {}            # (A, 来源包) -> [目标不会加载的来源共享依赖包]（原样并进去，CAB 名不改）
        lsm = self._lsm(rows)
        him_ids = self._him_ids(rows)
        deps = self._deps()
        skin_by_id, home_by_id = self._asset_index(rows)
        mem_srcs, src_ids = {}, {}
        for a, b, parts in swaps:
            grp = self.group_of(a, parts)
            if str(b).startswith(thirdmod.MOD_PREFIX):
                mf = thirdmod.load_mod(self.mods_dir, b)
                if not mf:
                    stats['no_target'] = stats.get('no_target', 0) + 1
                    continue
                assets = mf.get('assets') or {}
                # 收集该 Mod 内按 orig_id 分组的资产，支持同一个包内多种来源编号资产各自映射到 a
                for nb, rec in sorted(assets.items()):
                    src_sid = str(rec.get('orig_id') or mf.get('orig_id') or '')
                    if not src_sid:
                        continue
                    na = rep(nb, src_sid, a)
                    if BASE_ID_ASSET.search(nb):
                        continue
                    if not wants(parts, categorize(nb)):
                        if na in rows:
                            stats['excluded'] = stats.get('excluded', 0) + 1
                        continue
                    if na not in rows:
                        stats['no_target'] = stats.get('no_target', 0) + 1
                        continue
                    raw = thirdmod.read_mod_asset(self.mods_dir, b, rec)
                    if raw is None:
                        stats['skipped'] = stats.get('skipped', 0) + 1
                        continue
                    mem_srcs[(a, nb)] = raw
                    src_ids[(a, nb)] = src_sid
                    bound_m, mb_m = model_bound(rows, deps, src_sid)
                    if nb in bound_m:
                        if wants(parts, 'model') and rep(mb_m, src_sid, a) in rows:
                            merges.setdefault((a, mb_m), []).append(nb)
                            stats['merged'] = stats.get('merged', 0) + 1
                        continue
                    plan.append((a, b, nb, na))
                    plan_groups.append(grp)
                    shared = shared_deps(rows, deps, nb, na, src_sid)
                    if shared:
                        shares.setdefault((a, nb), []).extend(shared)
                        stats['shared'] = stats.get('shared', 0) + len(shared)
                continue
            if parts == SLEEVE_PARTS:
                # 卡背：整个材质包（主贴图、动态卡背的遮罩和特效设置）换成来源卡背的，包里的编号改成目标的；
                # 来源引用、目标不会加载的共享特效贴图（Card/Common/Foil/…）并进来（2026-12-01 用户要求加卡背替换）
                tid, fx_merge = b, []
                if sleeve1.is_classic(b):
                    # 一代卡背：借一个卡背材质包当底子（目标是静态的就用它自己），主贴图换成一代图案（见 _fit_item）；
                    # 豪华卡背（有动态效果）借二代动态卡背当底子，用到的闪卡贴图包并进来，材质参数改成一代的
                    if not self.sleeve1 or b[len(sleeve1.PREFIX):] not in self.sleeve1.items:
                        stats['no_target'] = stats.get('no_target', 0) + 1
                        continue
                    fxd = self.sleeve1.fx(b)
                    tid = self._sleeve_template(a, rows, anim=bool(fxd))
                    if fxd:
                        spec, fx_merge = self._sleeve_fx_plan(fxd, rows)
                        self._sleeve_fx[(a, b)] = spec
                nb, na = f'Sleeve/Materials/sleeve_{tid}_M', f'Sleeve/Materials/sleeve_{a}_M'
                if nb in rows and na in rows:
                    plan.append((a, b, nb, na))
                    plan_groups.append(grp)
                    shared = (shared_deps(rows, deps, nb, na, tid) if tid != a and not fx_merge else []) + fx_merge
                    if shared:
                        shares.setdefault((a, nb), []).extend(shared)
                        stats['shared'] = stats.get('shared', 0) + len(shared)
                else:
                    stats['no_target'] = stats.get('no_target', 0) + 1
                continue
            frames = frame_native(lsm.get(a), lsm.get(b), parts)
            bound, mb = model_bound(rows, deps, b)
            hb = None
            a_has_home = HOME_PREFAB + a in rows
            if parts != ('home',) and wants(parts, 'home') and a_has_home:
                hb = self._home_source(rows, b, lsm, him_ids)
            for nb in sorted(skin_by_id.get(b, ())):
                if parts != ('home',) and HOME_ASSET.search(nb) and hb and hb != b:
                    continue
                na = rep(nb, b, a)
                if BASE_ID_ASSET.search(nb):
                    if wants(parts, 'evolve'):
                        stats['native'] = stats.get('native', 0) + 1     # 进化特效按 BaseSkinId 直接加载来源皮肤的原生资源
                    continue
                if frames and na not in rows and FRAME_ASSET.search(nb):
                    stats['native_frame'] = stats.get('native_frame', 0) + 1   # 战斗边框/进化点框同样直接用来源的
                    continue
                if nb in bound:
                    # 模型自己的进化时间轴、时间轴里生成的特效：跟着模型走，并进模型的主文件
                    if wants(parts, 'model') and rep(mb, b, a) in rows:
                        merges.setdefault((a, mb), []).append(nb)
                        stats['merged'] = stats.get('merged', 0) + 1
                    elif na in rows:
                        stats['excluded'] = stats.get('excluded', 0) + 1
                    continue
                if not wants(parts, categorize(nb)):
                    if na in rows:
                        stats['excluded'] = stats.get('excluded', 0) + 1   # 用户选择不替换这一部分
                    continue
                if na not in rows:
                    stats['no_target'] = stats.get('no_target', 0) + 1     # 原皮肤没有的来源资源，无法替换
                    continue
                plan.append((a, b, nb, na))
                plan_groups.append(grp)
                shared = shared_deps(rows, deps, nb, na, b)
                if shared:
                    # 来源包引用的共享包（网易做的主页插画把特效材质/贴图拆成了十几个小包），
                    # 游戏只按目标资源的依赖清单加载，目标没有的那些要并进来，否则材质丢失、画面出现紫色色块
                    shares.setdefault((a, nb), []).extend(shared)
                    stats['shared'] = stats.get('shared', 0) + len(shared)
            if hb and hb != b:
                for nb in sorted(home_by_id.get(hb, ())):
                    na = rep(nb, hb, a)
                    if na not in rows:
                        stats['no_target'] = stats.get('no_target', 0) + 1
                        continue
                    plan.append((a, hb, nb, na))
                    plan_groups.append(grp)
                    shared = shared_deps(rows, deps, nb, na, hb)
                    if shared:
                        shares.setdefault((a, nb), []).extend(shared)
                        stats['shared'] = stats.get('shared', 0) + len(shared)
        self._plan_groups = plan_groups
        total = len(plan) + 1

        # 先全部读出来（来源和目标都按原始内容）
        cab_maps, srcs = {}, {}

        def add_cabs(a, data):
            if data and data[:7] == b'UnityFS':
                for cab in bundle_cabs(data):
                    cab_maps.setdefault(a, {})[cab] = 'CAB-' + hashlib.md5(f'{cab}>{a}'.encode()).hexdigest()

        for k, (a, b, nb, na) in enumerate(plan):
            _check(cancel)
            if progress:
                progress(0, total, f'读取 {os.path.basename(nb)}')
            data = mem_srcs.get((a, nb))
            if data is None:
                data = self._read_orig(rows[nb])
            srcs[(a, nb)] = data
            add_cabs(a, data)
        # 要并进模型的来源依赖包（改名规则和其它来源包一致，模型里对它们的引用才对得上）
        embeds = {}
        for (a, mb), names in merges.items():
            got = []
            for nb in names:
                data = mem_srcs.get((a, nb))
                if data is None and nb in rows:
                    data = self._read_orig(rows[nb])
                if not data or data[:7] != b'UnityFS':
                    stats['skipped'] = stats.get('skipped', 0) + 1
                    continue
                add_cabs(a, data)
                got.append((nb, data))
            embeds[(a, mb)] = got
        for (a, nb), names in shares.items():
            for dn in names:
                data = mem_srcs.get((a, dn))
                if data is None and dn in rows:
                    data = self._read_orig(rows[dn])
                if data and data[:7] == b'UnityFS':
                    embeds.setdefault((a, nb), []).append((dn, data, True))

        results, todo, futures = {}, [], {}
        video_pool = ThreadPoolExecutor(max_workers=2)    # 视频编码一开始就放到后台线程，和模型包处理全程并行
        try:
            for k, (a, b, nb, na) in enumerate(plan):
                data = srcs.pop((a, nb))
                dst = rows[na]
                if data is None:
                    results[k] = (None, [f'跳过（来源未下载）：{nb}'], {'skipped': 1})
                    continue
                if not self._file_ok(dst):
                    results[k] = (None, [f'跳过（原皮肤这项没下载）：{na}'], {'skipped': 1})
                    continue
                emb = embeds.get((a, nb), [])
                kv = nb.startswith(HOME_PREFAB) and self.home_voice_borrow(a, b, rows)
                b_eff = src_ids.get((a, nb), b)
                key = self._fit_key(a, b_eff, nb, na, dst, data, cab_maps.get(a, {}), [e[1] for e in emb], kv)
                hit = self._cache_get(key)
                if hit is not None:
                    results[k] = hit
                    continue
                args = (k, total, a, b_eff, nb, na, data, dst, cab_maps, emb, progress, cancel, kv)
                if data[:4] == b'CRID':
                    futures[k] = (key, video_pool.submit(self._fit_item, *args))
                else:
                    todo.append((k, key, args))
            item_workers = min(4, max(1, (os.cpu_count() or 2) // 2))
            if len(todo) > 1 and item_workers > 1:
                done_cnt = 0
                with ThreadPoolExecutor(max_workers=item_workers) as item_pool:
                    pending = {item_pool.submit(self._fit_item, *args): (k, key) for k, key, args in todo}
                    for fut in as_completed(pending):
                        _check(cancel)
                        k, key = pending[fut]
                        res = fut.result()
                        results[k] = res
                        self._cache_put(key, res)
                        done_cnt += 1
                        if progress:
                            progress(min(done_cnt, max(0, total - 1)), total, plan[k][3])
            else:
                for k, key, args in todo:
                    _check(cancel)
                    if progress:
                        progress(k, total, plan[k][3])
                    results[k] = self._fit_item(*args)
                    self._cache_put(key, results[k])
            for k, (key, fut) in futures.items():
                if progress:
                    progress(len(plan) - 1, total, '等待视频编码完成…')
                results[k] = fut.result()
                self._cache_put(key, results[k])
        finally:
            video_pool.shutdown(wait=True)
            shutdown_pool()
        return plan, results, total

    # ------------------------------------------------------------ 后台预先计算
    # 用户在界面上选好方案后就开始算（结果进缓存）；点“一键替换”时多半已算完，只剩写文件
    def precompute(self, swaps, on_done=None):
        try:
            swaps = self._norm_swaps(swaps)
        except ValueError:
            return
        if not swaps:
            return
        with self._pre_lock:
            cur = self._pre
            if cur and cur['swaps'] == swaps and cur['thread'].is_alive():
                return
            if cur:
                cur['cancel'].set()
            job = {'swaps': swaps, 'cancel': threading.Event(), 'done': threading.Event(), 'progress': None}
            job['thread'] = threading.Thread(target=self._precompute_run, args=(job, cur, on_done), daemon=True)
            self._pre = job
        job['thread'].start()

    def _precompute_run(self, job, prev, on_done):
        try:
            if prev:
                prev['thread'].join()
            if job['cancel'].is_set():
                return
            # 替换/还原正在进行时先等着；等的过程中被取消就直接退出（不会和持锁的一方互相等）
            while not self._io_lock.acquire(timeout=0.2):
                if job['cancel'].is_set():
                    return
            try:
                if job['cancel'].is_set():
                    return
                t0 = time.time()
                rows = self._rows()
                self._compute(job['swaps'], rows, {}, lambda k, n, t: job.update(progress=(k, n, t)), job['cancel'])
                if on_done:
                    on_done(time.time() - t0, job['swaps'])
            finally:
                self._io_lock.release()
        except Cancelled:
            pass
        except Exception:
            pass
        finally:
            job['done'].set()

    def _wait_precompute(self, swaps, progress=None):
        """替换/还原前：后台正在算同一套方案就等它算完（之后全部命中缓存）；方案不同就让它停下。"""
        with self._pre_lock:
            job = self._pre
        if not job or not job['thread'].is_alive():
            return
        if job['swaps'] != swaps:
            job['cancel'].set()
        while not job['done'].wait(0.3):
            if progress and job['progress'] and not job['cancel'].is_set():
                k, n, t = job['progress']
                progress(k, n, t)
        job['thread'].join()

    def _fit_item(self, k, total, a, b, nb, na, data, dst, cab_maps, emb, progress, cancel=None, keep_voice=False):
        """处理一项资源，返回 (写入的明文 / None, 日志, 统计增量)。"""
        notes, add = [], {}
        try:
            fitted = None
            if data[:7] == b'UnityFS':
                data_a = self._read_orig(dst)
                is_image = nb.startswith(IMAGE_PREFIXES)
                repainted = False
                if data_a and data_a[:7] == b'UnityFS' and is_image and has_textures(data) and has_textures(data_a):
                    # 图片类包：把来源画面写进原皮肤自己的纹理（尺寸/格式/Sprite 区域都不变）
                    try:
                        full = repaint_bundle(data_a, data)
                        fitted = fit_size('bundle', full, dst['l'])
                        if fitted is None and can_resize(data_a, data):
                            # 放不下：降分辨率（Sprite 跟着换算，显示大小不变），比降颜色精度出色块好得多。
                            # 压缩后大小大致跟像素数成正比，按差多少估一个起点
                            packed = min(len(full), len(UnityPy.load(full).file.save(packer='lzma')))
                            s = min(0.95, (dst['l'] / packed) ** 0.5 * 0.97)
                            while fitted is None and s >= 0.35:
                                fitted = fit_size('bundle', repaint_bundle(data_a, data, 0, s), dst['l'])
                                if fitted is not None:
                                    notes.append(f'{short(na)}：分辨率降到 {round(s * 100)}% 以放进原文件（游戏里显示大小不变）')
                                s *= 0.95
                        for bits in (6, 5, 4, 3, 2):
                            if fitted is not None:
                                break
                            fitted = fit_size('bundle', repaint_bundle(data_a, data, bits), dst['l'])
                            if fitted is not None:
                                notes.append(f'{short(na)}：颜色精度降到每通道 {bits} 位以放进原文件')
                        repainted = True
                    except Exception as ex:
                        notes.append(f'重绘失败，改用整包替换：{short(na)}（{ex}）')
                if fitted is None and is_image and not repainted:
                    fitted = fit_size('bundle', rewrite_bundle(data, b, a, cab_maps.get(a, {})), dst['l'])
                elif fitted is None and not is_image:
                    cm = cab_maps.get(a, {})
                    c1 = na.startswith('Sleeve/Materials/') and sleeve1.is_classic(b)
                    tid = re.search(r'sleeve_(\d+)_M$', nb).group(1) if c1 else b
                    out = rewrite_bundle(data, tid, a, cm, keep_voice)
                    if keep_voice:
                        notes.append(f'{short(na)}：原插画没有语音，台词保持来源插画的，游戏会直接加载来源插画的语音包')
                    own = [(e[0], e[1]) for e in emb if len(e) == 2]
                    shared = [(e[0], e[1]) for e in emb if len(e) == 3]
                    if own:
                        # 模型自己的进化时间轴/特效：对象并进模型主文件，引用变成文件内引用
                        out = merge_cabs(out, [rewrite_bundle(d, b, a, cm) for _, d in own])
                        notes.append(f'已把 {"、".join(short(dn) for dn, _ in own)} 并入 {short(na)}')
                    if shared:
                        # 共享依赖包（材质、特效贴图）原样并进来：别的包也在用它们，不改名
                        try:
                            out = merge_cabs(out, [d for _, d in shared])
                            notes.append(f'{short(na)}：来源引用的 {len(shared)} 个共享材质/特效包原皮肤不会加载，已并入')
                        except Exception as ex:
                            notes.append(f'{short(na)}：来源引用的共享材质包合并失败（{ex}），游戏里可能出现紫色色块')
                    if c1:
                        spec = (getattr(self, '_sleeve_fx', None) or {}).get((a, b))
                        c1id = b[len(sleeve1.PREFIX):]
                        if spec:
                            texmap = {n: (wb, self.sleeve1.fx_texture(n) if carrier else None) for n, (wb, carrier) in spec.items()}
                            out = sleeve1.apply_fx(out, a, tid, self.sleeve1.image(b), self.sleeve1.mask(b), self.sleeve1.fx(b), texmap)
                            notes.append(f'{short(na)}：换成一代卡背 {c1id}（带动态效果，特效贴图 {len(spec)} 张）')
                        else:
                            out = sleeve1.paint(out, a, self.sleeve1.image(b), tid)
                            notes.append(f'{short(na)}：画上一代卡背 {c1id} 的图案')
                    fitted = self._fit_bundle(out, dst['l'], na, notes, progress, k, total, cancel)
            elif data[:4] == b'AKPK':
                data_a = self._read_orig(dst)
                out, s = rewrite_pck(data, nb, na, b, a, data_a)
                msg = f'语音/音效 {short(na)}：事件 {s["events"]}，识别 {s["mapped"]}'
                # 游戏会核对语音包的哈希：必须放进原文件大小（末尾留 8 字节伪造校验值），放不下就保留原皮肤的语音，
                # 否则整个包被游戏弃用，连原来的台词都没声音
                room = pck_room(dst['l'])
                if room is not None and len(out) > room:
                    # 比原文件大：把来源的 Vorbis 语音解码，降采样率重编成 ADPCM 放进去（音质略降，一句不删）
                    # （2026-12-01 用户：「可以稍微压一点音质，一定要让语音替换成功」）
                    small = None
                    try:
                        from . import wwvorbis
                        if wwvorbis.available():
                            small = classic.shrink_voice_pck(out, room)
                    except Exception as ex:
                        print(f'[语音] {na} 重编失败：{ex!r}', flush=True)
                    if small:
                        out, rate = small
                        msg += f'；比原文件大，已重编成 ADPCM {rate} Hz 放进原文件（音质略降，台词一句不少）'
                if room is None:
                    fitted, why = None, '这个语音包的长度没法让游戏的校验通过'
                elif len(out) > room:
                    fitted, why = None, '比原文件大，压到最低音质也放不下'
                else:
                    fitted, why = forge_pck(out + b'\x00' * (dst['l'] - len(out)), len(out), dst)
                if fitted is None:
                    add['kept_voice'] = 1
                    msg += f'；{why}，游戏会拒绝改过的包，这一项保留原皮肤的语音'
                notes.append(msg)
                if fitted is None:
                    return None, notes, add
            elif data[:4] == b'CRID':
                # CRI 视频：小了用 USM 自带的填充补齐，大了重新编码成 VP9，都精确等于原文件大小
                cb = (lambda m: progress(k, total, f'{short(na)}：{m}')) if progress else None
                fitted, note = usm.fit(data, dst['l'], cb, cancel)
                if note:
                    notes.append(f'视频 {short(na)}：{note}')
            else:
                fitted = fit_size('raw', data, dst['l'])
        except Cancelled:
            raise
        except Exception as ex:
            return None, notes + [f'失败：{nb}：{ex}'], {'failed': 1}
        if fitted is None:
            return None, notes + [f'跳过（来源比原文件大，放不下）：{short(na)}'], {'too_big': 1}
        return fitted, notes, add

    # ------------------------------------------------------------ 结果缓存
    # 同样的输入（来源文件、目标位置、改名映射、嵌入包、算法版本）得到同样的输出：
    # 再次点“一键替换”、换回之前的方案、启动时自动重新替换，都直接用缓存，不再重新编码
    def _fit_key(self, a, b, nb, na, dst, data, cab_map, emb, keep_voice=False):
        h = hashlib.sha1()
        for part in (FIT_CACHE_VER, a, b, nb, na, dst['h'], dst['l'], sorted(cab_map.items())):
            h.update(repr(part).encode('utf-8') + b'\0')
        if sleeve1.is_classic(b) and self.sleeve1:
            h.update((self.sleeve1.ident + sleeve1.VER).encode('utf-8') + b'\0')
        if keep_voice:
            h.update(b'keep_voice\0')
        h.update(hashlib.sha1(data).digest())
        for e in emb:
            h.update(hashlib.sha1(e).digest())
        return h.hexdigest()

    def _cache_get(self, key):
        p = os.path.join(self.cache_dir, key)
        try:
            with open(p + '.json', encoding='utf-8') as fp:
                meta = json.load(fp)
            with open(p + '.bin', 'rb') as fp:
                data = fp.read()
            if sha1(data) != meta['sha1']:
                return None
            now = time.time()
            os.utime(p + '.bin', (now, now))
            return data, meta['notes'], meta['add']
        except Exception:
            return None

    def _cache_put(self, key, result):
        fitted, notes, add = result
        if fitted is None:
            return
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            p = os.path.join(self.cache_dir, key)
            with open(p + '.bin.tmp', 'wb') as fp:
                fp.write(fitted)
            os.replace(p + '.bin.tmp', p + '.bin')
            with open(p + '.json', 'w', encoding='utf-8') as fp:
                json.dump({'sha1': sha1(fitted), 'notes': notes, 'add': add}, fp, ensure_ascii=False)
        except OSError:
            pass

    def _cache_prune(self, limit=FIT_CACHE_LIMIT):
        try:
            items = []
            for f in os.listdir(self.cache_dir):
                if f.endswith('.bin'):
                    st = os.stat(os.path.join(self.cache_dir, f))
                    items.append((st.st_mtime, st.st_size, f[:-4]))
            total = sum(x[1] for x in items)
            for _, size, key in sorted(items):
                if total <= limit:
                    break
                for ext in ('.bin', '.json'):
                    try:
                        os.remove(os.path.join(self.cache_dir, key + ext))
                    except OSError:
                        pass
                total -= size
        except OSError:
            pass

    # ------------------------------------------------------------ 初代（怀旧服）主战者
    @staticmethod
    def classic_plain(c):
        """普通皮肤：没有豪华进化/专属边框，模型也没有自带的进化演出（时间轴、特效）。"""
        return c['skinType'] in (0, 3) and not c['hasEvolve']

    def classic_targets(self, rows=None):
        """能放一代主战者的二代皮肤：模型已下载的全部皮肤。
        特殊皮肤会先借一个普通皮肤的模型当底子，进化按普通皮肤的通用效果（见 _classic_donor_swaps）。"""
        return [c['id'] for c in self.catalogue() if c['downloaded']]

    # 借底子时换的部分：模型（去掉原模型自带的进化时间轴/特效）+ 进化演出（主数据改成普通类型）
    CLASSIC_DONOR_PARTS = ('evolve', 'model')

    def _classic_donor_swaps(self, skip_targets=()):
        """一代主战者的目标是特殊皮肤（豪华进化、专属边框、模型自带进化演出）时，内部加一条换皮：
        目标 ← 同职业编号最小的普通皮肤（只换模型和进化演出）。这样目标的模型包里不再有专属的进化时间轴和特效，
        主数据里也变成普通类型，进化和超进化都是通用效果；一代骨骼再写进这个借来的模型包。返回 [(A, 底子, 部分)]。"""
        pairs = self._classic_pairs(skip_targets)
        if not pairs:
            return []
        cat = {c['id']: c for c in self.catalogue()}
        plain = [c for c in cat.values() if self.classic_plain(c) and c['downloaded']]
        out = []
        for a, _ in pairs:
            c = cat.get(a)
            if not c or self.classic_plain(c):
                continue
            same = [p for p in plain if p['cls'] == c['cls']] or plain
            if same:
                d = min(same, key=lambda p: int(p['id']))
                out.append((a, d['id'], self.CLASSIC_DONOR_PARTS))
        return out

    def _classic_pairs(self, skip_targets=()):
        pk = self.classic_pack
        if not pk:
            return []
        out, seen = [], set(skip_targets)
        for a, cid in self.classic or []:
            a, cid = str(a), str(cid)
            if a in seen or cid in classic.EXCLUDED_IDS or cid not in pk.leaders:
                continue
            seen.add(a)
            out.append((a, cid))
        return out

    def _classic_frame_slots(self, rows, skip_targets=(), swaps=None):
        """一代主战者的重绘边框（data/classic_frames.zip：战斗边框、遮罩、进化点/超进化点框）放进哪个二代边框槽位 {A: 边框ID}。

        只用目标皮肤**自己的**专属边框槽位：目标本身有专属边框（SkinType 1/2）、边框 ID 就是它自己，
        而且没有别的皮肤指向这套边框 → 直接把它自己的边框图换成一代的，不影响任何别的皮肤。
        普通皮肤（共用默认边框 100000）和边框借自别的皮肤的不换：
        2026-12-03 以前给普通皮肤借用别的皮肤的边框槽位，游戏还拿这个 ID 拼入场立绘的资源名，
        同一个槽位被几个主战者共用时立绘会串（用户反馈「被串到别的主战者了」），所以不再借。
        2026-12-04 用户：「工具内置了一代主战者的边框文件，把它加入一代主战者的替换里面」。"""
        if not self.classic_frames or not classic._classic_frames_zip():
            return {}
        pairs = self._classic_pairs(skip_targets)
        if not pairs:
            return {}
        ok_targets = self.classic_frame_targets(rows)
        # 普通换皮里把它当来源、并且会用到来源边框的（选了战斗界面/进化，或整套）：那个皮肤会在主数据里指向这套边框，
        # 也会显示一代边框 → 这种目标不换边框，保证不串
        borrowed = set()
        for item in (swaps if swaps is not None else (getattr(self, 'plan', None) or [])):
            if isinstance(item, dict):
                x, y, parts = str(item.get('target', '')), str(item.get('source', '')), item.get('parts')
            else:
                x, y, parts = str(item[0]), str(item[1]), item[2]
            if x != y and (parts is None or any(wants(parts, k) for k in FRAME_PARTS + ('evolve',))):
                borrowed.add(y)
        return {a: str(a) for a, _cid in pairs if str(a) in ok_targets and str(a) not in borrowed
                and str(a) not in self.classic_noframe}

    def applied_noframe(self):
        """已经替换进游戏的「不要边框」的目标皮肤。旧版状态只有全局开关 classic_frames：关着就是当时各组都不要。"""
        st = self.state
        if 'classic_noframe' in st:
            return sorted(str(x) for x in st.get('classic_noframe') or [])
        if st.get('classic_frames', True) is False:
            return sorted({str(x[0]) for x in st.get('classic') or []})
        return []

    def classic_noframe_effective(self, pairs=None):
        """方案里选了「不要边框」的目标皮肤（排好序，只算方案里有的），存进状态、判断要不要重新替换用。"""
        pairs = self.classic if pairs is None else pairs
        return sorted({str(x[0]) for x in (pairs or []) if str(x[0]) in self.classic_noframe})

    def classic_evo1_ids(self, pairs=None):
        """进化时卡牌放左上角（游戏代码补丁 hotfix.evo）的目标皮肤编号：方案里打开了「一代进化动画」的一代主战者（默认关闭）。国际服没有这个补丁。"""
        if self.is_intl():
            return []
        pairs = self.classic if pairs is None else pairs
        out = set()
        for x in pairs or []:
            a = str(x[0])
            if a in self.classic_evo1 and a.isdigit():
                out.add(int(a))
        return sorted(out)

    def evo1_ids(self, swaps=(), pairs=None):
        """进化卡牌放左上角的全部皮肤编号：一代主战者（classic_evo1_ids）+ 二代换皮里打开了「一代进化动画」的目标皮肤。
        swaps 是 [(A, B, ...)] 或状态里的记录 [[A, B, ...]]；国际服没有这个补丁。"""
        out = set(self.classic_evo1_ids(pairs))
        if not self.is_intl():
            for s in swaps or []:
                a, parts = str(s[0]), (s[2] if len(s) > 2 else None)
                if parts is not None and set(parts) <= {'home', *SLEEVE_PARTS}:
                    continue                      # 主页插画、卡背也走换皮列表，编号不是主战者
                if a in self.swap_evo1 and a.isdigit():
                    out.add(int(a))
        return sorted(out)

    def applied_evo1(self):
        """已经替换进游戏的「进化卡牌放左上角」名单；旧版状态没有这项时返回 None。"""
        st = self.state
        if 'classic_evo1' not in st:
            return None
        return sorted(int(x) for x in st.get('classic_evo1') or [])

    def classic_frame_targets(self, rows=None):
        """能挂一代重绘边框的二代皮肤：有专属边框（SkinType 1/2）、边框 ID 就是自己（BaseSkinId 为 0 或等于自己）、
        没有别的皮肤指向这套边框，并且边框、遮罩、进化点框都已下载。换的只是它自己的边框，不会串到别的皮肤。"""
        if not classic._classic_frames_zip():
            return set()
        rows = rows or self._rows()
        lsm = self._lsm()

        def slot_ok(fid):
            need = (rows.get(f'UI/LeaderSkinFrame/utx_base_btl_leader_{fid}'),
                    rows.get(f'Battle/Textures/LeaderSkin/Mask/utx_encampment_mask_{fid}'),
                    rows.get(f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_active'))
            return all(r is not None and self._file_ok(r) for r in need)
        users = {}                                  # 边框 ID → 用这套边框的皮肤
        for sid, r in lsm.items():
            if is_special(r):
                users.setdefault(str(r[9] or sid), set()).add(str(sid))
        out = set()
        for sid, r in lsm.items():
            sid = str(sid)
            if is_special(r) and str(r[9] or sid) == sid and users.get(sid, set()) <= {sid} and slot_ok(sid):
                out.add(sid)
        return out

    def _classic_files(self, rows, skip_targets, files, stats, report, progress=None, total=1,
                       donor_models=None, frame_slots=None, frame_groups=None):
        """生成一代主战者要写进各目标皮肤的文件，放进 files（{哈希: (资源名, 加密后的内容)}）。返回实际做了的 [(A, 一代 ID)]。
        donor_models：特殊皮肤借来的模型包 {A: (底子 ID, 明文)}，战斗模型写在它上面（见 _classic_donor_swaps）。"""
        pk = self.classic_pack
        donor_models = donor_models or {}
        frame_slots = frame_slots or {}
        lsm = self._lsm()
        # 借用 Type=2 边框槽位时，顺便把通用普通战损背景图（100000_bg）拷过去以免露出原槽位联动背景
        bg100k = None
        bg100k_row = rows.get('UI/BattleLeaderSkinBG/utx_base_btl_leader_100000_bg')
        if bg100k_row is not None and self._file_ok(bg100k_row):
            try:
                import UnityPy
                raw_bg = self._read_orig(bg100k_row)
                if raw_bg:
                    env_bg = UnityPy.load(raw_bg)
                    for ob in env_bg.objects:
                        if ob.type.name == 'Texture2D':
                            bg100k = ob.read().image.convert('RGBA')
                            break
            except Exception:
                bg100k = None
        done = []
        for a, cid in self._classic_pairs(skip_targets):
            L = pk.leaders[cid]
            head = (L.get('frame') or {}).get('head')
            nm = classic.leader_name(L)
            names = sorted(n for n in rows if is_skin_asset(n, a))
            fid = frame_slots.get(a)
            if fid:
                extra = []
                for fn in (f'UI/LeaderSkinFrame/utx_base_btl_leader_{fid}',
                           f'UI/LeaderSkinFrame/utx_base_btl_leader_{fid}_nm',
                           f'Battle/Textures/LeaderSkin/Mask/utx_encampment_mask_{fid}',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_active',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_active_nm',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_disable',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_disable_nm',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_super_active',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_super_active_nm',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_super_disable',
                           f'UI/LeaderSkinFrame/utx_base_btl_evo_frame_{fid}_super_disable_nm'):
                    if fn in rows and fn not in names:
                        extra.append(fn)
                if fid:
                    # 借来的边框槽位 ID，游戏也拿它拼「对战开场/入场立绘」资源名（vs_<ID>_left），
                    # 不一起替换的话，玩家看到的会是该槽位原主战者的立绘（2026-12-03 用户：「被串到别的主战者了」）
                    for fn in (f'Prefabs/LeaderSkin/vs_{fid}',
                               f'Battle/Textures/LeaderSkinVs/vs_{fid}_left',
                               f'Battle/Textures/LeaderSkinVsLow/vs_{fid}_left_low',
                               f'UI/LeaderSkinHologram/utx_base_leaderskin_thumbnail_{fid}',
                               f'UI/LeaderSkinThumbnail/utx_base_leaderskin_thumbnail_{fid}'):
                        if fn in rows and fn not in names:
                            extra.append(fn)
                if fid != '100000' and not is_special(lsm.get(a)) and bg100k is not None:
                    bgn = f'UI/BattleLeaderSkinBG/utx_base_btl_leader_{fid}_bg'
                    if bgn in rows and bgn not in names:
                        extra.append(bgn)
                names = names + extra
            wrote = 0
            yielded = (getattr(self, '_classic_yield', None) or {}).get(a)
            if yielded:
                lab = {k: v for k, v, _ in CATEGORIES}
                report.append(f'一代 {nm}：{"、".join(lab.get(k, k) for k in sorted(yielded))}用普通换皮里设的来源皮肤，一代不替换这几部分')
            for na in names:
                dst = rows[na]
                kind = None
                mk_override = None
                if na == f'Prefabs/LeaderSkin/class_{a}':
                    kind = 'class'
                elif na == f'Prefabs/LeaderSkin/vs_{a}' or (fid and na == f'Prefabs/LeaderSkin/vs_{fid}'):
                    kind = 'vs'
                elif re.search(rf'/dx_btl_{a}\.pck$', na):
                    kind = 'voice'
                elif fid and na == f'UI/BattleLeaderSkinBG/utx_base_btl_leader_{fid}_bg' and bg100k is not None:
                    kind = 'image'
                    mk_override = lambda tex, w, h, _bg=bg100k: _bg.resize((w, h))
                elif fid and na.startswith(('UI/LeaderSkinFrame/', 'Battle/Textures/LeaderSkin/Mask/')):
                    mk_f = classic.frame_image_for(na, cid)
                    if mk_f:
                        kind = 'image'
                        mk_override = mk_f
                elif na.startswith(IMAGE_PREFIXES) and classic.image_for(na, L, pk):
                    kind = 'image'
                if not kind:
                    continue
                if categorize(na) in (getattr(self, '_classic_yield', None) or {}).get(a, ()):
                    continue                     # 这部分用户另外设了普通换皮（比如开战立绘用二代原生的）
                if not self._file_ok(dst):
                    report.append(f'一代 {nm}：{short(na)} 没下载，跳过')
                    stats['skipped'] = stats.get('skipped', 0) + 1
                    continue
                if progress:
                    progress(total - 1, total, f'一代主战者 {nm} → {self._skin_label(a)}：{short(na)}')
                donor, base = '', None
                if kind == 'class' and a in donor_models:
                    donor, base = donor_models[a]
                    if base is None:
                        report.append(f'一代 {nm}：借普通皮肤 {self._skin_label(donor)} 的模型失败，改用原模型（进化时可能还有原皮肤的专属演出）')
                        donor = ''
                key = hashlib.sha1('\0'.join([FIT_CACHE_VER, 'classic', classic.ALGO_VER, pk.ident, cid, a, na,
                                              dst['h'], str(dst['l']), donor, sha1(base) if base else '']).encode()).hexdigest()
                hit = self._cache_get(key)
                if hit is None:
                    # 读一代数据包偶尔会读坏（2026-11-30 用户替换时模型/语音报解压错误、图片全部生成失败，事后重读又正常）：
                    # 失败或图片没生成出来时，重新打开数据包再试一次；还失败就把完整报错写进日志
                    for attempt in (0, 1):
                        notes = []
                        try:
                            data_a = base if base else self._read_orig(dst)
                            if data_a is None:
                                raise RuntimeError('读不到原文件')
                            if kind in ('class', 'vs'):
                                out = classic.rewrite_spine_bundle(data_a, kind, L, pk, head, budget=dst['l'])
                                fitted = self._fit_bundle(out, dst['l'], na, notes, None, 0, 1)
                            elif kind == 'image':
                                # 放不进原文件时逐级退让：先降分辨率（显示大小不变），再降颜色精度
                                fitted, img_fail = None, False
                                mk = mk_override or classic.image_for(na, L, pk)
                                for sc, bits in ((1, 0), (0.95, 0), (0.9, 0), (0.85, 0), (0.8, 0), (0.7, 0), (0.6, 0), (0.5, 0),
                                                 (1, 6), (1, 5), (1, 4), (0.7, 4), (0.5, 3),
                                                 # 原文件特别小的（如 1603 的对战记录小头像 16 KB）再往下降
                                                 (0.4, 3), (0.3, 3), (0.25, 2)):
                                    out = classic.paint_bundle(data_a, mk, bits, sc)
                                    if out is None:
                                        img_fail = True          # 图片没画出来（不是放不下）
                                        break
                                    fitted = fit_size('bundle', out, dst['l'])
                                    if fitted is not None:
                                        if sc < 1 or bits:
                                            notes.append(f'{short(na)}：' + '、'.join(
                                                ([f'分辨率降到 {round(sc * 100)}%（显示大小不变）'] if sc < 1 else [])
                                                + ([f'颜色精度降到每通道 {bits} 位'] if bits else [])) + '，以放进原文件')
                                        break
                            else:
                                # 必须放进原文件大小（游戏按索引里登记的大小读，变大的语音包整包无声）；放不下保留原语音
                                # 末尾留 8 字节伪造校验值（游戏会核对语音包的哈希）
                                room = pck_room(dst['l'])
                                out = classic.rewrite_voice_pck(data_a, a, L, pk, log=notes.append, limit=room) if room else None
                                if room is None:
                                    notes.append('语音：这个皮肤的语音包长度没法让游戏的校验通过，保留了二代原语音')
                                fitted = fit_size('pck', out, dst['l']) if out else None
                                if fitted is not None:
                                    fitted, why = forge_pck(fitted, len(out), dst)
                                    if fitted is None:
                                        notes.append(f'语音：{why}，保留了二代原语音')
                            # 语音放不下时 rewrite_voice_pck 已写明原因（保留原语音），不再算“放不进原文件”
                            hit = (fitted, notes, {'kept': 1} if kind == 'voice' and fitted is None else {})
                            if attempt == 0 and kind == 'image' and fitted is None and img_fail:
                                raise RuntimeError('图片没有生成出来')
                            break
                        except Exception as ex:
                            import traceback
                            print(f'[一代主战者] {na} 第 {attempt + 1} 次生成失败：\n' + traceback.format_exc(), flush=True)
                            hit = (None, notes + [f'失败：{na}：{ex}'], {'failed': 1})
                            if attempt == 0:
                                try:
                                    pk = self.classic_pack = classic.Pack(pk.path)      # 换一个新的文件句柄重读
                                    L = pk.leaders[cid]
                                except Exception:
                                    break
                    self._cache_put(key, hit)
                fitted, notes, add = hit
                report.extend(f'一代 {nm}：{x}' for x in notes)
                for k2, v in add.items():
                    stats[k2] = stats.get(k2, 0) + v
                if fitted is None:
                    if not add:
                        report.append(f'一代 {nm}：{short(na)} 放不进原文件，跳过')
                        stats['too_big'] = stats.get('too_big', 0) + 1
                    continue
                files[dst['h']] = (na, xor_file(fitted, dst['e']))
                if frame_groups is not None and not is_skin_asset(na, a):
                    frame_groups[dst['h']] = f'skin:{a}'
                wrote += 1
            if wrote:
                done.append((a, cid))
                report.append(f'一代主战者：{nm} 已放进 {self._skin_label(a)}（{wrote} 个资源）')
        return done

    def _skin_label(self, sid):
        # 优先用皮肤列表里的中文名：主数据 LeaderSkinMaster 的名字列国服是日文（歪原火織），国际服是序号（3）
        try:
            c = next((x for x in self.catalogue() if str(x.get('id')) == str(sid)), None)
            if c and c.get('name'):
                return f'{c["name"]}({sid})'
        except Exception:
            pass
        try:
            lsm = self._lsm()
            r = lsm.get(str(sid))
            return f'{r[2]}({sid})' if r else str(sid)
        except Exception:
            return str(sid)

    # 二代台词标签 → 一代表情编号
    CLASSIC_LABELS = {'hello': 1, 'thanks': 2, 'sorry': 3, 'good': 4, 'shock': 5, 'think': 6, 'excite': 8,
                      'lose1': 15, 'lose2': 16, 'extra1': 17, 'extra2': 18, 'extra3': 19}

    def _classic_labels(self, d, classic_done):
        """名字（LSPT_N）和对战台词字幕（ET_*）换成一代的；一代没有文本的台词留空。返回改了几条。"""
        pk = self.classic_pack
        if not pk or not classic_done:
            return 0
        n = 0

        def put(key, text):
            nonlocal n
            if key in d:
                r = list(d[key])
                if r[1] != text:
                    r[1] = text
                    d[key] = r
                    n += 1
        for a, cid in classic_done:
            L = pk.leaders.get(str(cid))
            if not L:
                continue
            nm = L.get('name') or {}
            put(f'LSPT_N{a}', classic.leader_name(L))
            put(f'LSPT_N{a}_ENG', nm.get('eng') or nm.get('jpn') or classic.leader_name(L))
            put(f'LSPT_C{a}', '——')
            txt = L.get('text') or {}
            for lab, eid in self.CLASSIC_LABELS.items():
                t = txt.get(str(eid)) or {}
                put(f'ET_{lab}_{a}', t.get('chs') or t.get('cht') or t.get('jpn') or '')
                put(f'ET_{lab}_{a}_ENG', t.get('eng') or t.get('jpn') or '')
        return n

    # 乐园（3D 小人）可替换的部位槽位：槽位键、界面标签、对应的 master 表
    AVATAR_SLOTS = (
        ('head', '发型', 'AvatarPartsHead'),
        ('tops', '上衣', 'AvatarPartsTops'),
        ('bottoms', '下装', 'AvatarPartsBottoms'),
        ('shoes', '鞋子', 'AvatarPartsShoes'),
        ('costume', '套装', 'AvatarPartsCostume'),
        ('socks', '袜子', 'AvatarPartsSocks'),
        ('glasses', '眼镜', 'AvatarPartsGlasses'),
    )

    # 变身套装（AvatarPartsCostume）每行：[0]套装 ID [1]模型名 [2]默认配色 [3]可选配色 [4][语音, 动作组]
    # [5]图标 [6]性别骨架（1 男 2 女） [7]体型（1 S 2 M 3 L） [8]排序 [9]其它。
    # 「A 显示成 B」：A 这一行除了自己的 ID、图标、排序，其余都换成 B 的——只换模型名的话，A 的配色序号在 B 里
    # 可能没有（芙莉莲系列只有 1 种配色），男女骨架、体型也对不上，会加载失败或动作错乱。
    COSTUME_COPY = (1, 2, 3, 4, 6, 7)

    def _costume_rows(self, mm):
        return [r for r in mm.table('AvatarPartsCostume') if len(r) > 7 and isinstance(r[1], str)]

    def _costume_key(self, rows, v):
        """配置里的套装：套装 ID（新）或模型名（旧版配置）→ 套装 ID。"""
        v = str(v)
        for r in rows:
            if str(r[0]) == v or r[1] == v:
                return str(r[0])
        return None

    def _rewrite_costumes(self, mm):
        if 'AvatarPartsCostume' not in mm.header:
            return 0
        rows = self._costume_rows(mm)
        orig = {str(r[0]): list(r) for r in rows}
        want = {}
        for slot, src, dst in self.avatar or []:
            if str(slot) != 'costume':
                continue
            a, b = self._costume_key(rows, src), self._costume_key(rows, dst)
            if a and b and a != b:
                want[a] = b
                na, nb = (len(orig[k][3]) if isinstance(orig[k][3], list) else 1 for k in (a, b))
                if nb < na:
                    # 游戏按「模型名 + 正在穿的配色编号」找贴图包（p2_<模型>_00N_packages）。要显示成的套装配色少，
                    # 穿着第 nb+1 种以后的配色就找不到贴图，小人全白（2026-12-04 用户：c_zoe01 5 色 → c_fr01 1 色）。
                    self.log(f'乐园小人：{orig[a][1]} 有 {na} 种配色，换成的 {orig[b][1]} 只有 {nb} 种。'
                             f'游戏里穿的如果是第 {nb + 1} 种及以后的配色，小人会因为找不到贴图显示成全白——'
                             f'请在乐园的衣柜里把这套的配色换成前 {nb} 种')     # core 的 log 只收一个参数
        if not want:
            return 0
        out, n = [], 0
        for r in mm.table('AvatarPartsCostume'):
            b = want.get(str(r[0])) if r else None
            if b:
                nr = list(r)
                for i in self.COSTUME_COPY:
                    nr[i] = orig[b][i]
                out.append(nr)
                n += 1
            else:
                out.append(r)
        mm.set_table('AvatarPartsCostume', out)
        return n

    def avatar_costumes(self):
        """乐园小人的全部变身套装：[{id, model, name, hidden, colors}]，名字取游戏内文字（MetaverseItemNameText_<ID>）。"""
        rows_idx = self._rows()
        mm = self._master(rows_idx)
        if not mm or 'AvatarPartsCostume' not in mm.header:
            return []
        lab, _ = self._labels(rows_idx)
        pm = {r[0]: r for r in mm.table('AvatarPartsMaster')} if 'AvatarPartsMaster' in mm.header else {}
        out = []
        for r in self._costume_rows(mm):
            key = (pm.get(r[0]) or [None, None, f'MetaverseItemNameText_{r[0]}'])[2]
            name = str(lab.get(key) or lab.get(f'MetaverseItemNameText_{r[0]}') or '').strip()
            hidden = not name
            out.append({'id': str(r[0]), 'model': r[1], 'name': name or f'未上架套装（{r[1]}）', 'hidden': hidden,
                        'colors': len(r[3]) if isinstance(r[3], list) else 1})
        out.sort(key=lambda x: (x['hidden'], int(x['id'])))
        return out

    def _rewrite_master(self, mdata, swaps, classic_done=(), donors=(), frame_slots=None):
        mm = MasterMemory(mdata)
        lab = mm.table('MasterTextLabel')
        d = {r[0]: r for r in lab}
        n = self._classic_labels(d, classic_done)
        rows_idx = self._rows()
        lsm_raw = mm.table('LeaderSkinMaster')
        by_lsm = {str(r[0]): r for r in lsm_raw}
        him_ids = ({str(r[0]) for r in mm.table('HomeIllustrationMaster')}
                   if 'HomeIllustrationMaster' in mm.header else set())

        def home_src(b, parts):
            if parts == ('home',):
                return b
            return self._home_source(rows_idx, b, by_lsm, him_ids) or b

        for a, b, parts in swaps:
            if parts == SLEEVE_PARTS or str(b).startswith(thirdmod.MOD_PREFIX):
                continue
            want_sub, want_home = wants(parts, 'subtitle'), wants(parts, 'home')
            if not want_sub and not want_home:
                continue
            if want_sub:
                pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(b)))
                for key, r in list(d.items()):
                    if pat.match(key) and not key.startswith(HOME_LABEL):
                        ka = rep(key, b, a)
                        if ka not in d:
                            continue
                        nr = list(d[ka])
                        nr[1] = r[1]
                        d[ka] = nr
                        n += 1
            if want_home:
                hb = home_src(b, parts)
                hpat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(hb)))
                for key, r in list(d.items()):
                    if hpat.match(key) and key.startswith(HOME_LABEL):
                        ka = rep(key, hb, a)
                        if ka not in d:
                            continue
                        nr = list(d[ka])
                        nr[1] = r[1]
                        d[ka] = nr
                        n += 1
        # 卡牌改名：游戏显示卡名读的是 MasterTextLabel['CN_<基础卡ID>']（同一基础卡的普通/闪/异画共用）
        for cid, new_name in (self.names or {}).items():
            key = f'CN_{cid}'
            if key in d and str(d[key][1]) != str(new_name):
                nr = list(d[key])
                nr[1] = str(new_name)
                d[key] = nr
                n += 1
        if n:
            newlab = [d[k] for k in sorted(d, key=lambda s: s.encode('utf-16-be'))]
            mm.set_table('MasterTextLabel', newlab, high=True)

        # 暗金卡框：只给「官方有暗金框版本」的卡把 FrameId 改成 101，其它卡保持默认银色框
        # 国际服没有战场卡框的修复补丁（GameAssembly.dll 里还没找到对应代码），开了会让战场上所有没装备风格的卡都变暗金，
        # 所以国际服先不生效（界面上灰掉并说明）
        n_gold = darkframe.apply_to_master(mm) if self.frame_gold and not self.is_intl() else 0
        if self.frame_gold and self.is_intl():
            self.log('暗金卡框：国际服暂不支持（缺少战场卡框修复，开了会让战场上所有卡都变暗金），这次没有生效')
        # 乐园小人：把装扮部件的模型名换成另一个已有模型（骨架/动作共用 p1，换名即可）
        n_av = 0
        if self.avatar:
            tabs = {s[0]: s[2] for s in self.AVATAR_SLOTS}
            n_av += self._rewrite_costumes(mm)
            for slot, src, dst in self.avatar:
                if str(slot) == 'costume':
                    continue                      # 变身套装按整行换，见 _rewrite_costumes
                tname = tabs.get(str(slot))
                if not tname or tname not in mm.header or not src or src == dst:
                    continue
                hit = 0
                out = []
                for r in mm.table(tname):
                    if len(r) > 1 and isinstance(r[1], str) and r[1] == str(src):
                        nr = list(r)
                        nr[1] = str(dst)
                        out.append(nr)
                        hit += 1
                    else:
                        out.append(r)
                if hit:
                    mm.set_table(tname, out)
                    n_av += hit
        self._avatar_rows = n_av
        self._gold_rows = n_gold

        # LeaderSkinMaster：[0]=ID [6]=SkinType [9]=BaseSkinId（进化特效/音效/战斗边框/进化点框按它加载）
        lsm = mm.table('LeaderSkinMaster')
        by = {str(r[0]): r for r in lsm}
        n_evo = 0
        donor_set = {(str(a), str(b)) for a, b, _ in donors}
        frame_slots = frame_slots or {}
        yield_map = getattr(self, '_classic_yield', None) or {}
        user_framed = {str(a) for a, b, parts in swaps
                       if (str(a), str(b)) not in donor_set and not str(b).startswith(thirdmod.MOD_PREFIX)
                       and any(wants(parts, k) for k in FRAME_PARTS + ('evolve',))}
        for a, b, parts in swaps:
            if str(b).startswith(thirdmod.MOD_PREFIX):
                continue
            ra = by.get(a)
            if (a, b) in donor_set:
                # 一代主战者借普通皮肤的模型当底子：进化用通用效果（不能用 Type=1 的豪华演出），
                # 仅当挂了一代重绘边框时设为 FRAME_TYPE_ONLY=2 并指向边框槽位。
                fid = frame_slots.get(str(a))
                if fid and fid != '100000' and str(a) not in user_framed and 'battle_ui' not in yield_map.get(str(a), ()):
                    want = (FRAME_TYPE_ONLY, int(fid) if str(fid) != str(a) else 0) if ra and len(ra) >= 10 else None
                else:
                    want = (0, 0) if ra and len(ra) >= 10 else None
            else:
                want = frame_target(ra, by.get(b), parts)
            if want and (ra[6], ra[9]) != want:
                ra[6], ra[9] = want
                n_evo += 1
        # 普通二代皮肤挂上一代主战者时：通过 Type=2 指向分到的边框槽位，互不冲突
        for a, _ in classic_done:
            sa = str(a)
            if sa in user_framed or 'battle_ui' in yield_map.get(sa, ()):
                continue
            ra = by.get(sa)
            fid = frame_slots.get(sa)
            if ra and len(ra) >= 10 and fid and fid != '100000' and not is_special(ra):
                want = (FRAME_TYPE_ONLY, int(fid))
                if (ra[6], ra[9]) != want:
                    ra[6], ra[9] = want
                    n_evo += 1
        if n_evo:
            mm.set_table('LeaderSkinMaster', lsm, high=True)

        # 各界面里立绘的摆放参数（位置/旋转/缩放）按皮肤单独配置：让原皮肤跟来源保持一致
        n_tf = 0
        for table, (mode, part) in TRANSFORM_TABLES.items():
            if table not in mm.header:
                continue
            rows = mm.table(table)
            by = {str(r[0]): r for r in rows}
            changed = False
            for a, b, parts in swaps:
                if parts == SLEEVE_PARTS or str(b).startswith(thirdmod.MOD_PREFIX) or not wants(parts, part):
                    continue                  # 摆放参数跟着对应的立绘走：不换那张图就保持原样
                sb = home_src(b, parts) if part == 'home' else b
                rb = by.get(sb)
                if rb is not None:
                    new = list(rb)
                    new[0] = int(a)
                    if by.get(a) != new:
                        by[a] = new
                        changed = True
                elif a in by and mode == 'mirror':
                    del by[a]                 # 来源用默认摆放 → 原皮肤也用默认
                    changed = True
            if changed:
                mm.set_table(table, sorted(by.values(), key=lambda r: r[0]), high=True)
                n_tf += 1
        # 优先级：动态异画 > 卡牌风格 > 卡面互换（后两步把卡指向别的资源行，互换改的是这张卡自己的资源行）
        n_face = self._rewrite_card_faces(mm)
        n_style = self._rewrite_card_styles(mm)     # 先换风格，同一张卡也选了动态异画时以异画为准
        n_card = self._rewrite_cards(mm)
        n_hv = self._rewrite_home_voice(mm, swaps)
        if not n and not n_evo and not n_tf and not n_card and not n_style and not n_face and not n_hv and not n_gold:
            return mdata, 0, 0
        return mm.build(), n, n_evo + n_tf + n_card + n_style + n_face + n_hv + n_gold

    # ------------------------------------------------------------ 主页插画语音
    # 游戏按“装备的插画 ID”加载语音包 dx_home_{ID}，台词名则来自插画 Spine 里的事件。
    # 职业默认、活动等插画本身没有语音包，资源索引又不能新增文件，所以换成带语音的插画时：
    # 插画里的台词名保持来源的，主数据 StarterCardIdMapper 加一行“原插画 → 来源插画”，
    # 配合 hotfix.py 的补丁让游戏按映射后的 ID 加载语音包，就会直接用来源插画自己的语音包和台词文本。
    def _home_banks(self, rows):
        c = getattr(self, '_home_banks_cache', None)
        if c and c[0] is rows:
            return c[1]
        ids = {m.group(1) for m in map(HOME_BANK.match, rows) if m}
        self._home_banks_cache = (rows, ids)
        return ids

    def home_has_voice(self, hid, rows=None):
        return str(hid) in self._home_banks(rows or self._rows())

    def home_voice_borrow(self, a, b, rows=None):
        """主页插画 a 显示成 b 时，要不要借用 b 的语音包：a 自己没有语音包、b 有。"""
        rows = rows or self._rows()
        banks = self._home_banks(rows)
        a, b = str(a), str(b)
        return (a.isdigit() and b.isdigit() and HOME_PREFAB + a in rows and HOME_PREFAB + b in rows
                and a not in banks and b in banks)

    def home_voice_map(self, swaps, rows=None):
        """方案里要借用来源语音包的主页插画：{原插画 ID: 来源插画 ID}。"""
        rows = rows or self._rows()
        out = {}
        for a, b, parts in swap_list(swaps):
            if parts == SLEEVE_PARTS or str(b).startswith(thirdmod.MOD_PREFIX) or not wants(parts, 'home'):
                continue
            hb = b if parts == ('home',) else (self._home_source(rows, b) or b)
            if self.home_voice_borrow(a, hb, rows):
                out[a] = hb
        return out

    def _rewrite_home_voice(self, mm, swaps):
        hv = self.home_voice_map(swaps)
        if not hv:
            return 0
        mpt = mm.table('StarterCardIdMapper')
        by = {r[0]: r for r in mpt}
        n = 0
        for a, b in hv.items():
            a, b = int(a), int(b)
            if a in by and by[a][1] == b:
                continue
            row = list(next(iter(by.values()))) if by else [0, 0]
            row[0], row[1] = a, b
            by[a] = row
            n += 1
        if n:
            mm.set_table('StarterCardIdMapper', sorted(by.values(), key=lambda r: r[0]), high=True)
        return n

    def card_art_list(self):
        """可以换成动态异画的卡：[{id: 普通卡 ID, hp: 高级异画卡 ID, name}]。"""
        rows = self._rows()
        mm = self._master(rows)
        if not mm:
            return []
        cm = {r[0]: r for r in mm.table('CardMaster')}
        lab, _ = self._labels(rows)
        out = []
        for r in mm.table('HighPremiumCard'):
            hp = cm.get(r[0])
            if not hp or hp[5] != 2 or hp[8] != hp[0]:
                continue                                 # 只列真正的异画卡（不列本工具复制出来的普通卡行）
            base = hp[6]
            res = str(hp[2])
            ok = all(self._file_ok(rows[n]) for n in (f'Card/Materials/{res}_2_M', f'Prefabs/Foil/{res}') if n in rows)
            out.append({'id': base, 'hp': hp[0], 'name': lab.get(f'CN_{base}') or r[1], 'downloaded': ok})
        return out

    def home_list(self):
        """所有主页插画：[{id, name, downloaded}]。ID 有三类：和主战者皮肤同号的、卡牌风格同号的、活动/幻境的。"""
        rows = self._rows()
        mm = self._master(rows)
        if not mm:
            return []
        lab, _ = self._labels(rows)
        _, home_by_id = self._asset_index(rows)
        out = []
        for r in mm.table('HomeIllustrationMaster'):
            hid = str(r[0])
            need = home_by_id.get(hid, ())
            out.append({'id': hid, 'name': lab.get(f'HomeIllustrationName_{hid}') or hid,
                        'voice': self.home_has_voice(hid, rows),
                        'downloaded': bool(need) and all(self._file_ok(rows[n]) for n in need)})
        return out

    # ---------- 卡背中文名 ----------
    # 二代主数据 Sleeve 表的名字（SN_ 后面）大多是日文（卡牌风格卡背直接用日文卡名），文本表里也查不到 SN_ 键。
    # 2026-12-04 用户：「有些卡背用的是日文名，看看能不能用中文」。只翻含假名的名字（本来就是中文的不动），按这个顺序找：
    #   1. 文本表 ENT_<卡背编号>（编号会和别的东西撞号，格式对不上的不要）；
    #   2. 卡背编号 ÷10 = 卡牌编号 → CN_<基础卡>_2（联动/异画的别名）、CN_<基础卡>（同样要格式对得上：
    #      直接用 ÷10 会配错，比如「ハルウララ」配成了「叮当天使·莉亚」，所以不能无条件用）；
    #   3. 去掉后缀（進化後、カードスタイル、プレミアム、対峙イラスト……）后按日文本名找：同名卡背 / 纹章、异画卡表 /
    #      主战者的中文名；
    #   4. 拆开「称号・名字」：名字查中文，称号在文本表里找「xx·名字」里字面最像的；其余片段按词表翻。
    #   都翻不出来（还剩假名）就保留日文。
    SLEEVE_SUFFIX = [('（カードスタイル）', '（卡牌风格）'), ('(カードスタイル)', '（卡牌风格）'),
                     ('(カードスタイル）', '（卡牌风格）'), ('_カードスタイル', '（卡牌风格）'), ('_進化後', '（进化后）'),
                     ('（進化後）', '（进化后）'), ('（進化前）', ''), ('_イラスト違い', '（异画）'),
                     ('_対峙イラスト', '（对战立绘）'), ('_対峙', '（对战立绘）'), ('_プレミアム', '（豪华）'),
                     (' プレミアム', '（豪华）'), ('_wiz1', '（一代角色）'), ('_ログインボーナス用', '（登录奖励）'),
                     ('ログインボーナス用', '（登录奖励）'), ('_', '')]
    SLEEVE_WORDS = [('スタンダード', '标准'), ('エルフ', '精灵'), ('ロイヤル', '皇家护卫'), ('ウィッチ', '巫师'),
                    ('ドラゴン', '龙族'), ('ナイトメア', '梦魇'), ('ビショップ', '主教'), ('ネメシス', '复仇者'),
                    ('ストーリー報酬スリーブ', '剧情奖励卡背'), ('の誕生日', '生日'), ('夏スリーブ', '夏日卡背'),
                    ('葬送のフリーレン', '葬送的芙莉莲'), ('アニメ', '动画'), ('1期', '第1季'), ('2期', '第2季'),
                    ('ティザー', '预告'), ('六竜イラスト（仮）', '六龙插画'), ('宿命の決戦', '宿命决战'),
                    ('視座の交錯', '视角交错'), ('イラスト', '插画'), ('リンクスメイト', 'LinksMate'),
                    ('レバンガ北海道', 'LEVANGA HOKKAIDO'), ('開幕戦チケット特典', '开幕战门票特典'), ('Kティザー', 'K预告'),
                    ('スウィートタイム', '甜品时刻'), ('甘い誘惑', '甜美诱惑'),
                    ('ゴジラコラボ', '哥斯拉联动'), ('カードスタイルイラスト', '卡牌风格插画'), ('バトルダンジョン', '战斗地城'),
                    ('キングギドラ', '王者基多拉'), ('ゴジラ', '哥斯拉'), ('ル・オー', '龙敖'), ('カードスタイル', '卡牌风格'), ('グランプリ', '大奖赛'),
                    ('_', ' ')]
    # 日文新字体 → 简体，只用来比较「称号」字面像不像
    SLEEVE_KANJI = dict(zip('緑剣術竜義槍戦贖終師継顕絶歌導弾騎団撃闘魔従霊祈誰為拳乃霧', '绿剑术龙义枪战赎终师继显绝歌导弹骑团击斗魔从灵祈谁为拳乃雾'))

    def _sleeve_cn_names(self, rows, mm, sleeves):
        """{卡背编号: 中文名}，找不到的不在里面。sleeves：Sleeve 表的行。"""
        import re as _re
        kana = _re.compile('[぀-ヿ]')
        lab, _ = self._labels(rows)
        try:
            cm = {r[0]: r for r in mm.table('CardMaster')}
        except Exception:
            cm = {}

        def shape_ok(jp, cn):
            """日文和候选中文的格式对得上：不是纯英文；「称号・名字」对「称号·名字」，没有「・」的对没有「·」的。"""
            if not cn or not isinstance(cn, str) or '\n' in cn or _re.fullmatch('[\x00-\x7f]+', cn):
                return False
            jp = jp.replace('＝', '・')                  # マリア＝マリス → 玛莉亚·玛丽丝
            return ('・' in jp) == ('·' in cn)

        def card_cn(c, jp):
            r = cm.get(c)
            if not r:
                return None
            for k in (f'CN_{r[1]}_2', f'CN_{r[1]}'):
                v = lab.get(k)
                if shape_ok(jp, v):
                    return str(v)
            return None

        def ent(key, jp):
            v = lab.get(f'ENT_{key}')
            return str(v) if shape_ok(jp, v) else None

        def strip(nm):
            base, tail = nm.strip(), ''
            changed = True
            while changed:
                changed = False
                for jp, zh in self.SLEEVE_SUFFIX:
                    if base.endswith(jp) and len(base) > len(jp):
                        base, tail = base[:-len(jp)].strip(), zh + tail
                        changed = True
            return base, tail

        jp2cn = {}
        for t, ki, ni, div in (('EmblemMaster', 0, 2, 10), ('HighPremiumCard', 0, 1, 1)):
            try:
                for r in mm.table(t):
                    nm = r[ni]
                    if isinstance(nm, str) and kana.search(nm) and nm not in jp2cn:
                        cn = ent(r[ki], nm) or card_cn(int(r[ki]) // div, nm)
                        if cn:
                            jp2cn[nm] = cn
            except Exception:
                pass
        try:
            for s in self.catalogue():
                if s.get('nameJp') and s.get('name') and kana.search(s['nameJp']):
                    jp2cn.setdefault(s['nameJp'], s['name'])
        except Exception:
            pass
        for jp, cn in list(jp2cn.items()):           # 「称号・名字」→ 也记下名字本身
            j, c = jp.replace('＝', '・'), cn
            if '・' in j and '·' in c:
                jp2cn.setdefault(j.rsplit('・', 1)[1], c.rsplit('·', 1)[1])
        tails = {}                                  # 名字 → 文本表里所有「称号·名字」
        for v in lab.values():
            if isinstance(v, str) and '·' in v and '\n' not in v and len(v) < 30 and '：' not in v:
                tails.setdefault(v.rsplit('·', 1)[1], set()).add(v)

        def likeness(a, b):
            a = ''.join(self.SLEEVE_KANJI.get(ch, ch) for ch in a)
            return len(set(a) & set(b)) - (0 if a[:1] == b[:1] else 0.5)

        def piece(t):
            """一个片段：整段查表 →「称号・名字」→ 片段里的已知名字和词表。"""
            if t in jp2cn:
                return jp2cn[t]
            words = dict(self.SLEEVE_WORDS)
            if t in words:
                return words[t]
            if '・' in t:
                title, name = t.rsplit('・', 1)
                cn_name = jp2cn.get(name)
                if cn_name:
                    t0 = self.SLEEVE_KANJI.get(title[:1], title[:1])     # 同分时选含日文称号第一个字的（究明 → 深究，不是探明）
                    best = max(sorted(tails.get(cn_name, ())),
                               key=lambda v: (likeness(title, v.rsplit('·', 1)[0]), t0 in v, -len(v)), default=None)
                    if best and likeness(title, best.rsplit('·', 1)[0]) >= 1:
                        return best
            for a, b in self.SLEEVE_WORDS:
                t = t.replace(a, b)
            for jp, zh in sorted(jp2cn.items(), key=lambda x: -len(x[0])):
                if len(jp) >= 2 and jp in t:
                    t = t.replace(jp, zh)
            return t

        out, pending = {}, []
        for r in sleeves:
            sid = str(r[0])
            nm = str(r[1] or '')
            nm = nm[3:] if nm.startswith('SN_') else nm
            if not kana.search(nm):
                continue                                # 本来就是中文 / 英文名，不动
            base, tail = strip(nm)
            cn = ent(sid, base) or (card_cn(int(sid) // 10, base) if sid.isdigit() else None)
            if cn:
                out[sid] = cn + tail
                jp2cn.setdefault(base, cn)
            else:
                pending.append((sid, base, tail))
        for sid, base, tail in pending:
            parts = _re.split('(＆|&| |_)', base)
            cn = ''.join(piece(p) if p not in ('＆', '&', ' ', '_') else {'＆': '&', '_': ' '}.get(p, p) for p in parts)
            cn = cn.replace('・', '·').replace('＝', '·')
            if not kana.search(cn):
                out[sid] = cn.strip() + tail
        return out

    def sleeve_list(self):
        """所有二代卡背：[{id, name, anim（动态卡背）, cat（分类名）, downloaded}]。
        主数据 Sleeve 表：[0]ID [1]名字（SN_ 开头，后面就是显示的名字）[2]资源名 sleeve_<ID> [3]分类 [4]动态卡背。"""
        rows = self._rows()
        mm = self._master(rows)
        if not mm:
            return []
        lab, _ = self._labels(rows)
        table = mm.table('Sleeve')
        try:
            cn = self._sleeve_cn_names(rows, mm, table)
        except Exception:
            cn = {}
        out = []
        for r in table:
            sid = str(r[0])
            n = f'Sleeve/Materials/sleeve_{sid}_M'
            if n not in rows:
                continue
            jp = str(r[1] or '')
            jp = jp[3:] if jp.startswith('SN_') else jp
            name = cn.get(sid) or lab.get(str(r[1] or '')) or jp or sid
            out.append({'id': sid, 'name': str(name), 'nameJp': jp if jp != name else '',
                        'anim': bool(r[4]) if len(r) > 4 else False,
                        'cat': str(lab.get(f'FilterCategoryText_{r[3]}', '')) if len(r) > 3 else '',
                        'downloaded': self._file_ok(rows[n])})
        if self.sleeve1:
            out += self.sleeve1.listing()
        return out

    def _sleeve_fx_plan(self, fx, rows):
        """一代豪华卡背用到的特效贴图怎么放进二代包：二代有同名闪卡贴图（Card/Common/Foil/Textures/）就并进那个包直接用，
        没有就借一个小的闪卡贴图包当载体、把一代贴图画进去。返回 ({一代贴图名: (二代贴图名, 是否载体)}, [要并进来的包])。"""
        pre = 'Card/Common/Foil/Textures/'
        need = sleeve1.fx_textures(fx)
        spare = sorted((n for n in rows if n.startswith(pre) and n[len(pre):] not in need and self._file_ok(rows[n])),
                       key=lambda n: rows[n]['l'])
        spec, merge = {}, []
        for name in need:
            n = pre + name
            if n in rows and self._file_ok(rows[n]):
                spec[name] = (name, False)
            elif spare:
                n = spare.pop(0)
                spec[name] = (n[len(pre):], True)
            else:
                continue
            merge.append(n)
        return spec, merge

    def _sleeve_template(self, a, rows, anim=False):
        """一代卡背画到目标 a 上时用哪个卡背的材质包当底子：a 是静态卡背、主贴图在包里就用它自己；
        否则（动态卡背有遮罩/光效；240000001 的主贴图在外部包）借一个已下载的普通静态卡背。
        anim：一代豪华卡背（有动态效果）要动态卡背当底子：a 是动态的就用它自己，否则借一个。"""
        want_anim = anim
        anim_of = getattr(self, '_sleeve_anim', None)
        if anim_of is None:
            anim_of = {}
            try:
                mm = MasterMemory(self._read_orig(rows[MASTER_NAME]))
                anim_of = {str(r[0]): bool(r[4]) if len(r) > 4 else False for r in mm.table('Sleeve')}
            except Exception:
                pass
            self._sleeve_anim = anim_of
        ext = lambda i: f'Assets/_Wizard2Resources/Sleeve/Textures/sleeve_{i}' in rows  # noqa: E731
        want = bool(want_anim)
        if bool(anim_of.get(str(a))) == want and not ext(a):
            return str(a)
        for i in sorted(anim_of, key=lambda x: int(x) if x.isdigit() else 0):
            n = f'Sleeve/Materials/sleeve_{i}_M'
            if bool(anim_of[i]) == want and not ext(i) and n in rows and self._file_ok(rows[n]):
                return i
        return str(a)

    def quiet_effective(self):
        """实际生效的“关掉入场立绘”的卡（必须同时选了卡面异画）。"""
        art = {int(x) for x in self.card_art}
        return sorted(int(c) for c in self.card_quiet if int(c) in art)

    def avatar_models(self):
        """乐园小人：每个部位槽位可选的模型名（来自 master 表，只读原始数据）。"""
        out = []
        mm = self._master()
        for slot, label, table in self.AVATAR_SLOTS:
            if table not in mm.header:
                continue
            models = []
            for r in mm.table(table):
                if len(r) > 1 and isinstance(r[1], str) and r[1] not in models:
                    models.append(r[1])
            out.append({'slot': slot, 'label': label, 'table': table, 'models': models})
        return out

    def name_list(self):
        """可以改名的卡：[{id: 基础卡 ID, name: 现在的卡名}]。"""
        rows = self._rows()
        mm = self._master(rows)
        if not mm:
            return []
        lab, _ = self._labels(rows)
        out = []
        for r in mm.table('BaseCardMaster'):
            cid = r[0]
            key = f'CN_{cid}'
            if key in lab:
                out.append({'id': int(cid), 'name': str(lab[key])})
        out.sort(key=lambda x: x['id'])
        return out

    def card_style_list(self):
        """有卡牌风格的卡：[{id: 普通卡 ID, name, also: [一起换的同组卡名], origTex: 原卡面贴图,
        styles: [{sid, sids, name, tex, darkGold, downloaded}]}]。
        CardStyleResource 列：[0]StyleId [1]CardId [2]CardResourceId [3]CardTextId [4]FrameId [5]StyleEffectId。
        - 同一张卡有两个风格插画相同、只是 FrameId 不同（101 = 暗金框）：合并成一个选项，标上 darkGold。
          卡框由服务器上“你装备的风格”决定，本工具只能换插画，所以两个选项效果一样。
        - 激奏/纹章等和原卡共用同一组风格的卡：并进原卡那一条（选风格时本来就一起换）。
        - 卡面资源不一定有自己的贴图（激奏版就借原卡的），贴图 ID 查 CardResourceMaster 第 3 列。"""
        rows = self._rows()
        mm = self._master(rows)
        if not mm:
            return []
        cm = {r[0]: r for r in mm.table('CardMaster')}
        lab, _ = self._labels(rows)
        crm = {r[0]: r for r in mm.table('CardResourceMaster')}

        def voice(orig_res, res):
            a, b = crm.get(orig_res), crm.get(res)
            return bool(a and b and b[38] and a[38] != b[38])      # [38] VoiceBankName

        def tex(res):
            r = crm.get(res)
            return r[2] if r and r[2] else res

        def ok(t):
            n = f'Assets/_Wizard2Resources/Card/Textures/{t}'
            return n in rows and self._file_ok(rows[n])

        groups = {}
        for r in mm.table('CardStyleResource'):
            if r[0] in darkframe.SENTINELS:        # 暗金卡框补的哨兵行（CardStyleId.None），不是可选的风格
                continue
            groups.setdefault(r[0], []).append(r)
        cards = {}
        for sid, rs in groups.items():
            for r in rs:
                c = cm.get(r[1])
                if not c or c[5] != 0 or str(c[0])[0] != '1':   # 只列普通卡（FoilType 0、1 开头）
                    continue
                ent = cards.setdefault(c[0], {'id': c[0], 'name': lab.get(f'CN_{c[0]}') or str(c[0]),
                                              'origTex': tex(c[2]), 'raw': []})
                ent['raw'].append((sid, tex(r[2]), r[4] or 0, voice(c[2], r[2])))
        # 同一组风格的卡并成一条（编号最小的那张为主）
        merged = {}
        for cid in sorted(cards):
            e = cards[cid]
            key = tuple(sorted({x[0] for x in e['raw']}))
            if key in merged:
                merged[key]['also'].append(e['name'])
                continue
            e['also'] = []
            merged[key] = e
        out = []
        for e in sorted(merged.values(), key=lambda x: x['id']):
            by_tex = {}
            for sid, t, frame, vo in sorted(e.pop('raw')):
                st = by_tex.get(t)
                if st is None:
                    st = by_tex[t] = {'sid': sid, 'sids': [], 'name': lab.get(f'CN_{sid}') or '', 'tex': t,
                                      'darkGold': False, 'voice': False, 'downloaded': ok(t)}
                st['sids'].append(sid)
                st['voice'] = st['voice'] or vo
                if frame:
                    st['darkGold'] = True
            styles = sorted(by_tex.values(), key=lambda x: min(x['sids']))
            for st in styles:
                st['sid'] = min(st['sids'])          # 存进配置的是不带暗金框的那个（插画一样）
            for i, st in enumerate(styles):
                st['name'] = st['name'] or (f'风格 {i + 1}' if len(styles) > 1 else '风格')
            e['styles'] = styles
            out.append(e)
        return out

    def _rewrite_card_styles(self, mm):
        """把 card_style 里的卡显示成选中的卡牌风格：CardStyleResource 里这个风格的每一行
        （普通版、闪卡版、欢迎卡、初始卡组版……）都把 CardMaster 的卡面资源改成风格的资源。卡 ID 不变。"""
        if not self.card_style:
            return 0
        want = {int(v) for v in self.card_style.values()}
        cmt = mm.table('CardMaster')
        by = {r[0]: r for r in cmt}
        n = 0
        srows = [r for r in mm.table('CardStyleResource') if r[0] in want]
        for r in srows:
            c = by.get(r[1])
            if c and c[2] != r[2]:
                c[2] = r[2]
                n += 1
        if n:
            mm.set_table('CardMaster', cmt, high=True)
        # 保留原版语音：风格资源行里的语音列换回这张卡原本资源行的（插画、特效还是风格的）
        keep = {int(self.card_style[b]) for b in self.keepvoice_effective()}
        if keep:
            orig = {r[0]: r for r in mm.original_table('CardMaster')}
            crt = mm.table('CardResourceMaster')
            crm = {r[0]: r for r in crt}
            m = 0
            for r in srows:
                if r[0] not in keep or r[1] not in orig:
                    continue
                src, dst = crm.get(orig[r[1]][2]), crm.get(r[2])
                if not src or not dst or src is dst:
                    continue
                for i in self.VOICE_COLS:
                    if dst[i] != src[i]:
                        dst[i] = src[i]
                        m += 1
            if m:
                mm.set_table('CardResourceMaster', crt, high=True)
            n += m
        return n

    # CardResourceMaster 里的语音列：VoiceBankName, PlayVoice, AttackVoice, EvoAttackVoice, EvolveVoice,
    # EvolveVoiceLifetime, DestroyVoice, EvoDestroyVoice, TokenDestroyVoice, SkillVoice, EvoSkillVoice, ActVoice
    VOICE_COLS = (38, 39, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50)

    def keepvoice_effective(self):
        """实际生效的“风格保留原版语音”的卡：选了风格、而且没被卡面异画盖掉。"""
        art = {int(x) for x in self.card_art}
        cards = self.card_style_keepvoice if self.card_style_voice else self.card_style
        return sorted(int(c) for c in cards if int(c) in self.card_style and int(c) not in art)

    # ------------------------------------------------------------ 卡面互换
    # CardResourceMaster 里决定卡面插画的列：TextureName, HeaderTextureName（卡组/对战记录的横条图），
    # 普通/进化/超进化三种形态的插画裁切（Tilling*/Offset*）。贴图按 TextureName 加载：
    # Card/Textures/{TextureName}（进化后 +1）、材质 Card/Materials/{TextureName}_M（闪卡的 TextureName 指向闪卡材质）
    FACE_COLS = (1, 2) + tuple(range(26, 38))
    TEX_PREFIX = 'Assets/_Wizard2Resources/Card/Textures/'

    def faces_effective(self):
        """实际生效的卡面互换：同一张卡也选了卡面异画或卡牌风格时以那两个为准（这组不生效）。"""
        busy = {int(x) for x in self.card_art} | {int(k) for k in self.card_style}
        return [p for p in norm_faces(self.card_faces) if p[0] not in busy]

    def _foil_faces(self, cm):
        """卡面互换里要用来源卡动态异画的组：[(目标卡, 异画卡 ID, 语音也换)]（来源卡没有异画的忽略）。"""
        out = []
        for a, b, voice, foil in self.faces_effective():
            rb = cm.get(b)
            hp = cm.get(rb[8]) if foil and rb else None
            if hp and hp[5] == 2:
                out.append((a, hp[0], voice))
        return out

    def uses_foil_code(self):
        """需要改游戏代码（让普通卡也加载异画的人物动画）：选了卡面异画，或卡面互换里用了异画。"""
        return bool(self.card_art) or any(p[3] for p in self.faces_effective())

    @staticmethod
    def _face_variants(cm, cid):
        """一张普通卡各版本用的卡面资源：{FoilType: 资源 ID}（0 普通、1 闪卡；欢迎卡和普通版共用资源）。"""
        r = cm.get(cid)
        out = {}
        for v in ((r[6], r[7]) if r else ()):
            x = cm.get(v)
            if x and x[5] in (0, 1):
                out[x[5]] = x[2]
        return out

    def _has_evo(self, rows, tex):
        return isinstance(tex, int) and (self.TEX_PREFIX + str(tex + 1)) in rows

    def card_face_list(self):
        """可以互换卡面的卡：{cards: [{id, name, cls, tex, evo, token, voice, also, downloaded}], classes: {职业: 名字}}。
        只列普通卡、衍生卡和剧情/活动专用卡（1/9/8 开头、FoilType 0、有自己的贴图）；共用同一张贴图的卡（激奏版等）并成一条。
        2026-12-04 用户：「还有一些卡是衍生卡，比如证据、骑士、妖精，把这些卡也加入可选项」——9 开头的衍生卡原来就有
        （默认被「含衍生卡」筛掉），8 开头的剧情/活动卡（烈绝的试炼、理外之“黑”、各种特殊纹章，86 张）原来漏了。"""
        rows = self._rows()
        mm = self._master(rows)
        if not mm:
            return {'cards': [], 'classes': {}}
        cm = {r[0]: r for r in mm.table('CardMaster')}
        bcm = {r[0]: r for r in mm.table('BaseCardMaster')}
        crm = {r[0]: r for r in mm.table('CardResourceMaster')}
        lab, _ = self._labels(rows)
        classes = {str(i): lab.get(f'ClassName_{i:04d}') or f'职业 {i}' for i in sorted({b[2] for b in bcm.values()})}
        if classes.get('5', '').startswith('职业'):
            classes['5'] = '夜魔'
        seen, out = {}, []
        for cid in sorted(cm, key=lambda c: (str(c)[0] == '8', c)):   # 8 开头的排最后：和 1/9 开头的共用贴图时主条目不变
            r = cm[cid]
            if r[5] != 0 or str(cid)[0] not in '189' or r[6] != cid:
                continue
            res = crm.get(r[2])
            tex = res[1] if res else None
            name = lab.get(f'CN_{cid}') or str(cid)
            if tex is None or (self.TEX_PREFIX + str(tex)) not in rows:
                continue
            if tex in seen:
                if name not in seen[tex]['also'] and name != seen[tex]['name']:
                    seen[tex]['also'].append(name)
                continue
            b = bcm.get(r[1])
            hp = cm.get(r[8])
            e = {'id': cid, 'name': name, 'cls': b[2] if b else 0, 'tex': tex, 'evo': self._has_evo(rows, tex),
                 'hp': hp[0] if hp and hp[5] == 2 else 0,
                 'token': str(cid)[0] in '89', 'voice': bool(res[38]), 'also': [],
                 'downloaded': self._file_ok(rows[self.TEX_PREFIX + str(tex)])}
            seen[tex] = e
            out.append(e)
        return {'cards': out, 'classes': classes}

    def _rewrite_card_faces(self, mm):
        """card_faces 里的每组 [A, B, 语音]：A 的普通版/闪卡版显示 B 对应版本的卡面插画（贴图、横条图、裁切），
        语音为真时连 B 的语音一起换。改的是 A 自己的资源行（和共用 A 这张贴图的激奏版等资源行），
        卡 ID、CardMaster 都不变，B 本身不受影响；数值都从原版读，A↔B 互换也不会串。
        A 是随从（有进化后卡面）而 B 没有进化卡面时跳过（进化后会找不到贴图）。"""
        self.faces_skipped = []
        pairs = self.faces_effective()
        if not pairs:
            return 0
        rows = self._rows()
        cm = {r[0]: r for r in mm.original_table('CardMaster')}
        ocrm = {r[0]: r for r in mm.original_table('CardResourceMaster')}
        lab = {r[0]: r[1] for r in mm.original_table('MasterTextLabel')}
        by_tex = {}
        for rid, r in ocrm.items():
            by_tex.setdefault(r[1], []).append(rid)
        crt = mm.table('CardResourceMaster')
        crm = {r[0]: r for r in crt}
        n = 0
        for a, b, voice, foil in pairs:
            if foil and cm.get(cm.get(b, [0] * 9)[8], [0] * 6)[5] == 2:
                continue                          # 用来源卡的动态异画：在 _rewrite_cards 里处理
            va, vb = self._face_variants(cm, a), self._face_variants(cm, b)
            if 0 not in va or 0 not in vb or va[0] not in ocrm or vb[0] not in ocrm:
                continue
            if self._has_evo(rows, ocrm[va[0]][1]) and not self._has_evo(rows, ocrm[vb[0]][1]):
                self.faces_skipped.append((lab.get(f'CN_{a}') or a, lab.get(f'CN_{b}') or b))
                continue
            own = set(va.values())
            for ft, ra in va.items():
                src = ocrm.get(vb.get(ft, vb[0]))
                if not src or ra not in ocrm:
                    continue
                for rid in by_tex.get(ocrm[ra][1], [ra]):
                    dst = crm.get(rid)
                    if dst is None:
                        continue
                    cols = self.FACE_COLS + (self.VOICE_COLS if voice and rid in own else ())
                    for i in cols:
                        if dst[i] != src[i]:
                            dst[i] = src[i]
                            n += 1
        if n:
            mm.set_table('CardResourceMaster', crt, high=True)
        return n

    def _fit_custom_card_bundle(self, data_a, img, fit, limit, centering, na, notes):
        """将用户图片重绘进目标卡面纹理包，若超长则自动按比例降分辨率或降色阶使其精确放进原文件大小。"""
        full = repaint_bundle_image(data_a, img, fit=fit, bits=0, scale=1.0, centering=centering)
        fitted = fit_size('bundle', full, limit)
        if fitted is not None:
            return fitted
        packed = len(full)
        s = min(0.95, (limit / max(1, packed)) ** 0.5 * 0.96)
        while s >= 0.4:
            out = repaint_bundle_image(data_a, img, fit=fit, bits=0, scale=s, centering=centering)
            fitted = fit_size('bundle', out, limit)
            if fitted is not None:
                notes.append(f'{short(na)}：分辨率降到 {round(s * 100)}% 以放进原文件')
                return fitted
            s *= 0.9
        for bits in (6, 5, 4, 3):
            out = repaint_bundle_image(data_a, img, fit=fit, bits=bits, scale=0.75, centering=centering)
            fitted = fit_size('bundle', out, limit)
            if fitted is not None:
                notes.append(f'{short(na)}：分辨率降到 75% 且颜色精度降到 {bits} 位以放进原文件')
                return fitted
        return None

    def _custom_card_files(self, rows, files, groups, stats, report, progress=None, total=1):
        """生成自定义卡面所需的纹理包写回字典（高清主图、低配图、卡表横条图；随从兼容进化后）。"""
        cc = norm_custom_cards(self.custom_cards)
        if not cc:
            return
        mrow = rows.get(MASTER_NAME)
        mdata = self._read_orig(mrow) if mrow else None
        if not mdata:
            return
        mm = MasterMemory(mdata)
        cm = {r[0]: r for r in mm.table('CardMaster')}
        crm = {r[0]: r for r in mm.table('CardResourceMaster')}
        lab = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
        from PIL import Image
        tasks = []
        for cid_s, item in cc.items():
            cid = item['cid']
            r = cm.get(cid)
            res = crm.get(r[2]) if r else None
            tex = res[1] if res else None
            if tex is None:
                report.append(f'自定义卡面：找不到卡 {cid_s} 的贴图编号，跳过')
                stats['skipped'] = stats.get('skipped', 0) + 1
                continue
            cname = lab.get(f'CN_{cid}') or cid_s
            n_file = os.path.join(self.custom_cards_dir, item['normal']['file'])
            if not os.path.isfile(n_file):
                report.append(f'自定义卡面 {cname}：主图片文件丢失（{item["normal"]["file"]}），跳过')
                stats['skipped'] = stats.get('skipped', 0) + 1
                continue
            slots = [(tex, n_file, item['normal']['sha1'], '未进化/主卡面')]
            if self._has_evo(rows, tex):
                if item.get('evo'):
                    e_file = os.path.join(self.custom_cards_dir, item['evo']['file'])
                    if os.path.isfile(e_file):
                        slots.append((tex + 1, e_file, item['evo']['sha1'], '进化后'))
                    elif item.get('evoSame', True):
                        slots.append((tex + 1, n_file, item['normal']['sha1'], '进化后（复用主图）'))
                elif item.get('evoSame', True):
                    slots.append((tex + 1, n_file, item['normal']['sha1'], '进化后（复用主图）'))
            for tid, ipath, isha, slot_label in slots:
                targets = (
                    (f'{self.TEX_PREFIX}{tid}', (0.5, 0.5)),
                    (f'Card/MaterialsLow/{tid}_M', (0.5, 0.5)),
                    (f'Card/Header/log_{tid}', (0.5, 0.32)),
                )
                for na, centering in targets:
                    dst = rows.get(na)
                    if not dst or not self._file_ok(dst):
                        continue
                    tasks.append((cid_s, cname, item['fit'], slot_label, na, dst, ipath, isha, centering))

        if not tasks:
            return
        done_cards = {}
        img_cache = {}
        img_lock = threading.Lock()

        def run_one(t):
            cid_s, cname, fit, slot_label, na, dst, ipath, isha, centering = t
            key = hashlib.sha1('\0'.join([
                FIT_CACHE_VER, 'customcard', na, dst['h'], str(dst['l']), isha, fit, repr(centering),
            ]).encode()).hexdigest()
            hit = self._cache_get(key)
            if hit is not None:
                return t, hit
            notes = []
            try:
                data_a = self._read_orig(dst)
                if not data_a:
                    return t, (None, [f'自定义卡面 {cname}：读不到原包 {short(na)}'], {'skipped': 1})
                with img_lock:
                    im = img_cache.get(ipath)
                    if im is None:
                        with Image.open(ipath) as raw_im:
                            im = raw_im.convert('RGBA')
                        img_cache[ipath] = im
                fitted = self._fit_custom_card_bundle(data_a, im, fit, dst['l'], centering, na, notes)
                res = (fitted, notes, {} if fitted is not None else {'too_big': 1})
                if fitted is None:
                    notes.append(f'自定义卡面 {cname}：{short(na)} 放不进原文件，跳过')
                self._cache_put(key, res)
                return t, res
            except Exception as ex:
                return t, (None, [f'自定义卡面 {cname}：{short(na)} 失败（{ex}）'], {'failed': 1})

        if progress:
            progress(max(0, total - 1), total, f'正在生成 {len(cc)} 张自定义卡面…')
        workers = min(4, max(1, len(tasks)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for t, (fitted, notes, add) in ex.map(run_one, tasks):
                cid_s, cname, fit, slot_label, na, dst, *_ = t
                report.extend(notes)
                for sk, v in add.items():
                    stats[sk] = stats.get(sk, 0) + v
                if fitted is not None:
                    files[dst['h']] = (na, xor_file(fitted, dst['e']))
                    groups[dst['h']] = f'customcard:{cid_s}'
                    done_cards[cid_s] = (cname, done_cards.get(cid_s, (cname, 0))[1] + 1)
        for cid_s, (cname, cnt) in done_cards.items():
            report.append(f'自定义卡面：{cname} 已替换 {cnt} 个贴图包')

    def _rewrite_cards(self, mm):
        """把 card_art 里的卡（普通版和闪卡版）显示成它的动态异画（卡面互换选了“异画”的，显示成来源卡的异画）：
        CardMaster 的卡面资源指向异画的资源、FoilType 设成 2（游戏按它走异画的材质和 Spine 动画），
        HighPremiumCard 里给这两张卡复制一份异画的动画缩放/位置。卡的 ID 不变，拥有/对战数据不受影响。"""
        ocm = {r[0]: r for r in mm.original_table('CardMaster')}
        foil_faces = self._foil_faces(ocm)
        if not self.card_art and not foil_faces:
            return 0
        cmt = mm.table('CardMaster')
        by = {r[0]: r for r in cmt}
        hpt = mm.table('HighPremiumCard')
        hpby = {r[0]: r for r in hpt}
        # 人物动画按卡 ID 加载（Prefabs/Foil/{卡ID}{0|1}）：StarterCardIdMapper 加“普通卡 → 异画卡”，
        # 配合 hotfix.py 的代码补丁，各界面找动画时都换成异画卡的 ID
        mpt = mm.table('StarterCardIdMapper')
        mpby = {r[0]: r for r in mpt}
        n = 0
        # （目标卡, 异画卡）：卡面异画是这张卡自己的异画；卡面互换选了“异画”的是来源卡的异画
        todo = [(int(base), (ocm.get(int(base)) or [0] * 9)[8]) for base in self.card_art]
        todo += [(a, h) for a, h, _ in foil_faces]
        for base, hid in todo:
            rb = by.get(base)
            hp = ocm.get(hid)                           # [8] HighRankFoilCardId
            if not rb or not hp or hp[5] != 2 or hp[0] not in hpby:
                continue
            for cid in {rb[6], rb[7]}:                  # [6] NormalCardId [7] FoilCardId
                r = by.get(cid)
                if not r:
                    continue
                # 只换卡面资源 [2]，FoilType [5] 保持原样：FoilType 也决定能不能合成（非 0 的要先拥有才能合成），
                # 改成 2 会让没有这张卡的人合成不了。“是不是高级异画”改由 hotfix.py 的补丁经下面的映射判断
                o = ocm.get(cid) or r
                if (r[2], r[5]) != (hp[2], o[5]):
                    r[2], r[5] = hp[2], o[5]
                    n += 1
                if cid not in hpby:
                    nr = list(hpby[hp[0]])
                    nr[0] = cid
                    hpby[cid] = nr
                    n += 1
                if mpby.get(cid, [cid, None])[1] != hp[0]:
                    mpby[cid] = [cid, hp[0]]
                    n += 1
        if n:
            mm.set_table('CardMaster', cmt, high=True)
            mm.set_table('HighPremiumCard', sorted(hpby.values(), key=lambda r: r[0]), high=True)
            mm.set_table('StarterCardIdMapper', sorted(mpby.values(), key=lambda r: r[0]), high=True)
        # 卡面互换用异画、但不换语音：异画资源行的语音列换回目标卡原本的（异画卡自己的语音也会跟着变）
        keep = [(a, h) for a, h, voice in foil_faces if not voice]
        if keep:
            crt = mm.table('CardResourceMaster')
            crm = {r[0]: r for r in crt}
            ocrm = {r[0]: r for r in mm.original_table('CardResourceMaster')}
            m = 0
            for a, h in keep:
                src, dst = ocrm.get((ocm.get(a) or [0] * 3)[2]), crm.get(ocm[h][2])
                if not src or not dst:
                    continue
                for i in self.VOICE_COLS:
                    if dst[i] != src[i]:
                        dst[i] = src[i]
                        m += 1
            if m:
                mm.set_table('CardResourceMaster', crt, high=True)
            n += m
        n += self._quiet_summons(mm)
        return n

    # CardResourceMaster 里决定打出时登场演出的列：SummonEffectPath, SummonMoveType, SummonTime, SummonFx
    SUMMON_COLS = (3, 4, 5, 6)

    def _quiet_summons(self, mm):
        """card_art_quiet 里的卡：保留异画卡面，但打出时不放异画专属的入场立绘演出。
        异画和普通版的资源行只差登场演出这几列（foil/smn_foil_… 带人物立绘），把异画资源行的这几列换回普通版的。
        这一行是异画卡和普通卡共用的，真异画卡的入场立绘也会一起关掉。"""
        quiet = {int(c) for c in self.card_quiet if int(c) in {int(x) for x in self.card_art}}
        if not quiet:
            return 0
        cm = {r[0]: r for r in mm.original_table('CardMaster')}
        crt = mm.table('CardResourceMaster')
        crm = {r[0]: r for r in crt}
        n = 0
        for base in quiet:
            rb = cm.get(base)
            hp = cm.get(rb[8]) if rb else None
            if not hp or hp[5] != 2:
                continue
            src, dst = crm.get(rb[2]), crm.get(hp[2])
            if not src or not dst:
                continue
            for i in self.SUMMON_COLS:
                if dst[i] != src[i]:
                    dst[i] = src[i]
                    n += 1
        if n:
            mm.set_table('CardResourceMaster', crt, high=True)
        return n

    def _deps(self):
        """{资源名: {它依赖的资源名}}（只读 meta 的 r 表；和 _rows 一样按 meta 文件缓存）。"""
        key = gamefs.FS.stat_key(self.meta)
        cached = getattr(self, '_deps_cache', None)
        if key and cached and cached[0] == key:
            return cached[1]
        con = self._connect()
        try:
            names = {i: n for i, n in con.execute('select i,n from a')}
            out = {}
            for f, t in con.execute('select f,t from r where f<>t'):
                if f in names and t in names:
                    out.setdefault(names[f], set()).add(names[t])
        finally:
            con.close()
        if key:
            self._deps_cache = (key, out)
        return out

    def _fit_bundle(self, out, size, name, report, progress, k, total, cancel=None):
        """改写后的包放进 size 字节：先试 LZ4，再试 LZMA，最后按比例缩小纹理。"""
        if len(out) <= size:
            return out + b'\x00' * (size - len(out))
        _check(cancel)
        if progress:
            progress(k, total, f'{short(name)}：来源比原文件大，正在估算压缩后大小')
        try:
            # 多线程分段估算 LZMA 大小（几秒 → 1 秒）；估算放得下才真正压一次，复用同一个 UnityPy 实例
            env = UnityPy.load(out)
            est = estimate_lzma_size(env.file.save(packer='none'))
            base = est
            if est <= size * 1.02:
                if progress:
                    progress(k, total, f'{short(name)}：正在压缩')
                lz = env.file.save(packer='lzma')
                if len(lz) <= size:
                    return lz + b'\x00' * (size - len(lz))
                base = len(lz)
        except Exception:
            return None
        has_bg = has_bg_texture(out)
        if has_bg and size >= base * 0.72:
            _check(cancel)
            if progress:
                progress(k, total, f'{short(name)}：优先压缩背景纹理以保留主体原图')
            try:
                small_bg = shrink_bundle(out, 1.0, bg_scale=0.45)
                cand_bg = small_bg if len(small_bg) <= size else UnityPy.load(small_bg).file.save(packer='lzma')
                if len(cand_bg) <= size:
                    report.append(f'{short(name)}：来源比原文件大，已压缩背景（45%），主体纹理保留 100% 原生分辨率')
                    return cand_bg + b'\x00' * (size - len(cand_bg))
                base = min(base, len(cand_bg))
            except Exception:
                pass
        scale = min(0.96, math.sqrt(size * (1.02 if has_bg else 0.93) / max(1, base)))
        for attempt in range(6):
            if scale < 0.2:
                break
            _check(cancel)
            bg_s = max(0.25, min(0.35, scale * 0.40)) if has_bg else None
            if progress:
                msg = (f'{short(name)}：主体纹理 {scale:.0%} / 背景 {bg_s:.0%} 并重新编码'
                       if bg_s is not None else f'{short(name)}：纹理缩小到 {scale:.0%} 并重新编码')
                progress(k, total, msg)
            try:
                small = shrink_bundle(out, scale, bg_scale=bg_s)
            except Exception as ex:
                report.append(f'{short(name)} 缩小纹理失败：{ex}')
                return None
            cand = small if len(small) <= size else UnityPy.load(small).file.save(packer='lzma')
            if len(cand) <= size:
                if len(cand) <= size * 0.98 and scale < 0.97:
                    up_s = min(0.98, scale * math.sqrt(size / len(cand)) * 0.992)
                    if up_s - scale >= 0.01:
                        up_bgs = max(0.25, min(0.35, up_s * 0.40)) if has_bg else None
                        try:
                            up_small = shrink_bundle(out, up_s, bg_scale=up_bgs)
                            up_cand = up_small if len(up_small) <= size else UnityPy.load(up_small).file.save(packer='lzma')
                            if len(up_cand) <= size:
                                scale, bg_s, cand = up_s, up_bgs, up_cand
                        except Exception:
                            pass
                if bg_s is not None:
                    report.append(f'{short(name)}：来源比原文件大，主体保留 {scale:.0%} 分辨率（背景压缩到 {bg_s:.0%}）')
                else:
                    report.append(f'{short(name)}：来源比原文件大，纹理已缩小到 {scale:.0%}')
                return cand + b'\x00' * (size - len(cand))
            # 按实际大小自适应调整下一轮比例（纹理面积 ∝ scale²）
            scale *= max(0.5, min(0.95, math.sqrt(size / len(cand)) * 0.97))
        report.append(f'{short(name)}：纹理缩到 {scale:.0%} 仍放不下')
        return None

    # ------------------------------------------------------------ rescan check
    def needs_update(self, swaps):
        """返回 (是否需要更新, 原因)。"""
        want = sorted(swap_list(swaps), key=repr)
        have = sorted(swap_list(self.state.get('applied', [])), key=repr)
        if want != have:
            return True, '替换方案有变化'
        if sorted(map(int, self.card_art)) != sorted(map(int, self.state.get('card_art') or [])):
            return True, '卡面异画设置有变化'
        if norm_styles(self.card_style) != norm_styles(self.state.get('card_style')):
            return True, '卡牌风格设置有变化'
        if self.quiet_effective() != sorted(map(int, self.state.get('card_quiet') or [])):
            return True, '异画入场立绘设置有变化'
        if self.keepvoice_effective() != sorted(map(int, self.state.get('card_style_keepvoice') or [])):
            return True, '卡牌风格语音设置有变化'
        if self.faces_effective() != norm_faces(self.state.get('card_faces')):
            return True, '卡面互换设置有变化'
        if bool(self.frame_gold) != bool(self.state.get('frame_gold')):
            return True, '暗金卡框设置有变化'
        foil_sc = norm_foil_scenes(self.foil_scenes)
        if foil_sc != norm_foil_scenes(self.state.get('foil_scenes')):
            return True, '普卡显示为闪卡设置有变化'
        need_foil = self.uses_foil_code()
        need_home = self.home_voice_map(want)
        if need_foil or need_home or self.frame_gold or (foil_sc and not self.is_intl()):
            sts = self._code_patch().status(self.data_dir)
            if need_foil and any(st['state'] in ('orig', 'partial') for st in sts):
                return True, '游戏更新了代码文件，卡面异画需要重新替换一次'
            if need_home and any(st['home'] in ('orig', 'partial') for st in sts):
                return True, '游戏更新了代码文件，主页插画的语音需要重新替换一次'
            if self.frame_gold and any(st.get('frame_gold') in ('orig', 'partial') for st in sts):
                return True, '游戏更新了代码文件，暗金卡框修复需要重新应用'
            if foil_sc and not self.is_intl() and any(
                    st.get('foil') in ('orig', 'partial') or norm_foil_scenes(st.get('foil_scenes')) != foil_sc
                    for st in sts):
                return True, '游戏更新了代码文件，普卡显示为闪卡需要重新替换一次'
        if (any(sleeve1.is_classic(b) for _a, b, _p in have) and self.state.get('sleeve1_algo') != sleeve1.VER):
            # 一代卡背的处理方式更新了（2026-12-02：动态卡背载体贴图丢透明通道出黑斑，修好后要重新生成）
            return True, '工具更新了一代卡背的生成方式（修复动态卡背的黑斑和点卡背时游戏崩溃），需要重新替换一次'
        if self.state.get('classic') and self.applied_noframe() != self.classic_noframe_effective(self.state.get('classic')):
            return True, '一代主战者「带不带边框」的选择有变化'
        if self.state.get('classic') or self.state.get('applied'):
            want_evo = self.evo1_ids(self.state.get('applied'), self.state.get('classic'))
            have_evo = self.applied_evo1()
            if have_evo is None and want_evo:
                return True, '新增了「一代进化动画」（进化卡牌放左上角），需要重新替换一次'
            if have_evo is not None and have_evo != want_evo:
                return True, '主战者「一代 / 二代进化动画」的选择有变化'
            if want_evo and have_evo == want_evo:
                try:
                    sts = hotfix.status(self.data_dir)
                    act = hotfix._active_copy([st['path'] for st in sts])
                    if any(st['path'] == act and (st.get('evo') != 'patched'
                                                  or sorted(st.get('evo_ids') or []) != want_evo) for st in sts):
                        return True, '游戏更新了代码文件，一代进化动画需要重新替换一次'
                except Exception:
                    pass
        if self.state.get('classic') and self.state.get('classic_algo') != classic.ALGO_VER:
            # 一代主战者的生成方式更新了（2026-12-01：换了新版工具后自动检查仍说「替换仍然有效」，游戏里还是旧效果）
            return True, '工具更新了一代主战者的生成方式（赛马娘进化、待机动画等），需要重新替换一次'
        if self.logic_stale():
            return True, '工具更新了替换方式（修复了卡牌风格不生效等问题），需要重新替换一次'
        for h, rec in self.state.get('files', {}).items():
            p = self._path(h)
            try:
                cur = gamefs.FS.read(p)
            except OSError:
                return True, f'游戏更新替换了已改的资源（{rec["name"]}）'
            if sha1(cur) != rec['new']:
                return True, f'游戏更新替换了已改的资源（{rec["name"]}）'
        return False, '没有变化'
