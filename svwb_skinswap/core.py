"""影之诗 Worlds Beyond 主战者皮肤替换 —— 核心逻辑。

思路：游戏的资源索引是 Persistent/meta（SQLite），按资源名找到 dat/ 下的缓存文件。
把「来源皮肤 B」的每个资源改写成「目标皮肤 A」的名字（包内容器路径、Wwise 银行/事件 ID、
口型数据名、CAB 名等），然后**原地**写进 A 自己的缓存文件（大小保持完全一致），meta 一字不改。
被改的原文件先备份，还原时原样拷回。字幕在 Master/mastermemory.bytes 中同理处理。
"""
import base64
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
from .texfit import repaint_bundle, shrink_bundle, merge_cabs, has_textures, can_resize, shutdown_pool  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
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


def norm_parts(parts):
    """None / 全选 → None（全部替换）；否则排好序的元组（只保留认识的部分）。"""
    if parts is None:
        return None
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
APPLY_LOGIC = 8
MERGE_LOGIC = 4
IMAGE_LOGIC = 5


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
    if not nb.startswith('Prefabs/'):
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


def tok(sid):
    return re.compile(r'(?<!\d)' + re.escape(str(sid)) + r'(?!\d)')


def rep(s, b, a):
    return tok(b).sub(str(a), s)


def is_skin_asset(name, sid):
    return bool(tok(sid).search(name)) and any(p.search(name) for p in ASSET_PATTERNS)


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
        for line in out.splitlines():
            name = line.split('","')[0].strip('"')
            low = name.lower()
            if low == own or '换皮' in name or '工具' in name or 'skinswap' in low or 'toolbox' in low:
                continue          # 本工具自己（Shadowverse-Toolbox / 旧名“影之诗WB换皮工具”）、独立的“影之诗WB帧率工具"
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


FIT_CACHE_VER = 'fit-2026.11.28-1'      # 处理算法有变化时改这里，让旧缓存失效
FIT_CACHE_LIMIT = 3 * 1024 ** 3          # 结果缓存最多占 3GB，超出删最久没用的


def fit_size(kind, plain: bytes, size: int):
    """把内容调整到正好 size 字节；放不下返回 None。"""
    if len(plain) > size and kind == 'bundle':
        try:
            env = UnityPy.load(plain)
            plain = env.file.save(packer='lzma')
        except Exception:
            return None
    if len(plain) > size:
        return None
    if kind == 'raw' and len(plain) != size:
        return None                        # 不认识格式的文件（如 CRI 视频）只在大小完全一致时替换
    return plain + b'\x00' * (size - len(plain))


def sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def content_name(b: bytes) -> str:
    """游戏缓存文件按内容命名：索引里的名字 h = 文件（加密后）MD5 的 base32 前 26 位。和 h 对不上就是被改过。"""
    import base64
    return base64.b32encode(hashlib.md5(b).digest()).decode()[:26]


# 手机版：卸载工具也不丢的备份放在哪（persist 目录, 存档键）→ 目录；电脑版为 None（备份就在工具数据目录里）
MIRROR = None
MIRROR_STATE = 'state.json'


