"""手机版「诊断」：一键生成只读的排查报告（不改动任何文件，最后另存一份到 下载/）。

用于不连电脑时排查：
- 120 帧不生效：游戏到底加载哪份热更新代码（Hotfix 目录树、所有 version_*.txt、每份代码的帧率补丁状态、系统日志）；
- 皮肤图片不显示：实际导出一张图片，记下完整报错，以及解码库 / WebP 支持情况。
"""
import io
import os
import posixpath
import re
import time
import traceback

from svmobile import GameFs, gopen, glist

SD = '/storage/emulated/0'
OUT_DIR = SD + '/Download'
MAX_TREE_LINES = 400
MAX_REPORT = 300_000          # 分享时文本太大会失败


def _tree(root):
    """root 下所有条目：[(相对路径, 是否目录, 大小, 修改时间毫秒)]；目录不存在返回 None。"""
    if GameFs.list(root) is None:
        return None
    fd = GameFs.listTreeFd(root)
    if fd < 0:
        return None
    out = []
    with os.fdopen(fd, 'r', encoding='utf-8') as fp:
        for line in fp:
            kind, size, mtime, rel = line.rstrip('\n').split('\t', 3)
            out.append((rel, kind == 'd', int(size), int(mtime)))
    return out


def _t(ms):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ms / 1000)) if ms else '?'


def _read_small(path, limit=4096):
    with gopen(path) as fp:
        return fp.read(limit)


def _section(lines, title):
    lines += ['', '=' * 8 + ' ' + title + ' ' + '=' * 8]


def _basic(lines, backend):
    from svwb_skinswap import server
    _section(lines, '基本信息')
    lines.append(f'时间：{time.strftime("%Y-%m-%d %H:%M:%S")}')
    lines.append(f'工具核心版本：v{server.VERSION}')
    try:
        from java import jclass
        B = jclass('android.os.Build')
        V = jclass('android.os.Build$VERSION')
        lines.append(f'设备：{B.MANUFACTURER} {B.MODEL}（安卓 {V.RELEASE}，SDK {V.SDK_INT}）')
    except Exception as ex:
        lines.append(f'设备：读不了（{ex}）')
    try:
        lines.append(f'文件服务：{GameFs.whoami()}')
    except Exception as ex:
        lines.append(f'文件服务：{ex}')
    if backend is not None:
        lines.append(f'当前游戏目录：{backend.cfg.get("game_dir", "")}')
        lines.append(f'游戏目录错误：{backend.game_error or "无"}')


def _packages():
    """Android/data 下和影之诗有关的包名（各用户）。"""
    from svapp import PKG_WORDS
    out = []
    users = ['0']
    try:
        users += sorted({n for d, _, _, n in (glist('/storage/emulated') or []) if d and n.isdigit() and n != '0'})
    except Exception:
        pass
    for u in users:
        for d, _, _, n in (glist(f'/storage/emulated/{u}/Android/data') or []):
            if d and PKG_WORDS.search(n):
                out.append((u, n))
    return out


def _hotfix(lines, pkgs):
    from svwb_skinswap import fps
    _section(lines, '热更新代码（120 帧补丁改的是这里）')
    code_dirs = []
    for u, pkg in pkgs:
        for top in ('Android/data', 'Android/obb', 'Android/media'):
            root = f'/storage/emulated/{u}/{top}/{pkg}'
            tree = _tree(root)
            if tree is None:
                continue
            hot = [e for e in tree if 'hotfix' in e[0].lower()]
            vers = [e for e in tree if not e[1] and re.match(r'(?i)version_.*\.txt$', posixpath.basename(e[0]))]
            lines.append(f'-- {root}：共 {len(tree)} 项，名字含 Hotfix 的 {len(hot)} 项')
            for rel, is_dir, size, mtime in hot[:MAX_TREE_LINES]:
                lines.append(f'   {"[目录]" if is_dir else f"{size:>10}"}  {_t(mtime)}  {rel}')
            if len(hot) > MAX_TREE_LINES:
                lines.append(f'   ……还有 {len(hot) - MAX_TREE_LINES} 项没列出')
            for rel, _, size, mtime in vers:
                try:
                    txt = _read_small(f'{root}/{rel}').decode('utf-8', 'replace').strip()
                except Exception as ex:
                    txt = f'读不了：{ex}'
                lines.append(f'   版本文件 {rel}（{_t(mtime)}）：{txt[:200]}')
            for rel, is_dir, _, _ in tree:
                if not is_dir and posixpath.basename(rel) == 'Application.bytes':
                    code_dirs.append(f'{root}/{posixpath.dirname(rel)}')
    lines.append('')
    lines.append('各份代码的帧率状态（120 = 已打补丁，60 = 原版）：')
    if not code_dirs:
        lines.append('   没有找到 Application.bytes')
    try:
        man = fps._load_manifest()
    except Exception:
        man = {}
    for d in code_dirs:
        st = []
        for n in fps.TARGETS:
            try:
                enc = fps.gamefs.FS.read(f'{d}/{n}.bytes')
                plain = bytes(fps.xor_head(enc))
                h = fps.sha1(enc)
                rec = man.get(f'{d}/{n}.bytes') or man.get(os.path.join(d, n + '.bytes')) or {}
                tag = ('= 工具打补丁后的' if h == rec.get('new_sha1') else '= 工具记下的原版' if h == rec.get('orig_sha1')
                       else '（工具没有记录）' if not rec else '（和工具记录的都不一样：被游戏换过）')
                st.append(f'{n}={fps.state_of(n, plain)} 哈希 {h[:12]} {tag}')
            except Exception as ex:
                st.append(f'{n}=认不出（{ex}）')
        lines.append(f'   {d}：')
        lines += [f'      {x}' for x in st]
    if man:
        lines.append('工具的 120 帧记录（改之前 → 改之后的哈希，改的时间）：')
        for k, v in man.items():
            if isinstance(v, dict):
                lines.append(f'   {k}：{str(v.get("orig_sha1"))[:12]} → {str(v.get("new_sha1"))[:12]}，{v.get("time")}')


