"""手机版的游戏目录访问实现（替换 svwb_skinswap.gamefs.LocalFS）：全部经 Shizuku 文件服务（shell 身份）读写。"""
import os
import posixpath
import time

from svmobile import GameFs, gopen


class ShizukuFS:
    TTL = 10.0                    # 目录列表缓存几秒（查几千个文件是否下载时，整个 dat 只列一次）

    def __init__(self):
        self._local = {}          # 游戏文件 → (stat_key, 本地副本路径)
        self._dirs = {}           # 目录 → (时间, {名字: (是否目录, 大小, 修改时间毫秒)} 或 None)

    @staticmethod
    def _norm(p):
        return p.replace('\\', '/').rstrip('/')

    def prefetch(self, root):
        """一次拿到 root 下整棵目录树（经管道传回），填满目录缓存。查几千个文件前先调一次。"""
        root = self._norm(root)
        fd = GameFs.listTreeFd(root)
        if fd < 0:
            return False
        now = time.monotonic()
        tree = {root: {}}
        with os.fdopen(fd, 'r', encoding='utf-8') as fp:
            for line in fp:
                kind, size, mtime, rel = line.rstrip('\n').split('\t', 3)
                parent, name = posixpath.split(f'{root}/{rel}')
                tree.setdefault(parent, {})[name] = (kind == 'd', int(size), int(mtime))
                if kind == 'd':
                    tree.setdefault(f'{root}/{rel}', {})
        for d, ents in tree.items():
            self._dirs[d] = (now, ents)
        return True

    def _listing(self, d):
        d = self._norm(d)
        now = time.monotonic()
        hit = self._dirs.get(d)
        if hit and now - hit[0] < self.TTL:
            return hit[1]
        if '/dat/' in d + '/' and not d.endswith('/dat'):
            # dat 下面几百个子目录：第一次碰到就把整个 dat 一次列出来
            base = d[:d.index('/dat') + 4]
            hit = self._dirs.get(base)
            if not (hit and now - hit[0] < self.TTL) and self.prefetch(base):
                hit = self._dirs.get(d)
                if hit:
                    return hit[1]
        s = GameFs.list(d)
        ents = None
        if s is not None:
            ents = {}
            for line in str(s).splitlines():
                kind, size, mtime, n = line.split('\t', 3)
                ents[n] = (kind == 'd', int(size), int(mtime))
        self._dirs[d] = (now, ents)
        return ents

    def _forget(self, p):
        self._dirs.pop(posixpath.dirname(self._norm(p)), None)

    def _entry(self, p):
        """父目录里这一项：(是否目录, 大小, 修改时间毫秒) 或 None。"""
        parent, name = posixpath.split(self._norm(p))
        ents = self._listing(parent)
        return None if ents is None else ents.get(name)

    def getsize(self, p):
        e = self._entry(p)
        return -1 if e is None or e[0] else e[1]

    def exists(self, p):
        return self._entry(p) is not None

    def isfile(self, p):
        e = self._entry(p)
        return e is not None and not e[0]

    def isdir(self, p):
        return self._listing(p.rstrip('/')) is not None

    def stat_key(self, p):
        e = self._entry(p)
        return None if e is None or e[0] else (e[2] * 1000000, e[1])

    def read(self, p):
        with gopen(p) as fp:
            return fp.read()

    def write_atomic(self, p, data):
        tmp = p + '.svwbtmp'
        self._forget(p)
        with gopen(tmp, 'wb') as fp:
            fp.write(data)
        self._forget(p)
        if not GameFs.rename(tmp, p):
            GameFs.delete(tmp)
            raise OSError(f'替换失败：{p}')

    def copy_out(self, src, dst):
        with gopen(src) as fi, open(dst, 'wb') as fo:
            while True:
                b = fi.read(1 << 20)
                if not b:
                    break
                fo.write(b)

    def copy_in(self, src, dst):
        with open(src, 'rb') as fp:
            self.write_atomic(dst, fp.read())

    def listdir(self, p):
        return sorted((self._listing(p) or {}).keys())

    def remove(self, p):
        self._forget(p)
        GameFs.delete(p)

    def makedirs(self, p):
        self._forget(p + '/x')
        GameFs.mkdirs(p)

    def local_path(self, p, cache_dir=None):
        """sqlite3 只能打开本地文件：游戏里的 meta 拷一份到 App 自己的目录，文件变了才重新拷。"""
        key = self.stat_key(p)
        hit = self._local.get(p)
        if hit and hit[0] == key and os.path.exists(hit[1]):
            return hit[1]
        d = cache_dir or os.environ.get('TMPDIR') or '/data/local/tmp'
        os.makedirs(d, exist_ok=True)
        local = os.path.join(d, 'game_' + posixpath.basename(self._norm(p)) + '.local')
        tmp = local + '.tmp'
        self.copy_out(p, tmp)
        os.replace(tmp, local)
        self._local[p] = (key, local)
        return local


def install():
    """把电脑版代码里的游戏目录访问换成走 Shizuku。"""
    from svwb_skinswap import gamefs
    if not isinstance(gamefs.FS, ShizukuFS):
        gamefs.set_backend(ShizukuFS())
    return gamefs.FS
