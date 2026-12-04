"""第三方主战者 Mod 自动扫描、识别、存储与加载模块。

支持自动识别以下常见格式的第三方主战者 Mod（文件夹或 .zip 压缩包）：
1. 游戏 `dat` 缓存哈希文件（26 位 Base32 名字，如 `A7B...`，明文或按游戏 `meta` XOR 密钥加密过的都能自动识别解密）；
2. 标准资源路径或还原后的目录文件（如 `Prefabs/LeaderSkin/class_101111`、`UI/ClassChar/...`、`sound/Windows/d/.../dx_btl_101111.pck`）；
3. 任意改名/扁平放置的 UnityFS AssetBundle（通过 `AssetBundle.m_Container` 虚拟路径与包内对象反查原资源名和来源皮肤 ID）及 Wwise `.pck` 语音/音效包。
"""
import hashlib
import io
import json
import os
import re
import shutil
import time
import zipfile

import UnityPy

from .crypto import xor_file

HASH_NAME_RE = re.compile(r'^[A-Z2-7]{26}$')
NUM_ID_RE = re.compile(r'(?<!\d)(\d{4,6})(?!\d)')
PCK_RE = re.compile(
    r'^(?:dx_btl|dx_fesbattle_button|dx_fesbattle_npc|dx_home|fx_evo|fx_mt_cl|'
    r'bg_oneshot_home|bg_oneshot_home02|bg_loop_home)_(\d+)\.pck$',
    re.IGNORECASE,
)
SKIP_EXTS = ('.txt', '.md', '.ini', '.cfg', '.log', '.url', '.lnk', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.json')
STRIP_PREFIXES = (
    'assets/_wizard2resources/',
    'persistent/dat/',
    'persistent/',
    'dat/',
)
BUNDLE_EXTS = ('.prefab', '.bundle', '.unity3d', '.bytes', '.asset', '.mat', '.png', '.tga', '.wav', '.ogg')
CONTAINER_EXTS = ('.prefab', '.bytes', '.png', '.jpg', '.tga', '.mat', '.asset', '.controller', '.anim', '.playable')

MOD_PREFIX = 'mod:'


def sha1_hex(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def norm_mod_id(v) -> str:
    s = str(v or '').strip()
    if s.startswith(MOD_PREFIX):
        s = s[len(MOD_PREFIX):]
    return re.sub(r'[^A-Za-z0-9_-]', '', s)


def _valid_unityfs(raw: bytes) -> bool:
    if raw[:7] != b'UnityFS':
        return False
    try:
        env = UnityPy.load(raw)
        got = False
        for o in env.objects:
            if o.type.name in ('AssetBundle', 'Texture2D', 'TextAsset', 'Sprite'):
                o.read()
                got = True
                break
        if not got:
            return bool(env.objects)
        return True
    except Exception:
        return False


def _valid_pck(raw: bytes) -> bool:
    if raw[:4] != b'AKPK':
        return False
    try:
        from . import wwise
        p = wwise.Pck(raw)
        if not p.banks and not p.sounds and not p.exts:
            return False
        for b in p.banks:
            if len(b['payload']) < 8 or b['payload'][:4] != b'BKHD':
                return False
        return True
    except Exception:
        return False


def _try_decrypt_with_row(raw: bytes, r: dict):
    """对前 256 字节明文的缓存文件区分真正明文还是按 row['e'] XOR 加密。返回 (plain, fmt) 或 (None, None)。"""
    e = r.get('e', 0)
    candidates = [(raw, _magic_kind(raw))]
    if e:
        dec = xor_file(raw, e)
        candidates.append((dec, _magic_kind(dec)))
    # 注意先检验解密后是否完整合法（UnityFS 前 256 字节总是明文）
    for buf, fmt in (candidates if not e else [candidates[1], candidates[0]]):
        if fmt == 'UnityFS' and _valid_unityfs(buf):
            return buf, 'UnityFS'
        if fmt == 'AKPK' and _valid_pck(buf):
            return buf, 'AKPK'
        if fmt == 'CRID':
            return buf, 'CRID'
    return None, None


def _magic_kind(raw: bytes):
    if raw[:7] == b'UnityFS':
        return 'UnityFS'
    if raw[:4] == b'AKPK':
        return 'AKPK'
    if raw[:4] == b'CRID':
        return 'CRID'
    return None


def _clean_rel(rel: str) -> str:
    p = rel.replace('\\', '/').strip().lstrip('/')
    low = p.lower()
    for pre in STRIP_PREFIXES:
        idx = low.find(pre)
        if idx >= 0:
            p = p[idx + len(pre):]
            break
    return p.lstrip('/')


def _match_rows_path(cand: str, rows: dict, rows_low: dict):
    """尝试把一个相对/容器路径匹配到游戏 meta 的规范资产名 rows[n]。"""
    c = _clean_rel(cand)
    variants = [c]
    for ext in BUNDLE_EXTS:
        if c.lower().endswith(ext):
            variants.append(c[:-len(ext)])
    for v in variants:
        if v in rows:
            return v
        if v.lower() in rows_low:
            return rows_low[v.lower()]
        # 路径包含多级多余父目录时尝试裁剪前几段
        parts = v.split('/')
        for i in range(1, len(parts)):
            sub = '/'.join(parts[i:])
            if sub in rows:
                return sub
            if sub.lower() in rows_low:
                return rows_low[sub.lower()]
    return None


def _probe_unityfs(raw: bytes, rows: dict, rows_low: dict, asset_any, tok_fn, categorize_fn):
    """读取 UnityFS 包内 AssetBundle 容器路径及核心资源名，反查对应的游戏逻辑路径及来源 ID。"""
    try:
        env = UnityPy.load(raw)
    except Exception:
        return None, None, None
    cands = []
    ab_names = []
    obj_names = []
    for o in env.objects:
        t = o.type.name
        if t == 'AssetBundle':
            try:
                ab = o.read_typetree()
                an = ab.get('m_AssetBundleName') or ''
                if an:
                    ab_names.append(str(an))
                for item in (ab.get('m_Container') or ()):
                    if isinstance(item, (list, tuple)) and item:
                        cands.append(str(item[0]))
                    elif isinstance(item, dict) and item.get('first'):
                        cands.append(str(item['first']))
            except Exception:
                pass
        elif t in ('TextAsset', 'Texture2D', 'GameObject'):
            try:
                d = o.read()
                nm = getattr(d, 'm_Name', '') or ''
                if nm:
                    obj_names.append((t, str(nm)))
            except Exception:
                pass

    # 1) 优先用容器内虚拟路径与 AssetBundleName 精准命中 rows
    for c in ab_names + cands:
        hit = _match_rows_path(c, rows, rows_low)
        if hit and asset_any.search(hit):
            m = NUM_ID_RE.search(hit)
            return hit, (m.group(1) if m else None), categorize_fn(hit)

    # 2) 通过容器内路径前缀剥离并匹配资产模式
    for c in cands:
        cl = _clean_rel(c)
        for ext in CONTAINER_EXTS:
            if cl.lower().endswith(ext):
                cl = cl[:-len(ext)]
                break
        if cl in rows:
            m = NUM_ID_RE.search(cl)
            return cl, (m.group(1) if m else None), categorize_fn(cl)

    # 3) 通过 TextAsset / Texture2D 命名猜测（例如 class_101111.skel / utx_pict_leader_101111_00）
    for t, nm in obj_names:
        base = nm.split('.')[0]
        m = NUM_ID_RE.search(base)
        if not m:
            continue
        sid = m.group(1)
        if t == 'TextAsset' and nm.endswith('.skel'):
            if base.startswith('class_'):
                guess = f'Prefabs/LeaderSkin/{base}'
                if guess in rows:
                    return guess, sid, categorize_fn(guess)
            if base.startswith('vs_'):
                guess = f'Prefabs/LeaderSkin/{base}'
                if guess in rows:
                    return guess, sid, categorize_fn(guess)
            if base.startswith('hi_'):
                guess = f'Prefabs/UI/HomeIllustration/{base}'
                if guess in rows:
                    return guess, sid, categorize_fn(guess)
        # 在 rows 里找末段刚好等于 base 的资产
        suffix = '/' + base
        for rname in rows:
            if rname.endswith(suffix) and asset_any.search(rname):
                return rname, sid, categorize_fn(rname)

    return None, None, None


def _identify_asset(rel: str, raw: bytes, rows: dict, rows_low: dict, by_hashes: list, asset_any, categorize_fn):
    """识别单个第三方 Mod 文件，返回 (logic_name, orig_id, cat, plain_bytes, fmt) 或 None。"""
    base = os.path.basename(rel)
    base_up = base.upper()

    # 1) 26 位 Base32 游戏 dat 哈希文件（依次查当前游戏 meta 与跨服备用 meta）
    if HASH_NAME_RE.fullmatch(base_up):
        for bh in by_hashes:
            r = bh.get(base_up)
            if not r:
                continue
            plain, fmt = _try_decrypt_with_row(raw, r)
            if plain is not None:
                n = r['n']
                m = NUM_ID_RE.search(n)
                return n, (m.group(1) if m else None), categorize_fn(n), plain, fmt

    fmt = _magic_kind(raw)
    if fmt is None:
        return None
    if fmt == 'UnityFS' and not _valid_unityfs(raw):
        return None
    if fmt == 'AKPK' and not _valid_pck(raw):
        return None

    # 2) 按相对路径/文件名匹配游戏 rows
    hit = _match_rows_path(rel, rows, rows_low)
    if hit and asset_any.search(hit):
        m = NUM_ID_RE.search(hit)
        return hit, (m.group(1) if m else None), categorize_fn(hit), raw, fmt

    # 3) Wwise .pck 文件名匹配（如 dx_btl_101111.pck）
    if fmt == 'AKPK':
        pm = PCK_RE.match(base)
        if pm:
            sid = pm.group(1)
            suffix = '/' + base.lower()
            cands = [n for n in rows if n.lower().endswith(suffix) and asset_any.search(n)]
            if cands:
                cands.sort(key=lambda x: (0 if 'japanese' in x.lower() else 1, x))
                n = cands[0]
                return n, sid, categorize_fn(n), raw, fmt

    # 4) UnityFS 深度探针
    if fmt == 'UnityFS':
        n, sid, cat = _probe_unityfs(raw, rows, rows_low, asset_any, None, categorize_fn)
        if n and sid:
            return n, sid, cat, raw, fmt

    return None


def _extract_thumb(assets: list, cache_assets_dir: str, out_path: str):
    """尝试从已导入的 Mod 资产中提取一张预览图（优先缩略图/立绘/对战图/模型最大纹理）。"""
    from PIL import Image
    priority = (
        'UI/LeaderSkinThumbnail/',
        'UI/ClassChar/',
        'Battle/Textures/LeaderSkinVs/',
        'UI/ArtCollection/',
        'Prefabs/LeaderSkin/vs_',
        'Prefabs/LeaderSkin/class_',
    )

    def rank(a):
        n = a['orig_name']
        for i, p in enumerate(priority):
            if n.startswith(p):
                return (i, a['size'])
        return (len(priority), -a['size'])

    for a in sorted(assets, key=rank):
        if a['format'] != 'UnityFS':
            continue
        fp = os.path.join(cache_assets_dir, a['file'])
        try:
            with open(fp, 'rb') as f:
                env = UnityPy.load(f.read())
            texs = [o.read() for o in env.objects if o.type.name == 'Texture2D']
            if not texs:
                continue
            tex = max(texs, key=lambda t: t.m_Width * t.m_Height)
            im = tex.image.convert('RGBA')
            im.thumbnail((360, 360), Image.LANCZOS)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            try:
                im.save(out_path, 'WEBP', quality=88, method=2)
                return os.path.basename(out_path)
            except Exception:
                png_path = os.path.splitext(out_path)[0] + '.png'
                im.save(png_path, 'PNG', compress_level=4)
                return os.path.basename(png_path)
        except Exception:
            continue
    return ''


def _collect_archive_dir(src_path: str):
    """若 src_path 是 .7z / .rar 压缩包，尝试通过本机 7z.exe 解压到临时目录；返回 (目录路径, 临时目录或None)。"""
    import subprocess
    import tempfile
    low = src_path.lower()
    if not low.endswith(('.7z', '.rar')):
        return None, None
    exe7 = next((p for p in (
        shutil.which('7z'),
        r'C:\Program Files\7-Zip\7z.exe',
        r'C:\Program Files (x86)\7-Zip\7z.exe',
    ) if p and os.path.isfile(p)), None)
    if not exe7:
        raise ValueError('当前环境未安装 7-Zip，请先把 .rar/.7z 解压成文件夹或重新打包成 .zip 后再导入')
    td = tempfile.mkdtemp(prefix='svmod_ext_')
    res = subprocess.run([exe7, 'x', '-y', f'-o{td}', src_path], capture_output=True, text=True,
                         encoding='mbcs', errors='replace',
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if res.returncode != 0:
        shutil.rmtree(td, ignore_errors=True)
        raise ValueError('解压 Mod 压缩包失败（如果压缩包有密码请先手动解压成文件夹再导入）')
    return td, td


def scan_and_import(src_path: str, mods_dir: str, rows: dict, asset_any, categorize_fn,
                    name: str = None, extra_rows: list = None):
    """自动扫描第三方 Mod 文件夹或压缩包（.zip / 本机有7z时支持 .7z/.rar），识别其全部资产并导入到 mods_dir。
    返回保存后的 manifest 字典。无可用 Mod 资源时抛出 ValueError。"""
    src_path = os.path.abspath(src_path)
    if not os.path.exists(src_path):
        raise ValueError(f'路径不存在：{src_path}')

    rows_low = {k.lower(): k for k in rows}
    by_hashes = [{r['h'].upper(): r for r in rows.values()}]
    for er in (extra_rows or ()):
        if isinstance(er, dict) and er:
            by_hashes.append({r['h'].upper(): r for r in er.values()})

    entries = []
    default_name = name
    ext_tmp = None
    scan_root = src_path
    if os.path.isfile(src_path) and not zipfile.is_zipfile(src_path):
        ext_dir, ext_tmp = _collect_archive_dir(src_path)
        if ext_dir:
            scan_root = ext_dir
            default_name = default_name or os.path.splitext(os.path.basename(src_path))[0] or '第三方Mod'

    try:
        if os.path.isdir(scan_root):
            default_name = default_name or os.path.basename(src_path.rstrip('\\/')) or '第三方Mod'
            for dp, _, fns in os.walk(scan_root):
                for fn in fns:
                    fp = os.path.join(dp, fn)
                    rel = os.path.relpath(fp, scan_root).replace('\\', '/')
                    if rel.lower().startswith('__macosx/'):
                        continue
                    if os.path.getsize(fp) == 0:
                        continue
                    low = fn.lower()
                    if '.' in fn and os.path.splitext(low)[1] in SKIP_EXTS and not HASH_NAME_RE.fullmatch(fn.upper()):
                        continue
                    with open(fp, 'rb') as f:
                        entries.append((rel, f.read()))
        elif zipfile.is_zipfile(scan_root):
            default_name = default_name or os.path.splitext(os.path.basename(src_path))[0] or '第三方Mod'
            with zipfile.ZipFile(scan_root, 'r') as zf:
                for zi in zf.infolist():
                    if zi.is_dir() or zi.file_size <= 0:
                        continue
                    rel = zi.filename.replace('\\', '/').lstrip('/')
                    if rel.lower().startswith('__macosx/'):
                        continue
                    bn = os.path.basename(rel)
                    if '.' in bn and os.path.splitext(bn.lower())[1] in SKIP_EXTS and not HASH_NAME_RE.fullmatch(bn.upper()):
                        continue
                    entries.append((rel, zf.read(zi.filename)))
        else:
            raise ValueError('请选择第三方 Mod 的文件夹或 .zip / .7z / .rar 压缩包')
    finally:
        if ext_tmp:
            shutil.rmtree(ext_tmp, ignore_errors=True)

    if not entries:
        raise ValueError('没有在里面找到任何有效的模型、图片或音频文件')

    matched, unmatched = [], []
    seen_orig = set()
    digest = hashlib.sha1()

    for rel, raw in sorted(entries, key=lambda x: x[0]):
        res = _identify_asset(rel, raw, rows, rows_low, by_hashes, asset_any, categorize_fn)
        if not res:
            unmatched.append(rel)
            continue
        orig_name, sid, cat, plain, fmt = res
        if not sid:
            unmatched.append(rel)
            continue
        if orig_name in seen_orig:
            continue
        seen_orig.add(orig_name)
        fhash = sha1_hex(plain)
        digest.update(orig_name.encode('utf-8') + b':' + fhash.encode('ascii') + b'\n')
        matched.append({
            'rel': rel,
            'orig_name': orig_name,
            'orig_id': str(sid),
            'cat': cat,
            'format': fmt,
            'size': len(plain),
            'sha1': fhash,
            '_bytes': plain,
        })

    if not matched:
        raise ValueError(f'扫描了 {len(entries)} 个文件，但没有识别出影之诗主战者资源'
                         + (f'（例如：{", ".join(unmatched[:4])}）' if unmatched else ''))

    mod_id = 'm_' + digest.hexdigest()[:12]
    mod_root = os.path.join(mods_dir, mod_id)
    files_dir = os.path.join(mod_root, 'files')
    os.makedirs(files_dir, exist_ok=True)

    # 统计出现最多的主来源 ID（优先取 class_<id> 的 ID）
    id_counts = {}
    class_id = None
    cats = {}
    stored_assets = {}
    thumb_list = []
    for item in matched:
        sid = item['orig_id']
        id_counts[sid] = id_counts.get(sid, 0) + 1
        if item['orig_name'] == f'Prefabs/LeaderSkin/class_{sid}':
            class_id = sid
        cats[item['cat']] = cats.get(item['cat'], 0) + 1
        out_name = item['sha1'][:16] + '_' + re.sub(r'[^A-Za-z0-9_.-]', '_', os.path.basename(item['orig_name']))
        out_fp = os.path.join(files_dir, out_name)
        if not os.path.isfile(out_fp):
            tmp = out_fp + '.tmp'
            with open(tmp, 'wb') as f:
                f.write(item['_bytes'])
            os.replace(tmp, out_fp)
        rec = {
            'file': out_name,
            'orig_name': item['orig_name'],
            'orig_id': sid,
            'cat': item['cat'],
            'format': item['format'],
            'size': item['size'],
            'sha1': item['sha1'],
            'source_rel': item['rel'],
        }
        stored_assets[item['orig_name']] = rec
        thumb_list.append(rec)

    orig_id = class_id or max(id_counts, key=lambda k: id_counts[k])
    thumb_file = _extract_thumb(thumb_list, files_dir, os.path.join(mod_root, 'thumb.webp'))

    manifest = {
        'id': mod_id,
        'name': str(default_name)[:60],
        'orig_id': orig_id,
        'orig_ids': sorted(id_counts.keys()),
        'cats': cats,
        'asset_count': len(stored_assets),
        'unmatched': unmatched[:40],
        'unmatched_count': len(unmatched),
        'assets': stored_assets,
        'thumb': thumb_file,
        'made': time.strftime('%Y-%m-%d %H:%M:%S'),
        'sha1': digest.hexdigest(),
    }
    mpath = os.path.join(mod_root, 'manifest.json')
    with open(mpath + '.tmp', 'w', encoding='utf-8') as fp:
        json.dump(manifest, fp, ensure_ascii=False, indent=1)
    os.replace(mpath + '.tmp', mpath)
    return manifest


def list_mods(mods_dir: str) -> list:
    if not os.path.isdir(mods_dir):
        return []
    out = []
    for entry in sorted(os.listdir(mods_dir)):
        mp = os.path.join(mods_dir, entry, 'manifest.json')
        if os.path.isfile(mp):
            try:
                with open(mp, encoding='utf-8') as fp:
                    m = json.load(fp)
                if m.get('id') and isinstance(m.get('assets'), dict):
                    out.append(m)
            except Exception:
                pass
    out.sort(key=lambda m: m.get('made', ''), reverse=True)
    return out


def load_mod(mods_dir: str, mod_id: str):
    mid = norm_mod_id(mod_id)
    if not mid:
        return None
    mp = os.path.join(mods_dir, mid, 'manifest.json')
    if not os.path.isfile(mp):
        return None
    try:
        with open(mp, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return None


def read_mod_asset(mods_dir: str, mod_id: str, rec: dict):
    mid = norm_mod_id(mod_id)
    fp = os.path.join(mods_dir, mid, 'files', rec['file'])
    if not os.path.isfile(fp):
        return None
    with open(fp, 'rb') as f:
        return f.read()


def thumb_path(mods_dir: str, mod_id: str):
    m = load_mod(mods_dir, mod_id)
    if not m or not m.get('thumb'):
        return None
    p = os.path.join(mods_dir, m['id'], m['thumb'])
    return p if os.path.isfile(p) else None


def rename_mod(mods_dir: str, mod_id: str, new_name: str):
    m = load_mod(mods_dir, mod_id)
    if not m:
        raise ValueError('找不到这个第三方 Mod')
    m['name'] = str(new_name).strip()[:60] or m['name']
    mp = os.path.join(mods_dir, m['id'], 'manifest.json')
    with open(mp + '.tmp', 'w', encoding='utf-8') as fp:
        json.dump(m, fp, ensure_ascii=False, indent=1)
    os.replace(mp + '.tmp', mp)
    return m


def delete_mod(mods_dir: str, mod_id: str):
    mid = norm_mod_id(mod_id)
    if not mid:
        return
    p = os.path.join(mods_dir, mid)
    if os.path.isdir(p):
        shutil.rmtree(p, ignore_errors=True)
