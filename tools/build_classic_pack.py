"""把朋友手机导出的怀旧服（初代）数据整理成换皮工具能导入的「一代主战者数据包」（.svpack）。

用法：python tools/build_classic_pack.py <解压后的 wizard1_d 目录> [更多 wizard1_d 目录（补充导出）…] <输出 .svpack>

只收：可用（is_usable）、有 Spine 模型、有头像（ui_class_skin）、有语音的主战者。
数据包是 zip（不压缩，图片本身已压缩）：
    pack.json                     索引（名字、职业、每人有哪些文件、语音按一代表情编号）
    L/<id>/skel.json              一代 Spine 3.8 骨骼（原样，换皮工具导入后再转 4.2）
    L/<id>/skel.atlas             图集
    L/<id>/atlas.webp             图集贴图（RGB 和单独的透明通道图合成 RGBA，直通透明度）
    L/<id>/base|win|lose|profile|thumb|head|log.webp   全身立绘（普通/胜/负）、资料卡、职业选择缩略图、头像、对战记录横幅
    L/<id>/v/<表情编号>.acb        语音（CRI ACB，内嵌 HCA；换皮工具用公开密钥解码）
"""
import csv
import io
import json
import os
import re
import sys
import time
import warnings
import zipfile

warnings.filterwarnings('ignore')
import UnityPy  # noqa: E402
from PIL import Image  # noqa: E402

UnityPy.config.FALLBACK_UNITY_VERSION = '2019.4.0f1'


def text_assets(path):
    env = UnityPy.load(path)
    out = {}
    for o in env.objects:
        if o.type.name == 'TextAsset':
            d = o.read()
            s = d.m_Script
            out[d.m_Name] = s.encode('utf-8', 'surrogateescape') if isinstance(s, str) else bytes(s)
    return out


def textures(path):
    env = UnityPy.load(path)
    return {d.m_Name: d.image for d in (o.read() for o in env.objects if o.type.name == 'Texture2D')}


def webp(img, lossless=False, q=92):
    bio = io.BytesIO()
    img.save(bio, 'WEBP', lossless=lossless, quality=q, method=5, alpha_quality=100)
    return bio.getvalue()


