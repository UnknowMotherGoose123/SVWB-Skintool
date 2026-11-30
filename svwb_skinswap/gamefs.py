"""游戏目录的文件访问层。

电脑版直接读写本地文件（LocalFS，就是原来的 os/open/shutil 调用）。手机版的游戏目录在 Android/data 下，
App 自己读写不了，要经 Shizuku 文件服务，启动时用 set_backend() 换成手机版的实现。
只有“游戏目录里的文件”走这里；工具自己的备份、缓存、配置还是普通文件操作。
"""
import os
import shutil


class LocalFS:
    def getsize(self, p):
        """文件大小；不存在返回 -1。"""
        try:
            return os.path.getsize(p)
        except OSError:
            return -1

    def exists(self, p):
        return os.path.exists(p)

    def isfile(self, p):
        return os.path.isfile(p)

    def isdir(self, p):
        return os.path.isdir(p)

    def stat_key(self, p):
        """(修改时间纳秒, 大小)，不存在返回 None。用来判断文件有没有变。"""
        try:
            st = os.stat(p)
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def read(self, p):
        with open(p, 'rb') as fp:
            return fp.read()

    def write_atomic(self, p, data):
        """先写临时文件再替换，替换前游戏读到的始终是完整文件。"""
        tmp = p + '.svwbtmp'
        with open(tmp, 'wb') as fp:
            fp.write(data)
        os.replace(tmp, p)

    def copy_out(self, src, dst):
        """游戏目录里的文件 → 本地文件。"""
        shutil.copyfile(src, dst)

    def copy_in(self, src, dst):
        """本地文件 → 游戏目录（原子替换）。"""
        tmp = dst + '.svwbtmp'
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)

    def local_path(self, p, cache_dir=None):
        """拿到一个能直接交给 sqlite3 等库打开的本地路径（电脑版就是原路径）。"""
        return p

    def listdir(self, p):
        """目录里的名字；目录不存在返回 []。"""
        try:
            return os.listdir(p)
        except OSError:
            return []

    def remove(self, p):
        try:
            os.remove(p)
        except OSError:
            pass

    def makedirs(self, p):
        os.makedirs(p, exist_ok=True)


FS = LocalFS()


def set_backend(fs):
    global FS
    FS = fs


def fs():
    return FS