class SkinSwapper:
    def __init__(self, game_dir, state_dir, log=print):
        self.persist = find_persistent(game_dir)
        if not self.persist:
            raise FileNotFoundError('在该目录下没有找到 Persistent/meta，请选择影之诗的安装目录')
        self.data_dir = os.path.dirname(self.persist)     # …_Data（热更新代码在它下面的 StreamingAssets）
        self.meta = os.path.join(self.persist, 'meta')
        self.dat = os.path.join(self.persist, 'dat')
        self.log = log
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        key = hashlib.md5(self.persist.lower().encode()).hexdigest()[:12]
        self.state_path = os.path.join(state_dir, f'state_{key}.json')
        self.backup_dir = os.path.join(state_dir, BACKUP_DIRNAME, key)
        self.cache_dir = os.path.join(state_dir, 'fitcache')
        self._io_lock = threading.RLock()      # 读写游戏文件互斥：替换/还原 与 后台预计算 不能同时进行
        self._pre_lock = threading.Lock()
        self._pre = None
        self.card_art = []                      # 卡面换成动态异画的卡（普通卡 ID），见 _rewrite_cards
        self.card_style = {}                    # 卡牌风格：{普通卡 ID: 风格 ID}，见 _rewrite_card_styles
        self.card_quiet = []                    # 卡面异画里关掉入场立绘演出的卡（普通卡 ID），见 _quiet_summons
        self.card_style_keepvoice = []          # 卡牌风格里保留原版语音的卡（普通卡 ID），见 _rewrite_card_styles
        self.card_style_voice = True            # 总开关：风格的语音也一起换；关掉 = 所有风格都保留原版语音
        self.card_faces = []                    # 卡面互换：[[目标卡, 来源卡, 语音也换]]（普通卡 ID），见 _rewrite_card_faces
        self.classic_pack = None                # 一代主战者数据包（classic.Pack），由界面后端设置
        self.classic = []                       # 一代主战者：[[目标皮肤 ID, 一代主战者 ID]]，见 _classic_files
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

    def _lsm(self, rows=None):
        """原始主数据里的 LeaderSkinMaster：{皮肤 ID: 行}（按主数据文件缓存）。"""
        rows = rows or self._rows()
        mrow = rows.get(MASTER_NAME)
        if not mrow:
            return {}
        c = getattr(self, '_lsm_cache', None)
        if c and c[0] == mrow['h']:
            return c[1]
        data = self._read_orig(mrow)
        lsm = {str(r[0]): r for r in MasterMemory(data).table('LeaderSkinMaster')} if data else {}
        self._lsm_cache = (mrow['h'], lsm)
        return lsm

    def logic_stale(self):
        """已应用的替换是旧版替换逻辑做的、而且新逻辑做出来会不一样（需要重新替换一次）：
        来源模型带进化时间轴/特效的组合一定要重做；其它组合只有主数据的改法变了，只比主数据。
        结果按状态缓存（界面会频繁查询）。"""
        applied = self.state.get('applied') or []
        has_cards = self.state.get('card_art') or self.state.get('card_style') or self.state.get('card_faces')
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
            if (self.state.get('logic') or 0) < IMAGE_LOGIC:
                pass                       # 图片（卡面、立绘等）的写法变了，所有方案都要重做
            elif (self.state.get('logic') or 0) < MERGE_LOGIC and any(
                    wants(parts, 'model') and model_bound(rows, deps, b)[0]
                    and rep(f'Prefabs/LeaderSkin/class_{b}', b, a) in rows for a, b, parts in swaps):
                pass                       # 模型带进化时间轴/特效的组合：旧版做法游戏加载不到，要重做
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
        mm = MasterMemory(self._read_master(rows))
        labels = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
        lsm = mm.table('LeaderSkinMaster')
        ids = {str(r[0]) for r in lsm}
        by_id = {}
        for n in rows:
            for m in re.finditer(r'(?<!\d)(\d{4,6})(?!\d)', n):
                sid = m.group(1)
                if sid in ids and is_skin_asset(n, sid):
                    by_id.setdefault(sid, []).append(n)
        label_keys = list(labels.keys())
        out = []
        for r in lsm:
            sid = str(r[0])
            names = by_id.get(sid, [])
            cats, missing = {}, 0
            for n in names:
                c = categorize(n)
                cats[c] = cats.get(c, 0) + 1
                if not self._file_ok(rows[n]):
                    missing += 1
            pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(sid)))
            n_labels = sum(1 for k in label_keys if pat.match(k))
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
        ra, rb = lsm.get(a), lsm.get(b)
        frames = frame_native(ra, rb, None)
        bound, mb = model_bound(rows, self._deps(), b)
        items = []
        for nb in sorted(n for n in rows if is_skin_asset(n, b)):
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
            # 并进模型的项目在原皮肤里不一定有同名资源，显示来源的名字
            items.append({'name': nb if status == 'merge' else na, 'from': nb, 'cat': cat, 'status': status})
        keep = sorted(n for n in rows if is_skin_asset(n, a) and rep(n, a, b) not in rows)
        mm = MasterMemory(self._read_master(rows))
        labels = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
        evolve = None
        if rb and len(rb) > 9:
            evolve = {'skinType': rb[6], 'deluxe': rb[6] == 1, 'base': str(rb[9] or rb[0]),
                      # 原皮肤没有专属边框、来源有：战斗边框和进化点插图只能一起换（游戏按同一个编号加载）
                      'frameLink': is_special(rb) and not is_special(ra),
                      # 换进化演出会连带换掉战斗边框和进化点插图
                      'evolveFrames': frame_native(ra, rb, ('evolve',)) or (is_special(ra) and not is_special(rb))}
        pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(b)))
        subs = [{'key': rep(k, b, a), 'text': v} for k, v in labels.items() if pat.match(k) and not k.startswith(HOME_LABEL)]
        homes = [{'name': rep(k, b, a), 'text': v, 'cat': 'home', 'status': 'replace'}
                 for k, v in labels.items() if pat.match(k) and k.startswith(HOME_LABEL) and rep(k, b, a) in labels]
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
                for obj in env.objects:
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
            reverted += hotfix.revert(self.state['hotfix'])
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
    @staticmethod
    def _norm_swaps(swaps):
        swaps = swap_list(swaps)
        targets = [a for a, _, _ in swaps]
        if len(set(targets)) != len(targets):
            raise ValueError('同一个目标皮肤只能设置一个来源')
        return swaps

    def apply(self, swaps, progress=None):
        """swaps: [(目标A, 来源B)]。先还原旧改动，再按当前资源重新生成。"""
        swaps = self._norm_swaps(swaps)
        self._wait_precompute(swaps, progress)
        with self._io_lock:
            return self._apply_locked(swaps, progress)

    def _apply_locked(self, swaps, progress):
        self.revert_all()
        if self.meta_status()['broken']:
            raise RuntimeError('游戏的资源索引现在处于被重置的状态，请先在顶部点“一键恢复”，再进行替换')
        self.backup_meta_if_healthy()
        rows = self._rows()
        os.makedirs(self.backup_dir, exist_ok=True)
        report = []
        stats = {'changed': 0, 'skipped': 0, 'failed': 0, 'too_big': 0, 'labels': 0, 'no_target': 0, 'native': 0}
        user_targets = {a for a, _, parts in swaps if parts != ('home',)}
        donors = self._classic_donor_swaps(user_targets)
        plan, results, total = self._compute(swaps + donors, rows, stats, progress)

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
        self._cache_prune()
        classic_done = self._classic_files(rows, user_targets, files, stats, report, progress, total, donor_models)
        for a, b, _ in donors:
            report.append(f'一代主战者：{self._skin_label(a)} 是特殊皮肤，模型借用了普通皮肤 {self._skin_label(b)} 的底子，'
                          f'进化和超进化改用通用效果')

        # 主数据：字幕/名字 + 让原皮肤按来源的豪华进化方式演出（BaseSkinId/SkinType），保持文件大小不变
        mrow = rows.get(MASTER_NAME)
        if mrow:
            mdata = self._read_orig(mrow)
            if mdata:
                out, n_labels, n_evo = self._rewrite_master(mdata, swaps + donors, classic_done)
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
            if (card_code or home_voice) and MASTER_NAME in {n for n, _ in files.values()}:
                # 卡面异画的人物动画按卡 ID 加载：改游戏代码让普通卡按主数据里的映射去找异画的动画；
                # 主页插画的语音包按插画 ID 加载：同一张映射表，让没有语音的插画去加载来源插画的语音包
                patch = self._code_patch()
                code_rec, bad = patch.apply(self.data_dir, card=card_code, home=bool(home_voice))
                for p, why in bad:
                    report.append(f'游戏代码：认不出 {p}（{why}），这份没改，卡面异画人物或主页插画语音可能不生效')
                if code_rec:
                    report.append(f'游戏代码：已修改 {len(code_rec)} 份'
                                  f'（{"让普通卡也加载异画的人物动画" if card_code else ""}'
                                  f'{"；" if card_code and home_voice else ""}'
                                  f'{"让没有语音的主页插画加载来源插画的语音" if home_voice else ""}）')
                if home_voice:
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
                written[h] = {'name': name, 'new': sha1(enc)}
        finally:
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
                          'classic': [list(x) for x in classic_done],
                          'logic': APPLY_LOGIC, 'time': time.time()}
            self._save_state()
        stats['changed'] = sum(1 for v in written.values() if v['name'] != MASTER_NAME)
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
        plan = []
        merges = {}            # (A, 来源模型) -> [并进模型的来源依赖包]
        shares = {}            # (A, 来源包) -> [目标不会加载的来源共享依赖包]（原样并进去，CAB 名不改）
        lsm = self._lsm(rows)
        deps = self._deps()
        for a, b, parts in swaps:
            frames = frame_native(lsm.get(a), lsm.get(b), parts)
            bound, mb = model_bound(rows, deps, b)
            for nb in sorted(n for n in rows if is_skin_asset(n, b)):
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
                shared = shared_deps(rows, deps, nb, na, b)
                if shared:
                    # 来源包引用的共享包（网易做的主页插画把特效材质/贴图拆成了十几个小包），
                    # 游戏只按目标资源的依赖清单加载，目标没有的那些要并进来，否则材质丢失、画面出现紫色色块
                    shares.setdefault((a, nb), []).extend(shared)
                    stats['shared'] = stats.get('shared', 0) + len(shared)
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
            data = self._read_orig(rows[nb])
            srcs[(a, nb)] = data
            add_cabs(a, data)
        # 要并进模型的来源依赖包（改名规则和其它来源包一致，模型里对它们的引用才对得上）
        embeds = {}
        for (a, mb), names in merges.items():
            got = []
            for nb in names:
                data = self._read_orig(rows[nb])
                if not data or data[:7] != b'UnityFS':
                    stats['skipped'] = stats.get('skipped', 0) + 1
                    continue
                add_cabs(a, data)
                got.append((nb, data))
            embeds[(a, mb)] = got
        for (a, nb), names in shares.items():
            for dn in names:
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
                key = self._fit_key(a, b, nb, na, dst, data, cab_maps.get(a, {}), [e[1] for e in emb], kv)
                hit = self._cache_get(key)
                if hit is not None:
                    results[k] = hit
                    continue
                args = (k, total, a, b, nb, na, data, dst, cab_maps, emb, progress, cancel, kv)
                if data[:4] == b'CRID':
                    futures[k] = (key, video_pool.submit(self._fit_item, *args))
                else:
                    todo.append((k, key, args))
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
                                s *= 0.9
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
                    out = rewrite_bundle(data, b, a, cm, keep_voice)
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
                    fitted = self._fit_bundle(out, dst['l'], na, notes, progress, k, total, cancel)
            elif data[:4] == b'AKPK':
                data_a = self._read_orig(dst)
                out, s = rewrite_pck(data, nb, na, b, a, data_a)
                msg = f'语音/音效 {short(na)}：事件 {s["events"]}，识别 {s["mapped"]}'
                fitted = fit_size('pck', out, dst['l'])
                if fitted is None:
                    # 语音不删减：完整写入，比原文件大一些（游戏若重新下载覆盖，自动重新扫描会再替换回来）
                    fitted = out
                    add['grown'] = 1
                    msg += f'；比原文件大 {(len(out) - dst["l"]) // 1024 + 1} KB，已完整写入（不删任何语音）'
                notes.append(msg)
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
            if a in seen or cid not in pk.leaders:
                continue
            seen.add(a)
            out.append((a, cid))
        return out

    def _classic_files(self, rows, skip_targets, files, stats, report, progress=None, total=1, donor_models=None):
        """生成一代主战者要写进各目标皮肤的文件，放进 files（{哈希: (资源名, 加密后的内容)}）。返回实际做了的 [(A, 一代 ID)]。
        donor_models：特殊皮肤借来的模型包 {A: (底子 ID, 明文)}，战斗模型写在它上面（见 _classic_donor_swaps）。"""
        pk = self.classic_pack
        donor_models = donor_models or {}
        done = []
        for a, cid in self._classic_pairs(skip_targets):
            L = pk.leaders[cid]
            head = (L.get('frame') or {}).get('head')
            nm = classic.leader_name(L)
            names = sorted(n for n in rows if is_skin_asset(n, a))
            wrote = 0
            for na in names:
                dst = rows[na]
                kind = None
                if na == f'Prefabs/LeaderSkin/class_{a}':
                    kind = 'class'
                elif na == f'Prefabs/LeaderSkin/vs_{a}':
                    kind = 'vs'
                elif re.search(rf'/dx_btl_{a}\.pck$', na):
                    kind = 'voice'
                elif na.startswith(IMAGE_PREFIXES) and classic.image_for(na, L, pk):
                    kind = 'image'
                if not kind:
                    continue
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
                    notes = []
                    try:
                        data_a = base if base else self._read_orig(dst)
                        if data_a is None:
                            raise RuntimeError('读不到原文件')
                        if kind in ('class', 'vs'):
                            out = classic.rewrite_spine_bundle(data_a, kind, L, pk, head)
                            fitted = self._fit_bundle(out, dst['l'], na, notes, None, 0, 1)
                        elif kind == 'image':
                            # 放不进原文件时逐级退让：先降分辨率（显示大小不变），再降颜色精度
                            fitted = None
                            mk = classic.image_for(na, L, pk)
                            for sc, bits in ((1, 0), (0.9, 0), (0.8, 0), (0.7, 0), (0.6, 0), (0.5, 0),
                                             (1, 6), (1, 5), (1, 4), (0.7, 4), (0.5, 3)):
                                out = classic.paint_bundle(data_a, mk, bits, sc)
                                if out is None:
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
                            out = classic.rewrite_voice_pck(data_a, a, L, pk, log=notes.append, limit=dst['l'])
                            fitted = fit_size('pck', out, dst['l']) if out else None
                        # 语音放不下时 rewrite_voice_pck 已写明原因（保留原语音），不再算“放不进原文件”
                        hit = (fitted, notes, {'kept': 1} if kind == 'voice' and fitted is None else {})
                    except Exception as ex:
                        hit = (None, notes + [f'失败：{na}：{ex}'], {'failed': 1})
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
                wrote += 1
            if wrote:
                done.append((a, cid))
                report.append(f'一代主战者：{nm} 已放进 {self._skin_label(a)}（{wrote} 个资源）')
        return done

    def _skin_label(self, sid):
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

    def _rewrite_master(self, mdata, swaps, classic_done=()):
        mm = MasterMemory(mdata)
        lab = mm.table('MasterTextLabel')
        d = {r[0]: r for r in lab}
        n = self._classic_labels(d, classic_done)
        for a, b, parts in swaps:
            want_sub, want_home = wants(parts, 'subtitle'), wants(parts, 'home')
            if not want_sub and not want_home:
                continue
            pat = re.compile(LABEL_PATTERN.replace('{id}', re.escape(b)))
            for key, r in list(d.items()):
                if pat.match(key):
                    if not (want_home if key.startswith(HOME_LABEL) else want_sub):
                        continue                  # 主页台词跟着「主页插画」走，其它字幕跟着「字幕与名字」
                    ka = rep(key, b, a)
                    if ka not in d:
                        continue                  # 只替换已有标签，不新增
                    nr = list(d[ka])
                    nr[1] = r[1]
                    d[ka] = nr
                    n += 1
        if n:
            newlab = [d[k] for k in sorted(d, key=lambda s: s.encode('utf-16-be'))]
            mm.set_table('MasterTextLabel', newlab, high=True)

        # LeaderSkinMaster：[0]=ID [6]=SkinType [9]=BaseSkinId（进化特效/音效/战斗边框/进化点框按它加载）
        lsm = mm.table('LeaderSkinMaster')
        by = {str(r[0]): r for r in lsm}
        n_evo = 0
        for a, b, parts in swaps:
            ra = by.get(a)
            want = frame_target(ra, by.get(b), parts)
            if want and (ra[6], ra[9]) != want:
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
                if not wants(parts, part):
                    continue                  # 摆放参数跟着对应的立绘走：不换那张图就保持原样
                rb = by.get(b)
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
        if not n and not n_evo and not n_tf and not n_card and not n_style and not n_face and not n_hv:
            return mdata, 0, 0
        return mm.build(), n, n_evo + n_tf + n_card + n_style + n_face + n_hv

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
        return {a: b for a, b, parts in swap_list(swaps) if wants(parts, 'home') and self.home_voice_borrow(a, b, rows)}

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
        mrow = rows.get(MASTER_NAME)
        data = self._read_orig(mrow) if mrow else None
        if not data:
            return []
        mm = MasterMemory(data)
        cm = {r[0]: r for r in mm.table('CardMaster')}
        lab = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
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
        mrow = rows.get(MASTER_NAME)
        data = self._read_orig(mrow) if mrow else None
        if not data:
            return []
        mm = MasterMemory(data)
        lab = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
        out = []
        for r in mm.table('HomeIllustrationMaster'):
            hid = str(r[0])
            need = [n for n in rows if HOME_ASSET.search(n) and tok(hid).search(n) and not n.startswith('sound/')]
            out.append({'id': hid, 'name': lab.get(f'HomeIllustrationName_{hid}') or hid,
                        'voice': self.home_has_voice(hid, rows),
                        'downloaded': bool(need) and all(self._file_ok(rows[n]) for n in need)})
        return out

    def quiet_effective(self):
        """实际生效的“关掉入场立绘”的卡（必须同时选了卡面异画）。"""
        art = {int(x) for x in self.card_art}
        return sorted(int(c) for c in self.card_quiet if int(c) in art)

    def card_style_list(self):
        """有卡牌风格的卡：[{id: 普通卡 ID, name, also: [一起换的同组卡名], origTex: 原卡面贴图,
        styles: [{sid, sids, name, tex, darkGold, downloaded}]}]。
        CardStyleResource 列：[0]StyleId [1]CardId [2]CardResourceId [3]CardTextId [4]FrameId [5]StyleEffectId。
        - 同一张卡有两个风格插画相同、只是 FrameId 不同（101 = 暗金框）：合并成一个选项，标上 darkGold。
          卡框由服务器上“你装备的风格”决定，本工具只能换插画，所以两个选项效果一样。
        - 激奏/纹章等和原卡共用同一组风格的卡：并进原卡那一条（选风格时本来就一起换）。
        - 卡面资源不一定有自己的贴图（激奏版就借原卡的），贴图 ID 查 CardResourceMaster 第 3 列。"""
        rows = self._rows()
        mrow = rows.get(MASTER_NAME)
        data = self._read_orig(mrow) if mrow else None
        if not data:
            return []
        mm = MasterMemory(data)
        cm = {r[0]: r for r in mm.table('CardMaster')}
        lab = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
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
        只列普通卡和衍生卡（1/9 开头、FoilType 0、有自己的贴图）；共用同一张贴图的卡（激奏版等）并成一条。"""
        rows = self._rows()
        mrow = rows.get(MASTER_NAME)
        data = self._read_orig(mrow) if mrow else None
        if not data:
            return {'cards': [], 'classes': {}}
        mm = MasterMemory(data)
        cm = {r[0]: r for r in mm.table('CardMaster')}
        bcm = {r[0]: r for r in mm.table('BaseCardMaster')}
        crm = {r[0]: r for r in mm.table('CardResourceMaster')}
        lab = {r[0]: r[1] for r in mm.table('MasterTextLabel')}
        classes = {str(i): lab.get(f'ClassName_{i:04d}') or f'职业 {i}' for i in sorted({b[2] for b in bcm.values()})}
        if classes.get('5', '').startswith('职业'):
            classes['5'] = '夜魔'
        seen, out = {}, []
        for cid in sorted(cm):
            r = cm[cid]
            if r[5] != 0 or str(cid)[0] not in '19' or r[6] != cid:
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
                 'token': str(cid)[0] == '9', 'voice': bool(res[38]), 'also': [],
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
            # 多线程分段估算 LZMA 大小（几秒 → 1 秒）；估算放得下才真正压一次
            est = estimate_lzma_size(UnityPy.load(out).file.save(packer='none'))
            base = est
            if est <= size * 1.02:
                if progress:
                    progress(k, total, f'{short(name)}：正在压缩')
                lz = UnityPy.load(out).file.save(packer='lzma')
                if len(lz) <= size:
                    return lz + b'\x00' * (size - len(lz))
                base = len(lz)
        except Exception:
            return None
        scale = min(0.95, math.sqrt(size * 0.9 / max(1, base)))
        for attempt in range(6):
            if scale < 0.2:
                break
            _check(cancel)
            if progress:
                progress(k, total, f'{short(name)}：纹理缩小到 {scale:.0%} 并重新编码')
            try:
                small = shrink_bundle(out, scale)
            except Exception as ex:
                report.append(f'{short(name)} 缩小纹理失败：{ex}')
                return None
            cand = small if len(small) <= size else UnityPy.load(small).file.save(packer='lzma')
            if len(cand) <= size:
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
        patch = self._code_patch()
        if self.uses_foil_code() and any(st['state'] in ('orig', 'partial') for st in patch.status(self.data_dir)):
            return True, '游戏更新了代码文件，卡面异画需要重新替换一次'
        if self.home_voice_map(want) and any(st['home'] in ('orig', 'partial') for st in patch.status(self.data_dir)):
            return True, '游戏更新了代码文件，主页插画的语音需要重新替换一次'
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