def head_from_base(img):
    """没有单独头像的主战者（龙化罗文、月影）：从全身立绘裁头部一带的正方形。"""
    a = img.getchannel('A').point(lambda v: 255 if v > 24 else 0).getbbox() or (0, 0, img.width, img.height)
    x0, y0, x1, y1 = a
    side = max(16, int((y1 - y0) * 0.32))
    cx = (x0 + x1) // 2
    top = max(0, y0 - side // 12)
    box = (cx - side // 2, top, cx - side // 2 + side, top + side)
    c = Image.new('RGBA', (side, side), (0, 0, 0, 0))
    c.paste(img.crop(box), (0, 0))
    return c.resize((256, 256), Image.LANCZOS)


def _tl(kind, keys):
    """一条 3.8 骨骼时间轴：kind 是 translate/scale/rotate，keys 是 [(时间, 值...)]。"""
    if kind == 'rotate':
        return [{'time': t, 'angle': v[0]} for t, *v in keys]
    return [{'time': t, 'x': v[0], 'y': v[1]} for t, *v in keys]


# 静态 2D 主战者（一代 3D 主战者，如赛马娘）每个动作的整体动作：{一代动作名: (时长, {时间轴: [(时间, 值...)]})}
STATIC_ANIMS = {
    'idle': (3.0, {'translate': [(0, 0, 0), (1.5, 0, 6), (3.0, 0, 0)]}),
    'damage': (1.0, {'translate': [(0, 0, 0), (0.06, -14, 0), (0.14, 12, 0), (0.22, -8, 0), (0.3, 4, 0), (0.4, 0, 0), (1.0, 0, 0)]}),
    'greet': (2.0, {'translate': [(0, 0, 0), (0.18, 0, 18), (0.36, 0, 0), (0.5, 0, 10), (0.64, 0, 0), (2.0, 0, 0)]}),
    'positive': (2.0, {'translate': [(0, 0, 0), (0.2, 0, 10), (0.45, 0, 0), (2.0, 0, 0)],
                       'scale': [(0, 1, 1), (0.25, 1.04, 1.04), (0.5, 1, 1), (2.0, 1, 1)]}),
    'positive_2': (2.0, {'translate': [(0, 0, 0), (0.2, 0, 22), (0.4, 0, 0), (2.0, 0, 0)]}),
    'negative': (2.0, {'translate': [(0, 0, 0), (0.5, 0, -10), (1.5, 0, -10), (2.0, 0, 0)],
                       'rotate': [(0, 0), (0.5, -2), (1.5, -2), (2.0, 0)]}),
    'negative_2': (2.4, {'translate': [(0, 0, 0), (0.6, 0, -16), (2.0, 0, -16), (2.4, 0, 0)],
                         'scale': [(0, 1, 1), (0.6, 0.97, 0.97), (2.0, 0.97, 0.97), (2.4, 1, 1)]}),
    'shock': (1.6, {'translate': [(0, 0, 0), (0.05, -6, 0), (0.1, 6, 0), (0.15, -4, 0), (0.2, 0, 0), (1.6, 0, 0)],
                    'scale': [(0, 1, 1), (0.08, 1.06, 1.06), (0.3, 1, 1), (1.6, 1, 1)]}),
    'think': (2.4, {'rotate': [(0, 0), (0.6, 3), (1.8, 3), (2.4, 0)]}),
    'extra': (3.0, {'translate': [(0, 0, 0), (0.3, 0, -6), (0.8, 0, 20), (1.3, 0, 0), (3.0, 0, 0)],
                    'scale': [(0, 1, 1), (0.3, 0.96, 0.96), (0.8, 1.12, 1.12), (1.3, 1, 1), (3.0, 1, 1)]}),
}
STATIC_ANIMS['extra_2'] = STATIC_ANIMS['extra_3'] = STATIC_ANIMS['extra']
STATIC_HEAD = 0.16           # 头高约占全身的比例（动漫角色，立绘里头部框直接按这个算）


# 每个一代动作显示哪张立绘：胜利图（笑、得意）、失败图（沮丧），其余是普通立绘
STATIC_FACE = {'greet': 'win', 'positive': 'win', 'positive_2': 'win', 'extra': 'win', 'extra_2': 'win', 'extra_3': 'win',
               'negative': 'lose', 'negative_2': 'lose', 'shock': 'lose'}


EVOLVE_CELL = 512             # 进化序列帧每帧的图集格子（对应 1024 立绘坐标的一半分辨率）
EVOLVE_COLS = 8               # 图集每行几帧（宽 4096）


def load_evolve(frames_dir, sid):
    """读预渲染好的进化演出序列帧（tools 外的渲染器 uma3d/render_all.py 产出）：{'fps', 'frames': [PIL]}，没有返回 None。"""
    if not frames_dir:
        return None
    d = os.path.join(frames_dir, str(sid))
    mp = os.path.join(d, 'meta.json')
    if not os.path.exists(mp):
        return None
    meta = json.load(open(mp, encoding='utf-8'))
    frames = [Image.open(os.path.join(d, f'{i:03d}.png')).convert('RGBA') for i in range(meta['frames'])]
    if not frames or any(f.size != (EVOLVE_CELL, EVOLVE_CELL) for f in frames):
        return None
    return {'fps': meta['fps'], 'frames': frames}


def static_skeleton(imgs, name='static', evolve=None):
    """一代 3D 主战者（赛马娘）没有 Spine 模型：用全身立绘做一个一代格式（Spine 3.8）的骨骼。
    imgs：{'base': 普通立绘, 'win': 胜利立绘, 'lose': 失败立绘}（后两张可以没有），都是 1024×1024、位置对齐的 RGBA。
    一根骨骼挂一个插槽（脚底在原点），插槽里三个附件；每个动作切到对应的那张（STATIC_FACE），
    再叠上整张图的位移/缩放/旋转（STATIC_ANIMS）。语音事件换皮时从二代骨骼搬进来。
    evolve：一代的专属进化演出（用一代 3D 模型、进化动作和进化特效渲染的序列帧，见 load_evolve），
    有的话进化动作（一代 extra）改成逐帧切换这组图，最后一帧就是普通立绘，结束后切回普通立绘。
    返回 (骨骼 JSON 字节, 图集文本字节, 图集贴图, 头部框, 全身框)。"""
    base = imgs['base']
    faces = {k: v for k, v in imgs.items() if v is not None}
    box = None
    for im in faces.values():                       # 三张共用一个裁切框，切换时人物位置不跳
        b = im.getchannel('A').point(lambda v: 255 if v > 24 else 0).getbbox()
        if b:
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
    box = box or (0, 0, base.width, base.height)
    crops = {k: im.crop(box) for k, im in faces.items()}
    w, h = crops['base'].size
    order = [k for k in ('base', 'win', 'lose') if k in crops]
    frames = (evolve or {}).get('frames') or []
    C = EVOLVE_CELL
    rows = (len(frames) + EVOLVE_COLS - 1) // EVOLVE_COLS
    pw = max(w * len(order), EVOLVE_COLS * C if frames else 0)
    ph = h + rows * C
    page = Image.new('RGBA', (pw, ph), (0, 0, 0, 0))
    for i, k in enumerate(order):
        page.paste(crops[k], (i * w, 0))
    for i, f in enumerate(frames):
        page.paste(f, ((i % EVOLVE_COLS) * C, h + (i // EVOLVE_COLS) * C))
    att = {'base': 'body', 'win': 'body_win', 'lose': 'body_lose'}
    atlas = f'\n{name}.png\nsize: {page.width},{page.height}\nformat: RGBA8888\nfilter: Linear,Linear\nrepeat: none\n'
    for i, k in enumerate(order):
        atlas += (f'{att[k]}\n  rotate: false\n  xy: {i * w}, 0\n  size: {w}, {h}\n  orig: {w}, {h}\n'
                  f'  offset: 0, 0\n  index: -1\n')
    for i in range(len(frames)):
        atlas += (f'evolve_{i:03d}\n  rotate: false\n  xy: {(i % EVOLVE_COLS) * C}, {h + (i // EVOLVE_COLS) * C}\n'
                  f'  size: {C}, {C}\n  orig: {C}, {C}\n  offset: 0, 0\n  index: -1\n')
    anims = {}
    for an, (dur, tls) in STATIC_ANIMS.items():
        bone = {k: _tl(k, v) for k, v in tls.items()}
        for k in bone:                          # 每条时间轴都拉到动作时长，动作长度才对
            if bone[k][-1]['time'] < dur:
                bone[k].append(dict(bone[k][-1], time=dur))
        face = STATIC_FACE.get(an, 'base')
        face = face if face in crops else 'base'
        anims[an] = {'bones': {'body': bone},
                     'slots': {'body': {'attachment': [{'time': 0, 'name': att[face]}]}}}
    slots = [{'name': 'body', 'bone': 'body', 'attachment': 'body'}]
    skin = {'body': {att[k]: {'x': 0, 'y': h / 2, 'width': w, 'height': h} for k in order}}
    if frames:
        # 序列帧是 1024 立绘坐标的整张画面（半分辨率），放回立绘坐标：裁切框左上角 box[0..1] 对应骨骼 (-w/2, h)
        cx = 512 - box[0] - w / 2
        cy = h - 512 + box[1]
        fps = evolve['fps']
        dur = round(len(frames) / fps, 4)
        slots.append({'name': 'evolve', 'bone': 'root'})
        skin['evolve'] = {f'evolve_{i:03d}': {'x': round(cx, 2), 'y': round(cy, 2), 'width': 1024, 'height': 1024}
                          for i in range(len(frames))}
        anims['extra'] = {'slots': {
            'body': {'attachment': [{'time': 0, 'name': None}, {'time': dur, 'name': 'body'}]},
            'evolve': {'attachment': [{'time': round(i / fps, 4), 'name': f'evolve_{i:03d}'} for i in range(len(frames))]
                       + [{'time': dur, 'name': None}]}}}
    skel = {'skeleton': {'hash': f'static-{name}', 'spine': '3.8.97', 'x': -w / 2, 'y': 0, 'width': w, 'height': h},
            'bones': [{'name': 'root'}, {'name': 'body', 'parent': 'root'}],
            'slots': slots,
            'skins': [{'name': 'default', 'attachments': skin}],
            'animations': anims}
    # 头部框：普通立绘头顶往下全身 STATIC_HEAD 那一段，水平中心取这一段不透明像素的中心（骨骼坐标：y 向上，脚底为 0）
    top = crops['base'].getchannel('A').point(lambda v: 255 if v > 24 else 0).getbbox() or (0, 0, w, h)
    hh = max(8, int((top[3] - top[1]) * STATIC_HEAD))
    a = crops['base'].getchannel('A').crop((0, top[1], w, top[1] + hh)).point(lambda v: 255 if v > 24 else 0)
    bb = a.getbbox() or (0, 0, w, hh)
    cx = (bb[0] + bb[2]) / 2 - w / 2
    y1 = h - top[1]
    head = [round(cx - hh * 0.45, 1), round(y1 - hh, 1), round(cx + hh * 0.45, 1), float(y1)]
    body = [round(-w / 2, 1), 0.0, round(w / 2, 1), float(h)]
    return json.dumps(skel, ensure_ascii=False).encode('utf-8'), atlas.encode('utf-8'), page, head, body


def evo_se_files(roots):
    """各目录 s/ 下的专属进化音效 se_<皮肤编号>_000_evo.acb → {皮肤编号: 路径}（同名以后面的目录为准）。"""
    out = {}
    for root in roots:
        d = os.path.join(root, 's')
        for n in os.listdir(d) if os.path.isdir(d) else []:
            m = re.match(r'^se_(\d+)_000_evo\.acb$', n)
            if m:
                out[m.group(1)] = os.path.join(d, n)
    return out


def add_evo_se(pack_path, roots):
    """给已有的数据包补进专属进化音效（files['evo_se']）。"""
    se = evo_se_files(roots)
    zin = zipfile.ZipFile(pack_path)
    meta = json.loads(zin.read('pack.json'))
    add = {}
    for L in meta['leaders']:
        sid = str(L.get('skin') or L['id'])
        if sid in se:
            name = f"L/{L['id']}/evo_se.acb"
            L['files']['evo_se'] = name
            add[name] = se[sid]
    out = pack_path + '.tmp'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED, allowZip64=True) as zo:
        for info in zin.infolist():
            if info.filename != 'pack.json' and info.filename not in add:
                zo.writestr(info, zin.read(info))
        for name, path in sorted(add.items()):
            with open(path, 'rb') as fp:
                zo.writestr(name, fp.read())
        zo.writestr('pack.json', json.dumps(meta, ensure_ascii=False, indent=1))
    zin.close()
    os.replace(out, pack_path)
    print('补进专属进化音效', len(add), '个：', sorted(int(n.split('/')[1]) for n in add))


def main(roots, out, evolve_dir=None):
    """roots：一个或多个解压后的 wizard1_d 目录（第一次导出 + 补充导出可以分开放），同名文件以后面的为准。
    evolve_dir：3D 主战者（赛马娘）进化演出序列帧目录（<目录>/<皮肤编号>/000.png… + meta.json），没有就用整图动作。"""
    bundles, voice_files = {}, {}
    for root in roots:
        for n in os.listdir(os.path.join(root, 'a')) if os.path.isdir(os.path.join(root, 'a')) else []:
            bundles[n] = os.path.join(root, 'a', n)
        for n in os.listdir(os.path.join(root, 'v')) if os.path.isdir(os.path.join(root, 'v')) else []:
            voice_files[n] = os.path.join(root, 'v', n)
    voices = set(voice_files)
    se_files = evo_se_files(roots)

    def f(name):
        return bundles.get(name + '.unity3d')

    chara = list(csv.DictReader(io.StringIO(next(iter(text_assets(f('master_class_chara_master')).values())).decode('utf-8-sig'))))
    names = json.loads(next(iter(text_assets(f('master_classcharanametext')).values())).decode('utf-8-sig'))
    names = names.get('classcharanametext', names)            # {语言: {CC_xxx: 名字}}
    leaders, skipped = [], []
    zf = zipfile.ZipFile(out + '.tmp', 'w', zipfile.ZIP_STORED, allowZip64=True)
    t0 = time.time()
    seen_skin = {}
    for row in chara:
        cid = row['class_chara_id']
        if str(row.get('is_usable', '1')) not in ('1', 'True', 'true'):
            continue
        sid = row.get('skin_id') or cid
        why = []
        if sid in seen_skin:                         # 和别的角色共用同一套皮肤（如 ？？？ 510405 = 月影 500405）
            skipped.append((cid, row.get('class_chara_name'), f'和 {seen_skin[sid]} 是同一套皮肤'))
            continue
        spine_b = f(f'ui_class_{sid}')
        # 头像：初代 1～8 号的编号补零（ui_class_skin_01）；都没有时从全身立绘裁（龙化罗文、月影没有单独头像）
        head_b = f(f'ui_class_skin_{sid}') or (f(f'ui_class_skin_{int(sid):02d}') if sid.isdigit() else None)
        base_b = f(f'ui_class_{sid}_base') or (f(f'ui_class_{int(sid):02d}_base') if sid.isdigit() else None)
        emote_b = f(f'master_emote_chara_{sid}')
        static = not spine_b and str(row.get('is_3D')) == '1' and base_b is not None
        if not spine_b and not static:
            why.append('没有模型')
        if not head_b and not base_b:
            why.append('没有头像')
        if not emote_b:
            why.append('没有台词表')
        emote = []
        if emote_b:
            emote = list(csv.DictReader(io.StringIO(next(iter(text_assets(emote_b).values())).decode('utf-8-sig'))))
        vmap = {}
        for e in emote:
            # 有普通/进化两种形态的（3917 圣辉女剑士）写成「普通:进化」，日常台词用普通形态的（进化台词本来就只有进化形态）
            vid = (e.get('voice_id') or '').strip().split(':')[0]
            if vid and f'vo_{vid}.acb' in voices:
                vmap[int(e['emotion_id'])] = vid
        if not vmap:
            why.append('没有语音')
        if why:
            skipped.append((cid, row.get('class_chara_name'), '、'.join(why)))
            continue
        seen_skin[sid] = row.get('class_chara_name') or cid
        base = f'L/{cid}/'
        frame = None
        if static:
            # 3D 主战者（赛马娘）：用普通/胜利/失败三张立绘做静态骨骼（见 static_skeleton）
            def first_img(bname):
                p = f(bname)
                ims = textures(p) if p else {}
                return next(iter(ims.values())).convert('RGBA') if ims else None
            three = {'base': first_img(f'ui_class_{sid}_base'), 'win': first_img(f'ui_class_{sid}_base_win'),
                     'lose': first_img(f'ui_class_{sid}_base_lose')}
            evo = load_evolve(evolve_dir, sid)
            skel, atlas, img, head, bodyb = static_skeleton(three, f'static_{sid}', evo)
            frame = {'head': head, 'body': bodyb, 'estimated': False}
            if evo:
                frame['evolve_frames'] = len(evo['frames'])
        else:
            ta = text_assets(spine_b)
            # 有的包另带附属骨骼（如 class_46011），按名字取主体 class_<编号> 那一套
            main = f'class_{sid}'
            skel = ta.get(main) or next((v for k, v in ta.items() if not k.endswith('.atlas')), None)
            atlas = ta.get(main + '.atlas') or next((v for k, v in ta.items() if k.endswith('.atlas')), None)
            tex = textures(spine_b)
            rgb = tex.get(main) or next((v for k, v in tex.items() if not k.endswith('_A')), None)
            alpha = tex.get(main + '_A')
            if skel is None or atlas is None or rgb is None:
                skipped.append((cid, row.get('class_chara_name'), '模型包内容不全'))
                continue
            img = rgb.convert('RGBA')
            if alpha is not None:
                img.putalpha(alpha.convert('RGBA').getchannel('R').resize(img.size))
        zf.writestr(base + 'skel.json', skel)
        zf.writestr(base + 'skel.atlas', atlas)
        zf.writestr(base + 'atlas.webp', webp(img))
        files = {'skel': base + 'skel.json', 'atlas': base + 'skel.atlas', 'tex': base + 'atlas.webp'}
        imgs = {}
        for key, bname in (('base', f'ui_class_{sid}_base'), ('win', f'ui_class_{sid}_base_win'),
                           ('lose', f'ui_class_{sid}_base_lose'), ('profile', f'ui_class_{sid}_profile'),
                           ('thumb', f'ui_class_select_thumbnail_{sid}'), ('head', None),
                           ('log', f'ui_log_class_{sid}')):
            # 初代 1～8 号除了模型（ui_class_1）之外，图片都按补零的两位编号存：ui_class_01_base、ui_log_class_01…
            p = head_b if key == 'head' else (f(bname) or (f(bname.replace(sid, f'{int(sid):02d}')) if sid.isdigit() else None))
            if not p:
                continue
            ims = textures(p)
            if not ims:
                continue
            im = next(iter(ims.values())).convert('RGBA')
            imgs[key] = im
            zf.writestr(base + key + '.webp', webp(im, lossless=im.width <= 256))
            files[key] = base + key + '.webp'
        if 'head' not in files and 'base' in imgs:
            zf.writestr(base + 'head.webp', webp(head_from_base(imgs['base']), lossless=True))
            files['head'] = base + 'head.webp'
        vfiles = {}
        for eid, vid in sorted(vmap.items()):
            with open(voice_files[f'vo_{vid}.acb'], 'rb') as fp:
                zf.writestr(f'{base}v/{eid}.acb', fp.read())
            vfiles[str(eid)] = f'{base}v/{eid}.acb'
        if sid in se_files:                          # 专属进化音效（豪华皮肤、联动等 29 位有）
            with open(se_files[sid], 'rb') as fp:
                zf.writestr(base + 'evo_se.acb', fp.read())
            files['evo_se'] = base + 'evo_se.acb'
        key = row.get('class_chara_name') or ''
        nm = {lang: (tbl or {}).get(key, '') for lang, tbl in names.items()}
        leaders.append({
            'id': int(cid), 'skin': sid, 'clan': int(row.get('clan') or 0),
            'name': {'chs': nm.get('Chs') or row.get('description') or '', 'jpn': nm.get('Jpn') or '',
                     'eng': nm.get('Eng') or '', 'cht': nm.get('Cht') or '', 'kor': nm.get('Kor') or ''},
            'battle': {k: row.get(k, '') for k in ('battle_skin_reverse', 'position_x', 'position_y', 'scale', 'is_high_rank', 'is_3D', 'is_evolve_skin')},
            'files': files, 'voices': vfiles, **({'static': True, 'frame': frame} if static else {}),
            'emote': [{k: e.get(k, '') for k in ('emotion_id', 'face_id', 'motion_id', 'voice_id', 'text_id')} for e in emote],
        })
        print(f'{len(leaders):3d} {cid} {leaders[-1]["name"]["chs"]}  语音 {len(vfiles)}  {time.time() - t0:.0f}s', flush=True)
    pack = {'format': 1, 'kind': 'shadowverse-classic-leaders', 'made': time.strftime('%Y-%m-%d %H:%M:%S'),
            'source': 'com.netease.yzs / wizard1_d', 'count': len(leaders), 'leaders': leaders,
            'skipped': [{'id': c, 'name': n, 'why': w} for c, n, w in skipped]}
    zf.writestr('pack.json', json.dumps(pack, ensure_ascii=False, indent=1))
    zf.close()
    os.replace(out + '.tmp', out)
    print(f'完成：{len(leaders)} 个主战者，跳过 {len(skipped)} 个，{os.path.getsize(out) / 1e6:.0f} MB → {out}')


def add_frames(pack_path, spine_core_js):
    """对数据包里每个主战者：骨骼转 4.2、用 Node + 官方 spine-core 4.2 算待机首帧的头部框和全身框，写进 pack.json。"""
    import shutil
    import subprocess
    import tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
    from svwb_skinswap import classic
    zin = zipfile.ZipFile(pack_path)
    meta = json.loads(zin.read('pack.json'))
    tmp = tempfile.mkdtemp(prefix='svframe_')
    try:
        items = []
        for L in meta['leaders']:
            if L.get('static'):
                continue                    # 静态 2D 版（赛马娘）打包时已经从立绘算好了
            j = os.path.join(tmp, f"{L['id']}.json")
            a = os.path.join(tmp, f"{L['id']}.atlas")
            sk = classic.convert_skeleton(json.loads(zin.read(L['files']['skel']).decode('utf-8-sig')))
            open(j, 'w', encoding='utf-8').write(classic.dumps(sk))
            open(a, 'wb').write(zin.read(L['files']['atlas']))
            items.append({'id': str(L['id']), 'json': j, 'atlas': a})
        lst = os.path.join(tmp, 'list.json')
        json.dump(items, open(lst, 'w', encoding='utf-8'))
        js = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'classic_frame.js')
        res = json.loads(subprocess.run(['node', js, spine_core_js, lst], capture_output=True, text=True, check=True).stdout)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    bad = []
    for L in meta['leaders']:
        if L.get('static'):
            continue
        r = res.get(str(L['id'])) or {}
        head, body = r.get('head'), r.get('body')
        if not head and body:
            # 骨骼里没有叫 head/face 的插槽：按全身框推算（头高约占全身 10%，在顶部）
            h = (body[3] - body[1]) * 0.10
            cx = (body[0] + body[2]) / 2
            head = [round(cx - h * 0.45, 1), round(body[3] - h * 1.15, 1), round(cx + h * 0.45, 1), round(body[3] - h * 0.15, 1)]
            r['estimated'] = True
        old = L.get('frame') or {}
        L['frame'] = {'head': head, 'body': body, 'estimated': bool(r.get('estimated'))}
        if old.get('face'):                      # classic_face.py 算的脸框留着（重算头部框不影响它）
            L['frame']['face'] = old['face']
        if not head:
            bad.append(f"{L['id']} {L['name']['chs']} {r.get('error') or '找不到头部'}")
    out = pack_path + '.tmp'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED, allowZip64=True) as zo:
        for info in zin.infolist():
            if info.filename != 'pack.json':
                zo.writestr(info, zin.read(info))
        zo.writestr('pack.json', json.dumps(meta, ensure_ascii=False, indent=1))
    zin.close()
    os.replace(out, pack_path)
    print(f'头部框：{len(meta["leaders"]) - len(bad)} 个算好', *(['没算出来：'] + bad if bad else []), sep='\n')


def fix_dual(pack_path, srcs, emotetext_bundle):
    """补数据包里「普通:进化」两种形态写法的主战者（3917 圣辉女剑士）漏掉的语音和字幕（2026-12-01 发现日常台词全是静音）。
    srcs：一代导出 zip 或 wizard1_d 目录（找 v/vo_<编号>.acb）。原地改数据包。"""
    import glob
    vo = {}
    for s in srcs:
        if os.path.isdir(s):
            for p in glob.glob(os.path.join(s, '**', 'vo_*.acb'), recursive=True):
                vo[os.path.basename(p)] = ('dir', p)
        else:
            for n in zipfile.ZipFile(s).namelist():
                if re.search(r'/v/vo_[^/]+\.acb$', n):
                    vo[n.rsplit('/', 1)[1]] = ('zip', s, n)
    tbl = json.loads(next(iter(text_assets(emotetext_bundle).values())).decode('utf-8-sig'))
    tbl = tbl.get('emotetext', tbl) if len(tbl) == 1 else tbl
    langs = {'chs': tbl.get('Chs', {}), 'cht': tbl.get('Cht', {}), 'jpn': tbl.get('Jpn', {}), 'eng': tbl.get('Eng', {})}
    zin = zipfile.ZipFile(pack_path)
    meta = json.loads(zin.read('pack.json'))
    add = {}
    for L in meta['leaders']:
        if not any(':' in (e.get('voice_id') or '') + (e.get('text_id') or '') for e in L.get('emote', [])):
            continue
        base = f'L/{L["id"]}/'
        for e in L['emote']:
            eid = str(e['emotion_id'])
            vid = (e.get('voice_id') or '').strip().split(':')[0]
            if vid and eid not in L['voices'] and f'vo_{vid}.acb' in vo:
                w = vo[f'vo_{vid}.acb']
                add[f'{base}v/{eid}.acb'] = open(w[1], 'rb').read() if w[0] == 'dir' else zipfile.ZipFile(w[1]).read(w[2])
                L['voices'][eid] = f'{base}v/{eid}.acb'
            tid = (e.get('text_id') or '').strip().split(':')[0]
            t = {k: v.get(tid, '') for k, v in langs.items() if tid and v.get(tid)}
            if t and eid not in (L.get('text') or {}):
                L.setdefault('text', {})[eid] = t
        print(L['id'], '语音', sorted(L['voices'], key=int), '字幕', sorted(L.get('text', {}), key=int))
    out = pack_path + '.tmp'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED, allowZip64=True) as zo:
        for info in zin.infolist():
            if info.filename != 'pack.json':
                zo.writestr(info, zin.read(info))
        for k, v in add.items():
            zo.writestr(k, v)
        zo.writestr('pack.json', json.dumps(meta, ensure_ascii=False, indent=1))
    zin.close()
    os.replace(out, pack_path)
    print(f'补了 {len(add)} 段语音')


def add_texts(pack_path, emotetext_bundle):
    """把台词表（master_emotetext.unity3d）里各主战者用到的台词写进 pack.json：leader['text'] = {表情编号: {chs, cht, jpn}}。"""
    tbl = json.loads(next(iter(text_assets(emotetext_bundle).values())).decode('utf-8-sig'))
    tbl = tbl.get('emotetext', tbl) if len(tbl) == 1 else tbl
    langs = {'chs': tbl.get('Chs', {}), 'cht': tbl.get('Cht', {}), 'jpn': tbl.get('Jpn', {}), 'eng': tbl.get('Eng', {})}
    zin = zipfile.ZipFile(pack_path)
    meta = json.loads(zin.read('pack.json'))
    n = 0
    for L in meta['leaders']:
        txt = {}
        for e in L.get('emote', []):
            tid = (e.get('text_id') or '').strip().split(':')[0]
            if not tid:
                continue
            t = {k: v.get(tid, '') for k, v in langs.items() if v.get(tid)}
            if t:
                txt[str(e['emotion_id'])] = t
        L['text'] = txt
        n += bool(txt)
    meta['texts'] = True
    out = pack_path + '.tmp'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED, allowZip64=True) as zo:
        for info in zin.infolist():
            if info.filename != 'pack.json':
                zo.writestr(info, zin.read(info))
        zo.writestr('pack.json', json.dumps(meta, ensure_ascii=False, indent=1))
    zin.close()
    os.replace(out, pack_path)
    print(f'台词字幕：{n} / {len(meta["leaders"])} 个主战者有台词文本')


if __name__ == '__main__':
    if sys.argv[1] == '--texts':
        add_texts(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == '--frames':
        add_frames(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == '--fix-dual':                 # --fix-dual <数据包> <台词表 master_emotetext.unity3d> <一代导出 zip/目录...>
        fix_dual(sys.argv[2], sys.argv[4:], sys.argv[3])
    elif sys.argv[1] == '--evo-se':                   # --evo-se <数据包> <wizard1_d 目录...>
        add_evo_se(sys.argv[2], sys.argv[3:])
    else:
        args = sys.argv[1:]
        evo_dir = None
        if '--evolve' in args:                   # --evolve <赛马娘进化演出序列帧目录>
            i = args.index('--evolve')
            evo_dir = args[i + 1]
            del args[i:i + 2]
        main(args[:-1], args[-1], evo_dir)
