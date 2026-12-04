"""烘焙全部二代战斗模型（Prefabs/LeaderSkin/class_*）进化动作里的特效层，存成 svwb_skinswap/data/wb_fx.zip（打进 exe）。
一代主战者换进二代皮肤后，替换时用它把二代的进化特效（背景光、风、光环、魔法阵……）拼回一代骨骼（classic.graft_fx）。
    python tools/build_classic_fx.py <游戏目录> <spine-core 4.2 iife.js> [输出 zip]
只读游戏文件。zip 里：index.json {皮肤 ID: 骨骼 sha1}、<sha1>.json（同样的动作只存一份，别名见 alias）。
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def main(game, core_js, out=None):
    import re
    import UnityPy
    from svwb_skinswap import core, classic
    out = out or os.path.join(os.path.dirname(HERE), 'svwb_skinswap', 'data', 'wb_fx.zip')
    tmp = tempfile.mkdtemp(prefix='wbfx_')
    sw = core.SkinSwapper(game, os.path.join(tmp, 'state'), log=lambda *a: None)
    rows = sw._rows()
    names = sorted(n for n in rows if re.fullmatch(r'Prefabs/LeaderSkin/class_\d+', n))
    items, sha = [], {}
    for n in names:
        sid = n.rsplit('_', 1)[1]
        r = rows[n]
        if not sw._file_ok(r):
            continue
        data = sw._read_orig(r)
        if not data:
            continue
        env = UnityPy.load(data)
        tas = [o.read() for o in env.objects if o.type.name == 'TextAsset']
        sks = [t for t in tas if t.m_Name.endswith('.skel')]
        if not sks:
            continue
        t = max(sks, key=lambda x: len(classic._script_bytes(x)))
        base = t.m_Name[:-5]
        at = next((x for x in tas if x.m_Name == base + '.atlas'), None)
        if at is None:
            continue
        b = classic._script_bytes(t)
        h = hashlib.sha1(b).hexdigest()
        sha[sid] = h
        p = os.path.join(tmp, h)
        open(p + '.skel', 'wb').write(b)
        open(p + '.atlas', 'wb').write(classic._script_bytes(at))
        items.append({'id': h, 'skel': p + '.skel', 'atlas': p + '.atlas'})
    uniq = list({it['id']: it for it in items}.values())
    print('战斗模型', len(names), '个，读到', len(sha), '个，不同骨骼', len(uniq), '个', flush=True)
    res = {}
    for i in range(0, len(uniq), 12):
        lst = os.path.join(tmp, 'list.json')
        json.dump(uniq[i:i + 12], open(lst, 'w'))
        r = subprocess.run(['node', os.path.join(HERE, 'classic_fx.js'), core_js, lst, os.path.join(tmp, 'fx.json')],
                           capture_output=True, text=True, encoding='utf-8')
        if r.returncode:
            print(r.stderr[-1500:])
            continue
        res.update(json.load(open(os.path.join(tmp, 'fx.json'), encoding='utf-8')))
        print(f'{min(i + 12, len(uniq))}/{len(uniq)}', flush=True)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    total, n_ok = 0, 0
    with zipfile.ZipFile(out + '.tmp', 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for h, v in res.items():
            if 'error' in v:
                print('失败', h, v['error'][:300])
                continue
            if not v['slots']:
                continue
            # 同样的动作只存一份（a1/a2/a3 往往一样，只是台词不同）
            seen, anims, alias = {}, {}, {}
            for an, a in v['anims'].items():
                k = json.dumps(a, sort_keys=True)
                if k in seen:
                    alias[an] = seen[k]
                else:
                    seen[k] = an
                    anims[an] = a
            v['anims'], v['alias'] = anims, alias
            s = json.dumps(v, separators=(',', ':'))
            z.writestr(h + '.json', s)
            total += len(s)
            n_ok += 1
        z.writestr('index.json', json.dumps({k: h for k, h in sha.items() if h in res and res[h].get('slots')}))
    os.replace(out + '.tmp', out)
    print(f'完成：{n_ok} 个骨骼有进化特效，原始 {total / 1e6:.1f} MB → {out}（{os.path.getsize(out) / 1e6:.1f} MB）')


if __name__ == '__main__':
    main(*sys.argv[1:])
