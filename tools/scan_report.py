"""影之诗工具箱 · 诊断扫描：收集换皮工具的日志和游戏里语音包的状态，打成一个 zip 放到桌面，发给作者排查。
只读，不改游戏和工具的任何文件。打包：pyinstaller --onefile --console tools/scan_report.py
"""
import glob
import io
import json
import os
import re
import sqlite3
import sys
import time
import zipfile
import hashlib

try:
    import xxhash
except ImportError:
    xxhash = None


def say(*a):
    print(*a, flush=True)


def data_dirs():
    """换皮工具的数据目录（默认 %LOCALAPPDATA%\\SVWBSkinSwap；便携模式是 exe 旁边的 data）。"""
    out = []
    la = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    out.append(os.path.join(la, 'SVWBSkinSwap'))
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))
    for d in [here, os.path.join(os.path.expanduser('~'), 'Desktop'), os.path.join(os.path.expanduser('~'), 'Downloads')]:
        out.append(os.path.join(d, 'data'))
    return [d for d in out if os.path.isfile(os.path.join(d, 'config.json')) or os.path.isfile(os.path.join(d, 'app.log'))]


def find_persist(game_dir):
    cands = [game_dir, os.path.join(game_dir, 'Persistent')] + glob.glob(os.path.join(game_dir, '*_Data', 'Persistent'))
    for c in cands:
        if os.path.isfile(os.path.join(c, 'meta')):
            return c
    return None


def xxh64_signed(b):
    v = xxhash.xxh64_intdigest(b)
    return v - (1 << 64) if v >= (1 << 63) else v


def main():
    say('影之诗工具箱 · 诊断扫描（只读，不会改任何文件）')
    say('')
    rep = io.StringIO()

    def w(*a):
        print(*a, file=rep)

    w('扫描时间', time.strftime('%Y-%m-%d %H:%M:%S'))
    zbuf = io.BytesIO()
    z = zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED)
    dirs = data_dirs()
    w('工具数据目录', dirs or '没找到')
    game_dir, states, cfg = None, [], {}
    for i, d in enumerate(dirs):
        pre = f'data{i}/'
        say('读取工具数据：', d)
        lp = os.path.join(d, 'app.log')
        if os.path.isfile(lp):
            b = open(lp, 'rb').read()
            z.writestr(pre + 'app.log', b[-1500000:])
        cp = os.path.join(d, 'config.json')
        if os.path.isfile(cp):
            z.write(cp, pre + 'config.json')
            try:
                cfg = json.load(open(cp, encoding='utf-8'))
                game_dir = game_dir or cfg.get('game_dir')
            except Exception as ex:
                w('config.json 读不了', ex)
        for sp in glob.glob(os.path.join(d, 'state_*.json')):
            z.write(sp, pre + os.path.basename(sp))
            try:
                states.append(json.load(open(sp, encoding='utf-8')))
            except Exception:
                pass
        w('目录内容', d, sorted(os.listdir(d)))
    for k in ('swaps', 'classic', 'last_version'):
        if k in cfg:
            w(f'设置 {k}:', json.dumps(cfg[k], ensure_ascii=False))
    w('游戏目录', game_dir)
    persist = find_persist(game_dir) if game_dir else None
    w('Persistent', persist)
    if persist:
        say('读取游戏资源索引：', persist)
        meta = os.path.join(persist, 'meta')
        st = os.stat(meta)
        w('meta 大小/修改时间', st.st_size, time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime)))
        rows = []
        try:
            from pathlib import Path
            con = sqlite3.connect(Path(meta).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
            rows = list(con.execute('select n,h,l,c from a'))
            con.close()
        except Exception as ex:
            w('meta 读不了（国际服 meta 是加密的）：', ex)
        replaced = {}
        for s in states:
            for h, rec in (s.get('files') or {}).items():
                replaced[h] = rec
        w('工具记录里改过的文件数', len(replaced))
        w('')
        w('== 对战语音包 dx_btl_*.pck ==')
        w('编号  长度  长度%32  文件状态  校验(xxh64 与索引一致?)  工具改过?')
        dx = [(n, h, l, c) for n, h, l, c in rows if re.search(r'dx_btl_\d+\.pck$', n)]
        say(f'检查 {len(dx)} 个对战语音包…')
        for n, h, l, c in sorted(dx, key=lambda r: r[0]):
            sid = re.search(r'dx_btl_(\d+)', n).group(1)
            p = os.path.join(persist, 'dat', h[:2], h)
            if not os.path.isfile(p):
                w(sid, l, l % 32, '没下载', '-', '改过' if h in replaced else '')
                continue
            b = open(p, 'rb').read()
            ok = '-'
            if xxhash:
                ok = '一致' if xxh64_signed(b) == c else '不一致(游戏会整包不用)'
            mod = ''
            if h in replaced:
                new = replaced[h].get('new')
                mod = '改过·现在是工具写的版本' if new == hashlib.sha1(b).hexdigest() else '改过·但现在不是工具写的版本(被游戏还原?)'
            w(sid, l, l % 32, '大小对' if len(b) == l else f'大小不对({len(b)})', ok, mod)
        w('')
        w('== 工具改过的全部文件（按资源名） ==')
        byh = {h: n for n, h, l, c in rows}
        for h, rec in sorted(replaced.items(), key=lambda kv: byh.get(kv[0], '')):
            p = os.path.join(persist, 'dat', h[:2], h)
            cur = ''
            if os.path.isfile(p):
                cur = '工具版本' if hashlib.sha1(open(p, 'rb').read()).hexdigest() == rec.get('new') else '不是工具版本'
            w(byh.get(h, '(索引里已经没有这个文件，游戏可能更新过)'), h, cur)
    # 游戏自己的运行日志（资源加载失败、重新下载等都记在这里）
    low = os.path.join(os.path.expanduser('~'), 'AppData', 'LocalLow')
    for lp in glob.glob(os.path.join(low, '*', '*', 'Player*.log')):
        if re.search(r'影之诗|Shadowverse|svwb', lp, re.I):
            say('读取游戏日志：', lp)
            tag = re.sub(r'[^\w.-]+', '_', os.path.relpath(lp, low))
            z.writestr('game/' + tag, open(lp, 'rb').read()[-3000000:])
            w('游戏日志', lp, time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(lp))))
    z.writestr('诊断报告.txt', rep.getvalue())
    z.close()
    desk = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.expanduser('~'), 'Desktop')
    if not os.path.isdir(desk):
        desk = os.path.dirname(os.path.abspath(sys.executable))
    out = os.path.join(desk, f'影之诗工具箱诊断_{time.strftime("%m%d_%H%M%S")}.zip')
    open(out, 'wb').write(zbuf.getvalue())
    say('')
    say('完成！诊断文件已保存到：')
    say('  ' + out)
    say('把这个 zip 发回给作者就行。')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        say('扫描出错了，请把上面的报错截图发给作者。')
    try:
        input('\n按回车键关闭…')
    except EOFError:
        pass
