"""手机版自检（开发用）：贴图编解码、UnityPy。可以用 adb 触发：
adb shell am start -n io.github.svtoolbox/.MainActivity --es run svtests.textures
结果写到 /sdcard/Android/data/io.github.svtoolbox/files/result.txt。"""
import math
import time


def _psnr(a, b):
    import PIL.ImageChops as C
    from PIL import ImageStat
    d = C.difference(a.convert('RGBA'), b.convert('RGBA'))
    mse = sum(v * v for v in ImageStat.Stat(d).rms) / 4
    return 99.0 if mse == 0 else 10 * math.log10(255 * 255 / mse)


def _sample(w, h):
    from PIL import Image, ImageDraw
    im = Image.new('RGBA', (w, h), (20, 20, 30, 255))
    dr = ImageDraw.Draw(im)
    for i in range(0, w, 32):
        dr.ellipse((i, i * h // w, i + 120, i * h // w + 120), fill=((i * 7) % 255, (i * 3) % 255, 200 - (i % 200), 255))
    dr.rectangle((w // 4, h // 4, w // 2, h // 2), fill=(250, 200, 40, 128))
    return im


def textures():
    import UnityPy
    from UnityPy.enums import TextureFormat as TF
    from UnityPy.export import Texture2DConverter as C
    lines = [f'UnityPy {UnityPy.__version__}']
    for size in (256, 1024, 2048):
        img = _sample(size, size)
        for fmt in (TF.ASTC_RGBA_6x6, TF.ASTC_RGB_8x8, TF.ETC2_RGBA8, TF.ETC_RGB4):
            t0 = time.time()
            data, f = C.image_to_texture2d(img, fmt)
            t1 = time.time()
            back = C.parse_image_data(data, size, size, f, (2021, 3, 0, 0), 0, None)
            t2 = time.time()
            ok = _psnr(img if 'RGBA' in fmt.name else img.convert('RGB').convert('RGBA'), back)
            lines.append(f'{size}x{size} {fmt.name}: 编码 {t1 - t0:.2f}s，解码 {t2 - t1:.2f}s，'
                         f'{len(data)} 字节，PSNR {ok:.1f} dB')
    return '\n'.join(lines)


def realtex(limit=6):
    """拿手机上已下载的真实卡面贴图：解密 → UnityPy 解码 → 原格式重新编码，看格式、耗时和大小。"""
    import os
    import sqlite3
    import UnityPy
    from UnityPy.export import Texture2DConverter as C
    from svmobile import GAME_DIR, GameFs, gopen
    from svwb_skinswap.crypto import xor_file
    if not GameFs.ready():
        return 'Shizuku 文件服务没启动（App 还没拿到 Shizuku 授权）'
    from com.chaquo.python import Python
    cache = str(Python.getPlatform().getApplication().getCacheDir())
    meta = os.path.join(cache, 'meta_copy')
    with gopen(f'{GAME_DIR}/meta') as fi, open(meta, 'wb') as fo:
        fo.write(fi.read())
    rows = sqlite3.connect(meta).execute(
        "select n,l,h,e from a where n like 'Assets/_Wizard2Resources/Card/Textures/%' "
        "or n like 'UI/ClassChar/%' or n like 'Prefabs/UI/HomeIllustration/hi_%'").fetchall()
    lines, n = [], 0
    for name, l, h, e in rows:
        p = f'{GAME_DIR}/dat/{h[:2]}/{h}'
        if GameFs.size(p) != l:
            continue
        t0 = time.time()
        with gopen(p) as fp:
            data = xor_file(fp.read(), e)
        env = UnityPy.load(data)
        for obj in env.objects:
            if obj.type.name != 'Texture2D':
                continue
            tex = obj.read()
            t1 = time.time()
            img = tex.image
            t2 = time.time()
            from UnityPy.enums import TextureFormat
            tf = TextureFormat(tex.m_TextureFormat)       # 新版 UnityPy 里这个字段是整数
            enc, fmt = C.image_to_texture2d(img, tf)
            t3 = time.time()
            lines.append(f'{name.rsplit("/", 1)[-1]} {tex.m_Width}x{tex.m_Height} {tf.name}: '
                         f'读+解密 {t1 - t0:.2f}s 解码 {t2 - t1:.2f}s 编码 {t3 - t2:.2f}s，'
                         f'原数据 {len(tex.image_data)} 新 {len(enc)} 字节'
                         f'{"" if len(enc) == len(tex.image_data) else "（大小不同）"}')
            break
        n += 1
        if n >= limit:
            break
    return '\n'.join(lines) or '没有找到已下载的贴图'


def core_smoke():
    """电脑版的 SkinSwapper 在手机上能不能跑：读资源索引、各个列表、主数据、代码补丁状态（只读）。"""
    import svfs
    from svmobile import GAME_DIR, GameFs
    if not GameFs.ready():
        return 'Shizuku 文件服务没启动（App 还没拿到 Shizuku 授权）'
    svfs.install()
    from com.chaquo.python import Python
    state = str(Python.getPlatform().getApplication().getFilesDir()) + '/state'
    from svwb_skinswap import hotfix
    from svwb_skinswap.core import SkinSwapper
    out = []
    t = time.time()
    s = SkinSwapper(GAME_DIR, state, log=lambda *a: None)
    out.append(f'SkinSwapper：persist={s.persist} data_dir={s.data_dir}（{time.time() - t:.1f}s）')
    t = time.time(); rows = s._rows(); out.append(f'资源索引 {len(rows)} 项（{time.time() - t:.1f}s）')
    t = time.time(); deps = s._deps(); out.append(f'依赖 {len(deps)} 项（{time.time() - t:.1f}s）')
    t = time.time()
    try:
        out.append(f'主数据 {len(s._read_master())} 字节（{time.time() - t:.1f}s）')
    except Exception as ex:
        out.append(f'主数据读不到：{ex}')
    out.append(f'meta 状态 {s.meta_status()}')
    out.append('代码副本：' + '；'.join(f'{st["path"]} 卡面异画={st["state"]} 主页语音={st["home"]}'
                                   for st in hotfix.status(s.data_dir)))
    for name, fn in (('皮肤', s.catalogue), ('主页插画', s.home_list), ('异画', s.card_art_list)):
        t = time.time()
        try:
            r = fn()
            out.append(f'{name} {len(r)} 项（{time.time() - t:.1f}s）')
        except Exception as ex:
            out.append(f'{name}：出错 {ex}')
    return '\n'.join(out)


def _swapper():
    import svfs
    from svmobile import GAME_DIR
    svfs.install()
    from com.chaquo.python import Python
    state = str(Python.getPlatform().getApplication().getFilesDir()) + '/state'
    from svwb_skinswap.core import SkinSwapper
    return SkinSwapper(GAME_DIR, state, log=lambda *a: None)


def compute_dry():
    """离线演算：用电脑版的替换引擎把几组主页插画替换完整算一遍（解包、改名、重编码贴图、塞回原大小），
    结果只放在 App 自己的缓存里，不写游戏文件。再改一遍主数据（也只在内存里）。"""
    from svmobile import GameFs
    if not GameFs.ready():
        return 'Shizuku 文件服务没启动（App 还没拿到 Shizuku 授权）'
    from svwb_skinswap.core import swap_list, fit_size
    s = _swapper()
    rows = s._rows()
    homes = {h['id']: h for h in s.home_list()}
    want = [('2001', '105241202'), ('107241102', '105241202'), ('992501', '1001')]
    pairs = [(a, b, ['home']) for a, b in want if homes.get(a, {}).get('downloaded') and homes.get(b, {}).get('downloaded')]
    out = [f'演算的组：{pairs or "（这几张插画没下载，跳过）"}']
    if pairs:
        sw = swap_list(pairs)
        t = time.time()
        plan, res, total = s._compute(sw, rows, {})
        out.append(f'替换引擎：{len(plan)} 项，用时 {time.time() - t:.1f}s')
        for k, (a, b, nb, na) in enumerate(plan):
            fitted, notes, add = res[k]
            size_ok = fitted is not None and len(fitted) == rows[na]['l']
            out.append(f'  {na.rsplit("/", 1)[-1]} ← {nb.rsplit("/", 1)[-1]}：'
                       f'{"成功" if size_ok else "失败"} {"；".join(notes)}')
        out.append(f'  借用语音：{s.home_voice_map(sw, rows)}')
    t = time.time()
    s.card_art = [c['id'] for c in s.card_art_list()[:2]]
    sw = swap_list(pairs)
    data, n, m = s._rewrite_master(s._read_master(), sw)
    fitted = fit_size('master', data, rows['Master/mastermemory.bytes']['l'])
    out.append(f'主数据改写：标签 {n}、其它 {m} 处，'
               f'{"放得进原大小" if fitted is not None else "放不下"}，用时 {time.time() - t:.1f}s（卡面异画测试卡 {s.card_art}）')
    return '\n'.join(out)


def code_patch_dry():
    """代码补丁演练：读游戏现在加载的那份代码，在内存里打补丁再检查（不写回游戏）。"""
    from svmobile import GameFs
    if not GameFs.ready():
        return 'Shizuku 文件服务没启动（App 还没拿到 Shizuku 授权）'
    from svwb_skinswap import fps, gamefs, hotfix
    s = _swapper()
    out = []
    for p in hotfix.copies(s.data_dir):
        raw = gamefs.FS.read(p)
        a = hotfix.analyze(raw)
        buf = bytearray(raw)
        pts = list(a['points']) + ([a['home_point']] if a['home_point'] else [])
        for off, orig, new in pts:
            if orig is not None:
                buf[off:off + len(new)] = new
        b = hotfix.analyze(bytes(buf))
        out.append(f'{p}：打补丁前 卡面异画={a["state"]} 主页语音={a["home"]}；内存里打完 卡面异画={b["state"]} 主页语音={b["home"]}')
        for name in ('View', 'Application'):
            q = p.rsplit('/', 1)[0] + f'/{name}.bytes'
            try:
                plain = bytes(fps.xor_head(gamefs.FS.read(q)))
                new = fps.to_120(name, plain) if fps.state_of(name, plain) == '60' else plain
                out.append(f'  {name} 帧率：{fps.state_of(name, plain)} → 内存里打完 {fps.state_of(name, new)}')
            except Exception as ex:
                out.append(f'  {name} 帧率：{ex}')
    return '\n'.join(out) or '没有找到游戏代码副本'


REPORT_DIR = '/storage/emulated/0/Download/影之诗测试报告'


def run_all(device_info=''):
    """一键测试（只读，不改游戏）：结果写到 下载/影之诗测试报告/测试报告.txt，整个文件夹发给开发者。"""
    import traceback
    from svmobile import GameFs, gopen, selfcheck
    lines = [f'影之诗工具箱 手机版测试报告  {time.strftime("%Y-%m-%d %H:%M:%S")}', device_info, '']
    tests = [('环境自检', selfcheck), ('贴图编解码（测试图）', textures), ('核心代码读取', core_smoke),
             ('真实贴图解码/编码', realtex), ('代码补丁演练', code_patch_dry), ('替换离线演算', compute_dry)]
    for title, fn in tests:
        t = time.time()
        try:
            r = fn()
        except Exception:
            r = '出错：\n' + traceback.format_exc()
        lines += [f'===== {title}（{time.time() - t:.1f}s）', str(r), '']
    text = '\n'.join(lines)
    if GameFs.ready():
        GameFs.mkdirs(REPORT_DIR)
        with gopen(f'{REPORT_DIR}/测试报告.txt', 'wb') as fp:
            fp.write(text.encode('utf-8'))
        text += f'\n报告已保存到「下载/影之诗测试报告/测试报告.txt」，把这个文件发给开发者即可。'
    else:
        text += '\n（Shizuku 没授权，报告没能存到下载目录，请截图这一页发给开发者）'
    return text
