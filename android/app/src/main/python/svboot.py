"""App 启动时调用。开发用：Android/data/io.github.svtoolbox/files/py/ 存在时优先从这里加载 Python 代码，
改 Python 代码后用 adb push 到这里、重开 App 就生效，不用重新安装。正式版里这个目录不存在，没有影响。"""
import os
import sys


def setup(ext_files_dir):
    d = os.path.join(ext_files_dir, 'py')
    if os.path.isdir(d) and d not in sys.path:
        sys.path.insert(0, d)
        return d
    return ''
