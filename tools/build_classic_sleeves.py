"""一代（怀旧服）卡背 → 一代卡背数据包（.svsleeve，zip）。
    python tools/build_classic_sleeves.py <wizard1_d/a 目录> [输出文件]

素材：朋友用「影之诗一代卡背导出-模拟器版.exe」从网易国服的怀旧服数据（wizard1_d/a）导出的
card_sleeve_<编号>.unity3d（512×512 主贴图）+ master_sleeve_master / master_sleevenametext / master_sleevecategorytext。
数据包：pack.json（kind=sv1-sleeves，sleeves=[{id, name, cat, premium}]）+ img/<编号>.webp（主贴图）。
换皮工具导入后，卡背选项卡里一代卡背只能当来源（「想显示成」）：替换时把图案画进目标二代卡背的主贴图（core 的卡背分支）。
豪华卡背（premium，317 个）另存动态效果：材质参数（pack.json 里的 fx）、遮罩 mask/<编号>.webp、特效层贴图 fx/<名字>.webp
（同名只存一份，环绕方式记在 fx_tex）。替换时套进二代的闪卡着色器（sleeve1.apply_fx）。
"""
import csv
import io
import json
import os
import sys
import time
import zipfile

from PIL import Image

KIND = 'sv1-sleeves'


def text_asset(path):
    import UnityPy
    for o in UnityPy.load(path).objects:
        if o.type.name == 'TextAsset':
            s = o.read().m_Script
            return s if isinstance(s, str) else s.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')
    return None


def texture(path, want):
    import UnityPy
    best = None
    for o in UnityPy.load(path).objects:
        if o.type.name == 'Texture2D':
            t = o.read()
            if t.m_Name == want:
                return t.image
            best = best or t
    return best.image if best else None


def premium_fx(path_m):
    """豪华卡背材质（card_sleeve_<编号>_m：一代闪卡着色器 Wizard/VariantCardShader）的参数和特效层贴图：
    ({kw, f, c, t: {槽: [贴图名, 缩放x, 缩放y, 偏移x, 偏移y]}}, {贴图名: (PIL, 环绕U, 环绕V)})。"""
    import UnityPy
    env = UnityPy.load(path_m)
    byid = {o.path_id: o for o in env.objects}
    mat = next((o.read() for o in env.objects if o.type.name == 'Material'), None)
    if mat is None:
        return None, {}
    sp = mat.m_SavedProperties
    fx = {'kw': list(getattr(mat, 'm_ValidKeywords', None) or []),
          'f': {k: float(v) for k, v in sp.m_Floats},
          'c': {k: [round(float(x), 5) for x in (v.r, v.g, v.b, v.a)] for k, v in sp.m_Colors},
          't': {}}
    texs = {}
    for k, v in sp.m_TexEnvs:
        if k in ('_MainTex', '_MaskTex') or not v.m_Texture.path_id:
            continue
        o = byid.get(v.m_Texture.path_id) if v.m_Texture.file_id == 0 else None
        if o is None:
            continue
        t = o.read()
        st = t.m_TextureSettings
        texs[t.m_Name] = (t.image.convert('RGBA'), int(st.m_WrapU), int(st.m_WrapV))
        fx['t'][k] = [t.m_Name, round(v.m_Scale.x, 5), round(v.m_Scale.y, 5), round(v.m_Offset.x, 5), round(v.m_Offset.y, 5)]
    return fx, texs


def lang_table(path, key):
    d = json.loads(text_asset(path))[key]
    out = {}
    for lang in ('Jpn', 'Cht', 'Chs'):              # 后面的优先：简体 → 繁体 → 日文
        out.update({k: v for k, v in (d.get(lang) or {}).items() if v and v.strip()})
    return out


def main(src, out=None):
    out = out or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '影之诗一代卡背数据包.svsleeve')
    names = lang_table(os.path.join(src, 'master_sleevenametext.unity3d'), 'sleevenametext')
    cats = lang_table(os.path.join(src, 'master_sleevecategorytext.unity3d'), 'sleevecategorytext')
    cat_of = {r['category_id']: r['category_name'] for r in csv.DictReader(io.StringIO(text_asset(os.path.join(src, 'master_sleeve_category_master.unity3d'))))}
    # 国服自己加的几个分类没有名字
    extra = {'99999': '国服卡背', '99998': '闪卡卡背', '99997': '异画卡背'}
    rows = list(csv.DictReader(io.StringIO(text_asset(os.path.join(src, 'master_sleeve_master.unity3d')))))
    items, miss, fx_tex = [], 0, {}
    tmp = out + '.tmp'
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_STORED) as zo:
        for r in rows:
            sid = r['sleeve_id']
            p = os.path.join(src, f"card_{r['path']}.unity3d")
            if not os.path.exists(p):
                miss += 1
                continue
            try:
                im = texture(p, r['path'])
            except Exception as ex:
                print(sid, '读不了', ex)
                im = None
            if im is None:
                miss += 1
                continue
            buf = io.BytesIO()
            im.convert('RGBA').save(buf, 'WEBP', quality=92, alpha_quality=100, method=4)
            zo.writestr(f'img/{sid}.webp', buf.getvalue())
            nm = names.get(r['sleeve_name']) or (r['sleeve_name'][3:] if r['sleeve_name'].startswith('SN_') else r['sleeve_name'])
            cid = r['category_id']
            item = {'id': sid, 'name': nm.strip(), 'cat': (cats.get(cat_of.get(cid, '')) or extra.get(cid, '')).strip(),
                    'premium': r.get('is_premium') == '1'}
            pm = os.path.join(src, f"card_{r['path']}_m.unity3d")
            pk = os.path.join(src, f"card_sleeve_mask_{sid}.unity3d")
            if item['premium'] and os.path.exists(pm) and os.path.exists(pk):
                # 豪华卡背的动态效果：材质参数 + 遮罩 + 特效层贴图（同名贴图只存一份，无损）
                try:
                    fx, texs = premium_fx(pm)
                    mask = texture(pk, f'sleeve_mask_{sid}')
                except Exception as ex:
                    print(sid, '动态效果读不了', ex)
                    fx = None
                if fx and fx['t'] and mask is not None:
                    buf = io.BytesIO()
                    mask.convert('RGBA').save(buf, 'WEBP', lossless=True)
                    zo.writestr(f'mask/{sid}.webp', buf.getvalue())
                    for tn, (tim, wu, wv) in texs.items():
                        if tn not in fx_tex:
                            buf = io.BytesIO()
                            tim.save(buf, 'WEBP', lossless=True)
                            zo.writestr(f'fx/{tn}.webp', buf.getvalue())
                            fx_tex[tn] = [wu, wv]
                    item['fx'] = fx
            items.append(item)
            if len(items) % 200 == 0:
                print(len(items), '个', flush=True)
        zo.writestr('pack.json', json.dumps({'kind': KIND, 'made': time.strftime('%Y-%m-%d %H:%M:%S'), 'sleeves': items,
                                             'fx_tex': fx_tex},
                                            ensure_ascii=False, indent=1))
    os.replace(tmp, out)
    print(f'写好 {out}：{len(items)} 个卡背（缺贴图 {miss} 个；带动态效果 {sum(1 for x in items if x.get("fx"))} 个，'
          f'特效贴图 {len(fx_tex)} 种），{os.path.getsize(out) >> 20} MB')


if __name__ == '__main__':
    main(*sys.argv[1:])