def _fps_tool(lines, backend):
    from svwb_skinswap import fps
    _section(lines, '工具里看到的 120 帧状态')
    gd = backend.cfg.get('game_dir') if backend is not None else None
    if not gd:
        lines.append('没有游戏目录')
        return
    try:
        st = fps.status(gd)
        lines.append(f'实际加载的那份：{st["state"]}，版本 {st["version"]}，错误：{st["error"] or "无"}')
        for c in st['copies']:
            if 'apk_version' in c:
                apk = c.get('apk_version')
                lines.append(f'   安装包自带的代码版本：{fps.ver_str(apk) if apk else "读不到"}'
                             f'{"（热更新不比它新，游戏会加载安装包里的原版代码）" if c.get("shadowed") else ""}')
            lines.append(f'   {c["kind"]} {c["path"]} 版本 {fps.ver_str(c["version"])} 状态 {c["state"]}'
                         f'{"（工具认为游戏加载这份）" if c.get("active") else ""} {c.get("files")}')
    except Exception as ex:
        lines.append(f'读不了：{ex!r}')


def _images(lines, backend):
    _section(lines, '皮肤图片导出测试')
    for mod in ('PIL', 'UnityPy', 'texture2ddecoder', 'etcpak', 'astc_encoder'):
        try:
            m = __import__(mod)
            lines.append(f'{mod}：{getattr(m, "__version__", "可用")}')
        except Exception as ex:
            lines.append(f'{mod}：不可用（{ex!r}）')
    try:
        from PIL import features
        lines.append(f'WebP 支持：{features.check("webp")}')
    except Exception as ex:
        lines.append(f'WebP 支持：读不了（{ex}）')
    sw = getattr(backend, 'sw', None)
    if sw is None:
        lines.append('游戏目录没有载入，跳过')
        return
    lines.append(f'工具记下的最近一次图片错误：{getattr(sw, "last_image_error", None) or "无"}')
    try:
        from svwb_skinswap.core import IMAGE_KINDS
        import UnityPy
        rows = sw._rows()
        skins = [s for s in (backend.skins or []) if s.get('downloaded')][:3]
        if not skins:
            lines.append(f'皮肤列表里没有已下载的皮肤（共 {len(backend.skins or [])} 个）')
        for s in skins:
            for tpl, _ in IMAGE_KINDS.get('thumb', [])[:1]:
                name = tpl.format(id=s['id'])
                row = rows.get(name)
                step = '找资源'
                try:
                    if not row:
                        lines.append(f'   {name}：资源索引里没有')
                        continue
                    step = '检查文件'
                    ok = sw._file_ok(row)
                    step = '读文件'
                    data = sw._read_orig(row)
                    if data is None:
                        lines.append(f'   {name}：读不到原文件（文件大小对不上？file_ok={ok}）')
                        continue
                    step = '解析资源包'
                    env = UnityPy.load(data)
                    tex = next(o.read() for o in env.objects if o.type.name == 'Texture2D')
                    step = f'解码贴图（{tex.m_Width}x{tex.m_Height} 格式 {tex.m_TextureFormat}）'
                    img = tex.image.convert('RGBA')
                    ext, fmt, opts = sw._img_fmt()
                    step = f'存 {fmt}'
                    bio = io.BytesIO()
                    img.save(bio, fmt, **opts)
                    lines.append(f'   {name}：成功（{tex.m_Width}x{tex.m_Height} 格式 {tex.m_TextureFormat}，{fmt} {len(bio.getvalue())} 字节）')
                except Exception as ex:
                    lines.append(f'   {name}：在「{step}」这步失败：{ex!r}')
                    lines += ['      ' + x for x in traceback.format_exc().strip().splitlines()[-12:]]
    except Exception as ex:
        lines.append(f'测试本身出错：{ex!r}')


