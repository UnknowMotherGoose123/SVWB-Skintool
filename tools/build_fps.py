"""把帧率工具打包成单个 exe：在项目根目录运行
    pip install pyinstaller pillow
    python tools\\build_fps.py
输出：dist\\影之诗WB帧率工具.exe
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = '影之诗WB帧率工具'
TMP = 'SVWBFps'


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    icon = os.path.join(ROOT, 'tools', 'fps_icon.ico')
    if not os.path.exists(icon):
        subprocess.check_call([sys.executable, os.path.join(ROOT, 'tools', 'make_fps_icon.py'), icon])
    dist = os.path.join(ROOT, 'dist')
    work = os.path.join(ROOT, 'build', TMP)
    cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed',
           '--name', TMP, '--icon', icon, '--add-data', icon + os.pathsep + '.',
           '--distpath', dist, '--workpath', work, '--specpath', work,
           '--collect-submodules', 'svwb_fps',
           # 只用标准库 + tkinter，下面这些都用不到
           '--exclude-module', 'PIL', '--exclude-module', 'numpy', '--exclude-module', 'UnityPy',
           '--exclude-module', 'ssl', '--exclude-module', '_ssl', '--exclude-module', '_hashlib',
           '--exclude-module', 'setuptools', '--exclude-module', 'pkg_resources', '--exclude-module', 'distutils',
           '--exclude-module', 'xmlrpc', '--exclude-module', 'unittest', '--exclude-module', 'pydoc',
           os.path.join(ROOT, 'run_fps.py')]
    subprocess.check_call(cmd, cwd=ROOT)
    src = os.path.join(dist, TMP + '.exe')
    dst = os.path.join(dist, NAME + '.exe')
    if os.path.exists(dst):
        os.remove(dst)
    shutil.move(src, dst)
    print('完成：', dst, round(os.path.getsize(dst) / 1048576, 1), 'MB')


if __name__ == '__main__':
    main()
