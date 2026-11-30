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


def main(roots, out):
    """roots：一个或多个解压后的 wizard1_d 目录（第一次导出 + 补充导出可以分开放），同名文件以后面的为准。"""
    bundles, voice_files = {}, {}
    for root in roots:
        for n in os.listdir(os.path.join(root, 'a')) if os.path.isdir(os.path.join(root, 'a')) else []:
            bundles[n] = os.path.join(root, 'a', n)
        for n in os.listdir(os.path.join(root, 'v')) if os.path.isdir(os.path.join(root, 'v')) else []:
            voice_files[n] = os.path.join(root, 'v', n)
    voices = set(voice_files)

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
        if not spine_b:
            why.append('3D 主战者，模型（ui_chr）还没导出' if str(row.get('is_3D')) == '1' else '没有模型')
        if not head_b and not base_b:
            why.append('没有头像')
        if not emote_b:
            why.append('没有台词表')
        emote = []
        if emote_b:
            emote = list(csv.DictReader(io.StringIO(next(iter(text_assets(emote_b).values())).decode('utf-8-sig'))))
        vmap = {}
        for e in emote:
            vid = (e.get('voice_id') or '').strip()
            if vid and f'vo_{vid}.acb' in voices:
                vmap[int(e['emotion_id'])] = vid
        if not vmap:
            why.append('没有语音')
        if why:
            skipped.append((cid, row.get('class_chara_name'), '、'.join(why)))
            continue
        seen_skin[sid] = row.get('class_chara_name') or cid
        base = f'L/{cid}/'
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
        key = row.get('class_chara_name') or ''
        nm = {lang: (tbl or {}).get(key, '') for lang, tbl in names.items()}
        leaders.append({
            'id': int(cid), 'skin': sid, 'clan': int(row.get('clan') or 0),
            'name': {'chs': nm.get('Chs') or row.get('description') or '', 'jpn': nm.get('Jpn') or '',
                     'eng': nm.get('Eng') or '', 'cht': nm.get('Cht') or '', 'kor': nm.get('Kor') or ''},
            'battle': {k: row.get(k, '') for k in ('battle_skin_reverse', 'position_x', 'position_y', 'scale', 'is_high_rank', 'is_3D', 'is_evolve_skin')},
            'files': files, 'voices': vfiles,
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
        r = res.get(str(L['id'])) or {}
        head, body = r.get('head'), r.get('body')
        if not head and body:
            # 骨骼里没有叫 head/face 的插槽：按全身框推算（头高约占全身 10%，在顶部）
            h = (body[3] - body[1]) * 0.10
            cx = (body[0] + body[2]) / 2
            head = [round(cx - h * 0.45, 1), round(body[3] - h * 1.15, 1), round(cx + h * 0.45, 1), round(body[3] - h * 0.15, 1)]
            r['estimated'] = True
        L['frame'] = {'head': head, 'body': body, 'estimated': bool(r.get('estimated'))}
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
            tid = (e.get('text_id') or '').strip()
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
    else:
        main(sys.argv[1:-1], sys.argv[-1])