def _image_kinds(lines, backend):
    """界面上所有预览图都走 /img/<种类>/<编号>：每种挑一个实际存在的资源，
    先在工具内部导出一次（看导出这步的报错），再经 App 自己的网页服务请求一次（看界面能不能拿到）。"""
    import tempfile
    import urllib.request
    _section(lines, '各种预览图（皮肤、卡面、主页插画…）')
    sw = getattr(backend, 'sw', None)
    if sw is None:
        lines.append('游戏目录没有载入，跳过')
        return
    from svwb_skinswap.core import IMAGE_KINDS
    rows = sw._rows()
    port = getattr(backend, 'port', None)
    tmp = tempfile.mkdtemp(prefix='svdiag_img_')
    for kind in ('thumb', 'card', 'home', 'art', 'deck', 'vs'):
        srcs = IMAGE_KINDS.get(kind) or []
        found = None
        for tpl, _ in srcs:
            pat = re.compile(re.escape(tpl).replace(re.escape('{id}'), r'(\d+)') + '$')
            for name in rows:
                m = pat.match(name)
                if m and sw._file_ok(rows[name]):
                    found = (m.group(1), name)
                    break
            if found:
                break
        if not found:
            lines.append(f'   {kind}：没有找到已下载的资源')
            continue
        sid, name = found
        sw.last_image_error = None
        t0 = time.time()
        try:
            p = sw.export_image(kind, sid, tmp)
            res = f'导出成功（{os.path.getsize(p)} 字节，{time.time() - t0:.1f} 秒）' if p else '导出失败'
        except Exception as ex:
            p, res = None, f'导出时出错：{ex!r}'
        lines.append(f'   {kind} {sid}（{name}）：{res}')
        err = getattr(sw, 'last_image_error', None)
        if not p and err:
            lines += ['      ' + x for x in err.strip().splitlines()[-14:]]
        if port:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/img/{kind}/{sid}', timeout=60) as r:
                    body = r.read()
                    lines.append(f'      网页服务：HTTP {r.status}，{r.headers.get("Content-Type")}，{len(body)} 字节，'
                                 f'开头 {body[:12]!r}')
            except Exception as ex:
                lines.append(f'      网页服务：请求失败 {ex!r}')
    if not port:
        lines.append('   （没拿到网页服务的端口，跳过网页服务测试）')


def _game_dirs(lines, backend):
    """游戏数据目录前两层的概况：确认资源、热更新代码实际放在哪。"""
    _section(lines, '游戏数据目录概况（前两层）')
    gd = backend.cfg.get('game_dir') if backend is not None else None
    if not gd:
        lines.append('没有游戏目录')
        return
    tree = _tree(gd)
    if tree is None:
        lines.append(f'{gd}：读不了')
        return
    agg = {}
    for rel, is_dir, size, _ in tree:
        if is_dir:
            continue
        parts = rel.split('/')
        if len(parts) == 1:
            key = '（根目录下的文件）'
        elif parts[0] == 'dat' or len(parts) == 2:
            key = parts[0] + '/'                       # 资源缓存 dat/ 只汇总一行
        else:
            key = '/'.join(parts[:2]) + '/'
        n, s = agg.get(key, (0, 0))
        agg[key] = (n + (0 if is_dir else 1), s + (0 if is_dir else size))
    lines.append(f'{gd}：共 {len(tree)} 项')
    for k in sorted(agg)[:200]:
        n, s = agg[k]
        lines.append(f'   {n:>7} 个文件 {s / 1048576:>10.1f} MB  {k}')


def _logs(lines, backend):
    _section(lines, '工具日志（最后 60 条）')
    if backend is None:
        return
    for e in list(backend.logs)[-60:]:
        lines.append(f'[{e.get("level")}] {e.get("text", "")[:600]}')


def _system(lines, pkgs):
    _section(lines, '游戏版本和系统日志')
    for pkg in sorted({p for _, p in pkgs}):
        lines.append(str(GameFs.diag(pkg)).rstrip())


def report(backend=None):
    """生成报告文本，另存到 下载/影之诗工具箱诊断_时间.txt。返回 {'text', 'path'}。"""
    lines = ['影之诗工具箱 手机版 诊断报告（只读，没有改动任何文件）']
    pkgs = []
    for fn in (lambda: _basic(lines, backend),
               lambda: pkgs.extend(_packages()),
               lambda: lines.append('\n找到的相关应用：' + ('、'.join(f'{p}（用户 {u}）' for u, p in pkgs) or '没有')),
               lambda: _hotfix(lines, pkgs),
               lambda: _fps_tool(lines, backend),
               lambda: _images(lines, backend),
               lambda: _image_kinds(lines, backend),
               lambda: _game_dirs(lines, backend),
               lambda: _system(lines, pkgs),
               lambda: _logs(lines, backend)):
        try:
            fn()
        except Exception as ex:
            lines.append(f'（这一部分出错：{ex!r}）')
            lines += ['   ' + x for x in traceback.format_exc().strip().splitlines()[-6:]]
    text = '\n'.join(lines)
    if len(text) > MAX_REPORT:
        text = text[:MAX_REPORT] + '\n……（报告太长，后面截掉了）'
    path = f'{OUT_DIR}/影之诗工具箱诊断_{time.strftime("%Y%m%d-%H%M%S")}.txt'
    try:
        with gopen(path, 'wb') as fp:
            fp.write(text.encode('utf-8'))
    except Exception as ex:
        path = f'（没能存到下载文件夹：{ex}）'
    return {'text': text, 'path': path}
