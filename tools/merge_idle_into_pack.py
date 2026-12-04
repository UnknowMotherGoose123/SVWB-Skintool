"""将外置「影之诗赛马娘动画数据.zip」整合写进高清一代主战者数据包（.svpack）内 `idle/` 目录。

用法：
    python tools/merge_idle_into_pack.py [--pack 高清数据包.svpack] [--idle 赛马娘动画.zip] [--out 输出.svpack]
不指定 --out 时原位安全原子替换 --pack。
"""
import argparse
import json
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PACK = os.path.join(ROOT, '影之诗一代主战者数据包-高清-v2.svpack')
DEFAULT_IDLE = os.path.join(ROOT, '影之诗赛马娘动画数据.zip')


def merge(pack_path: str, idle_path: str, out_path: str = None):
    out_path = out_path or pack_path
    tmp_path = out_path + '.tmp'
    t0 = time.perf_counter()

    with zipfile.ZipFile(pack_path, 'r') as z_pack, zipfile.ZipFile(idle_path, 'r') as z_idle:
        meta = json.loads(z_pack.read('pack.json').decode('utf-8'))
        idle_infos = z_idle.infolist()
        idle_leaders = sorted({i.filename.split('/')[0] for i in idle_infos if i.filename.endswith('/meta.json')})
        meta['idle'] = {
            'integrated': True,
            'source': os.path.basename(idle_path),
            'leaders': idle_leaders,
            'entries': len(idle_infos),
            'merged_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        }

        pack_infos = [i for i in z_pack.infolist() if i.filename != 'pack.json' and not i.filename.startswith('idle/')]
        total = len(pack_infos) + len(idle_infos) + 1
        print(f'准备整合：原包 {len(pack_infos)} 项 + 赛马娘动画 {len(idle_infos)} 项（{len(idle_leaders)} 位主战者）')

        with zipfile.ZipFile(tmp_path, 'w', allowZip64=True) as z_out:
            z_out.writestr('pack.json', json.dumps(meta, ensure_ascii=False).encode('utf-8'),
                           compress_type=zipfile.ZIP_DEFLATED)
            done = 1
            for info in pack_infos:
                data = z_pack.read(info.filename)
                comp = info.compress_type
                zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                zi.compress_type = comp
                z_out.writestr(zi, data)
                done += 1
                if done % 2000 == 0:
                    print(f'  写入原包条目 {done}/{total}...')

            for info in idle_infos:
                data = z_idle.read(info.filename)
                zi = zipfile.ZipInfo('idle/' + info.filename, date_time=info.date_time)
                zi.compress_type = zipfile.ZIP_DEFLATED if info.filename.endswith(('.json', '.atlas')) else info.compress_type
                z_out.writestr(zi, data)
                done += 1
                if done % 1000 == 0:
                    print(f'  写入赛马娘条目 {done}/{total}...')

    os.replace(tmp_path, out_path)
    dt = time.perf_counter() - t0
    print(f'整合完成：{out_path} ({os.path.getsize(out_path) / (1024 ** 3):.3f} GiB)，用时 {dt:.1f}s')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pack', default=DEFAULT_PACK)
    ap.add_argument('--idle', default=DEFAULT_IDLE)
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    merge(args.pack, args.idle, args.out)


if __name__ == '__main__':
    main()
