"""影之诗WB 帧率工具：一键开启 120 帧 / 恢复原版 60 帧。"""
import ctypes
import json
import os
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from svwb_skinswap import fps as core

VERSION = '1.0.3'
TITLE = '影之诗WB 帧率工具'
CONFIG = os.path.join(core.DATA_DIR, 'config.json')

BG = '#14122a'
CARD = '#1f1c3a'
FG = '#ece9ff'
DIM = '#a39fc4'
GOLD = '#f0c35a'
GREEN = '#6fdc8c'
RED = '#ff8a80'


def load_config():
    try:
        return json.load(open(CONFIG, encoding='utf-8'))
    except Exception:
        return {}


def save_config(cfg):
    try:
        os.makedirs(core.DATA_DIR, exist_ok=True)
        json.dump(cfg, open(CONFIG, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    except Exception:
        pass


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.busy = False
        root.title(f'{TITLE}  v{VERSION}')
        root.configure(bg=BG)
        root.minsize(560, 0)
        try:
            ico = os.path.join(getattr(sys, '_MEIPASS', os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                               'fps_icon.ico')
            if not os.path.exists(ico):
                ico = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools', 'fps_icon.ico')
            root.iconbitmap(ico)
        except Exception:
            pass

        f_title = ('Microsoft YaHei UI', 15, 'bold')
        f_big = ('Microsoft YaHei UI', 20, 'bold')
        f_txt = ('Microsoft YaHei UI', 10)
        f_small = ('Microsoft YaHei UI', 9)

        st = ttk.Style()
        try:
            st.theme_use('clam')
        except Exception:
            pass
        st.configure('TEntry', fieldbackground='#2a2650', foreground=FG, insertcolor=FG, bordercolor='#3a3570')
        st.configure('Dir.TButton', font=f_txt, padding=(10, 4), background='#2f2a5c', foreground=FG, bordercolor='#3a3570')
        st.map('Dir.TButton', background=[('active', '#3b3572')])
        st.configure('On.TButton', font=('Microsoft YaHei UI', 12, 'bold'), padding=(18, 10),
                     background=GOLD, foreground='#1a1530', bordercolor=GOLD)
        st.map('On.TButton', background=[('disabled', '#5a5270'), ('active', '#ffd77a')],
               foreground=[('disabled', '#8d86aa')])
        st.configure('Off.TButton', font=('Microsoft YaHei UI', 12, 'bold'), padding=(18, 10),
                     background='#3a3466', foreground=FG, bordercolor='#4a4380')
        st.map('Off.TButton', background=[('disabled', '#2a2648'), ('active', '#4a4380')],
               foreground=[('disabled', '#6f6990')])

        wrap = tk.Frame(root, bg=BG, padx=22, pady=18)
        wrap.pack(fill='both', expand=True)
        tk.Label(wrap, text=TITLE, font=f_title, bg=BG, fg=FG).pack(anchor='w')
        tk.Label(wrap, text='把游戏的帧率选项从「60 / 30」改成「120 / 60」，随时可以恢复原版。',
                 font=f_small, bg=BG, fg=DIM).pack(anchor='w', pady=(2, 12))

        row = tk.Frame(wrap, bg=BG)
        row.pack(fill='x')
        tk.Label(row, text='游戏目录', font=f_txt, bg=BG, fg=DIM).pack(side='left')
        self.dir_var = tk.StringVar(value=self.initial_dir())
        ent = ttk.Entry(row, textvariable=self.dir_var, font=f_txt)
        ent.pack(side='left', fill='x', expand=True, padx=8, ipady=3)
        ent.bind('<Return>', lambda e: self.refresh())
        ent.bind('<FocusOut>', lambda e: self.refresh())
        ttk.Button(row, text='浏览…', style='Dir.TButton', command=self.browse).pack(side='left')

        card = tk.Frame(wrap, bg=CARD, padx=18, pady=14)
        card.pack(fill='x', pady=14)
        tk.Label(card, text='当前状态', font=f_small, bg=CARD, fg=DIM).pack(anchor='w')
        self.state_lbl = tk.Label(card, text='…', font=f_big, bg=CARD, fg=FG)
        self.state_lbl.pack(anchor='w')
        self.detail_lbl = tk.Label(card, text='', font=f_small, bg=CARD, fg=DIM, justify='left', wraplength=500)
        self.detail_lbl.pack(anchor='w', pady=(2, 0))

        btns = tk.Frame(wrap, bg=BG)
        btns.pack(fill='x')
        self.on_btn = ttk.Button(btns, text='开启 120 帧', style='On.TButton', command=self.do_on)
        self.on_btn.pack(side='left', expand=True, fill='x', padx=(0, 6))
        self.off_btn = ttk.Button(btns, text='恢复原版 60 帧', style='Off.TButton', command=self.do_off)
        self.off_btn.pack(side='left', expand=True, fill='x', padx=(6, 0))

        hz = core.refresh_rate()
        tips = [
            '改完后重新打开游戏，在游戏设置里找到「帧率」，选 120。',
            '开启后游戏里的帧率选项是 120 / 60；恢复原版后回到 60 / 30。',
            '游戏更新后补丁可能被覆盖，再打开本工具点一次「开启 120 帧」就行。',
        ]
        if hz:
            tips.insert(0, f'显示器当前刷新率 {hz}Hz' + ('。' if hz >= 120 else
                                                    '，低于 120Hz：帧率开到 120 也只能看到刷新率那么多帧，'
                                                    '可以先在 Windows「显示设置 → 高级显示」里调高刷新率。'))
        self.tip_lbl = tk.Label(wrap, text='\n'.join('· ' + t for t in tips), font=f_small, bg=BG,
                                fg=RED if hz and hz < 120 else DIM, justify='left', wraplength=520)
        self.tip_lbl.pack(anchor='w', pady=(14, 6))

        self.log = tk.Text(wrap, height=4, bg='#0f0d22', fg=DIM, font=f_small, relief='flat',
                           highlightthickness=0, padx=8, pady=6, state='disabled', wrap='word')
        self.log.pack(fill='both', expand=True)
        wrap.bind('<Configure>', self.on_resize)
        self.refresh()

    def on_resize(self, ev):
        w = max(300, ev.width - 50)
        self.tip_lbl.configure(wraplength=w)
        self.detail_lbl.configure(wraplength=w - 40)

    # ---------------------------------------------------------------- 数据
    def initial_dir(self):
        g = self.cfg.get('game_dir')
        if g:
            return g
        found = core.guess_game_dirs()
        return found[0] if found else ''

    def write_log(self, msg):
        self.log.configure(state='normal')
        self.log.insert('end', msg + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def browse(self):
        d = filedialog.askdirectory(title='选择影之诗WB的游戏目录（里面有 …_Data 文件夹）',
                                    initialdir=self.dir_var.get() or None)
        if d:
            self.dir_var.set(os.path.normpath(d))
            self.refresh()

    def refresh(self):
        g = self.dir_var.get().strip().strip('"')
        try:
            s = core.status(g)
        except Exception as e:
            self.show('找不到游戏', RED, str(e) + '\n点「浏览…」选游戏安装目录（里面有 …_Data 文件夹的那一层）。', False, False)
            return
        if self.cfg.get('game_dir') != g:
            self.cfg['game_dir'] = g
            save_config(self.cfg)
        running = core.game_running(g)
        ver = f'游戏正在用的代码版本 {s["version"]}'
        extra = '\n游戏正在运行：改动要关掉游戏重新打开才生效。' if running else ''
        if s['state'] == '120':
            self.show('已开启 120 帧', GREEN, f'{ver}，帧率选项是 120 / 60。' + extra, s['can_on'], s['can_off'])
        elif s['state'] == '60':
            hint = '（游戏刚更新过，需要重新开启）' if s['can_off'] else ''
            self.show('原版（最高 60 帧）', FG, f'{ver}，帧率选项是 60 / 30。{hint}' + extra, s['can_on'], s['can_off'])
        elif s['state'] == 'mixed':
            self.show('只改了一半', GOLD, f'{ver}，两个文件状态不一致，点任一按钮统一一下。' + extra,
                      s['can_on'], s['can_off'])
        else:
            self.show('认不出游戏文件', RED,
                      f'{ver}：游戏可能更新了帧率相关的代码，这个版本的工具不敢改。\n' + (s.get('error') or ''),
                      False, s['can_off'])

    def show(self, text, color, detail, can_on, can_off):
        self.state_lbl.configure(text=text, fg=color)
        self.detail_lbl.configure(text=detail)
        self.on_btn.state(['!disabled'] if can_on and not self.busy else ['disabled'])
        self.off_btn.state(['!disabled'] if can_off and not self.busy else ['disabled'])

    def run(self, fn, done_msg):
        if self.busy:
            return
        g = self.dir_var.get().strip().strip('"')
        self.busy = True
        self.on_btn.state(['disabled'])
        self.off_btn.state(['disabled'])

        def work():
            msgs, err = [], None
            try:
                fn(g, log=msgs.append)
            except Exception as e:
                err = e

            def finish():
                self.busy = False
                for m in msgs:
                    self.write_log(m)
                if err:
                    self.write_log('失败：' + str(err))
                    messagebox.showerror(TITLE, '没有改成功：\n' + str(err))
                else:
                    self.write_log(done_msg)
                self.refresh()
            self.root.after(0, finish)
        threading.Thread(target=work, daemon=True).start()

    def do_on(self):
        self.run(core.enable_120, '完成。重新打开游戏，在游戏设置里把「帧率」选成 120。')

    def do_off(self):
        self.run(core.restore_60, '完成，已恢复原版。重新打开游戏生效。')


def cli(argv):
    """命令行用法（给脚本/测试用）：--status / --enable-120 / --restore-60 [游戏目录]。
    结果写到 %LOCALAPPDATA%/SVWBSkinSwap/fps120/last_cli.txt，退出码 0 成功、1 失败。"""
    cmd = argv[0]
    game = argv[1] if len(argv) > 1 else (load_config().get('game_dir') or (core.guess_game_dirs() or [''])[0])
    lines, code = [], 0
    try:
        if cmd == '--enable-120':
            core.enable_120(game, log=lines.append)
        elif cmd == '--restore-60':
            core.restore_60(game, log=lines.append)
        lines.append('status: ' + json.dumps(core.status(game), ensure_ascii=False))
    except Exception as e:
        lines.append('error: %s' % e)
        code = 1
    os.makedirs(core.DATA_DIR, exist_ok=True)
    with open(os.path.join(core.DATA_DIR, 'last_cli.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    try:
        print('\n'.join(lines))
    except Exception:
        pass
    return code


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ('--status', '--enable-120', '--restore-60'):
        sys.exit(cli(sys.argv[1:]))
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    try:
        root.tk.call('tk', 'scaling', root.winfo_fpixels('1i') / 72.0)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
