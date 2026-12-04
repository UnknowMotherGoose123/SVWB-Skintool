"""一代主战者的「背景骨骼」：部分豪华皮肤（3304 万花凤凰、3904、3918、4002、4601、4608）的模型包里除了人物骨骼
class_<id>，还有一个挂在 back 节点下的背景骨骼 class_<id>1（神殿、场景……），和人物同位置同缩放、动作同名，一代进化时一起播。
数据包当初只取了人物骨骼。这里把背景骨骼抽出来存成 svwb_skinswap/data/classic_bg.zip（打进 exe，不用重新下载数据包）：
    <id>/skel.json  <id>/skel.atlas  <id>/atlas.webp（RGB + 单独透明通道合成，直通透明度）
    python tools/build_classic_bg.py <一代导出 zip 或 wizard1_d 目录>...
替换时 classic.classic_bg() 读它，build_skeleton 并进人物骨骼（只在二代进化动作里显示）。
"""
import io
import json
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), 'svwb_skinswap', 'data', 'classic_bg.zip')


def bundles(srcs):
    """(主战者 ID, 模型包字节)：zip 里或目录里的 a/ui_class_<id>.unity3d，后面的覆盖前面的。"""
    found = {}
    for s in srcs:
        if os.path.isdir(s):
            for root, _, fs in os.walk(s):
                for f in fs:
                    m = re.fullmatch(r'ui_class_(\d+)\.unity3d', f)
                    if m:
                        found[m.group(1)] = ('dir', os.path.join(root, f))
        else:
            z = zipfile.ZipFile(s)
            for i in z.infolist():
                m = re.search(r'(^|/)ui_class_(\d+)\.unity3d$', i.filename)
                if m:
                    found[m.group(2)] = ('zip', s, i.filename)
    for k, v in sorted(found.items(), key=lambda x: int(x[0])):
        yield k, (open(v[1], 'rb').read() if v[0] == 'dir' else zipfile.ZipFile(v[1]).read(v[2]))


def script(t):
    b = t.m_Script
    return bytes(b) if isinstance(b, (bytes, bytearray)) else b.encode('utf-8', 'surrogateescape')


def main(srcs):
    import UnityPy
    from PIL import Image
    n = 0
    with zipfile.ZipFile(OUT + '.tmp', 'w', zipfile.ZIP_STORED) as zo:
        for lid, data in bundles(srcs):
            env = UnityPy.load(data)
            tas = {o.read().m_Name: o.read() for o in env.objects if o.type.name == 'TextAsset'}
            atl = [k[:-6] for k in tas if k.endswith('.atlas')]
            bg = [a for a in atl if a != f'class_{lid}' and a.startswith(f'class_{lid}')]
            if len(atl) < 2 or not bg:
                continue
            name = bg[0]
            tex = {}
            for o in env.objects:
                if o.type.name == 'Texture2D':
                    t = o.read()
                    if t.m_Name in (name, name + '_A'):
                        tex[t.m_Name] = t.image
            img = tex[name].convert('RGB')
            img.putalpha(tex[name + '_A'].convert('RGBA').getchannel('R').resize(img.size)) if name + '_A' in tex else img.putalpha(255)
            bio = io.BytesIO()
            img.save(bio, 'WEBP', quality=92, method=5, alpha_quality=100)
            zo.writestr(f'{lid}/skel.json', script(tas[name]))
            zo.writestr(f'{lid}/skel.atlas', script(tas[name + '.atlas']))
            zo.writestr(f'{lid}/atlas.webp', bio.getvalue())
            j = json.loads(script(tas[name]).decode('utf-8-sig'))
            print(lid, name, img.size, '插槽', len(j.get('slots', [])), '动作', len(j.get('animations', {})), flush=True)
            n += 1
    os.replace(OUT + '.tmp', OUT)
    print(f'完成：{n} 位主战者有背景骨骼 → {OUT}（{os.path.getsize(OUT) / 1e6:.1f} MB）')


if __name__ == '__main__':
    main(sys.argv[1:])
