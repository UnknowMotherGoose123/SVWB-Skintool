"""手机版的 Python 入口。游戏文件都在 Android/data 下，App 自己打不开，经 GameFs（Shizuku 文件服务）拿文件描述符。"""
import os
import sys

from java import jclass

GameFs = jclass('io.github.svtoolbox.GameFs')
GAME_DIR = '/storage/emulated/0/Android/data/com.netease.yzs/files'


def gopen(path, mode='rb'):
    """打开游戏目录里的文件（mode：'rb' / 'wb' / 'r+b'）。"""
    m = {'rb': 'r', 'wb': 'w', 'r+b': 'rw'}[mode]
    fd = GameFs.openFd(path, m)
    if fd < 0:
        raise FileNotFoundError(path)
    return os.fdopen(fd, mode)


def glist(path):
    """[(是否目录, 大小, 修改时间毫秒, 名字)]；目录不存在返回 None。"""
    s = GameFs.list(path)
    if s is None:
        return None
    out = []
    for line in str(s).splitlines():
        kind, size, mtime, name = line.split('\t', 3)
        out.append((kind == 'd', int(size), int(mtime), name))
    return out


def selfcheck():
    lines = [f'Python {sys.version.split()[0]}，平台 {sys.platform}']
    for mod in ('lz4.block', 'PIL.Image', 'sqlite3', 'lzma', 'zlib'):
        try:
            m = __import__(mod, fromlist=['x'])
            lines.append(f'  {mod}：可用 {getattr(m, "__version__", "")}')
        except Exception as ex:
            lines.append(f'  {mod}：不可用（{ex}）')
    if GameFs.ready():
        lines.append('文件服务：' + str(GameFs.whoami()))
        top = glist(GAME_DIR)
        if top is None:
            lines.append('游戏目录不存在（游戏没装，或还没下载资源）')
        else:
            lines.append(f'游戏目录有 {len(top)} 项：' + '、'.join(n for _, _, _, n in top[:20]))
            # 试读一个文件的开头，确认通过文件描述符能读
            for is_dir, size, _, name in top:
                if not is_dir and size > 0:
                    with gopen(f'{GAME_DIR}/{name}') as fp:
                        head = fp.read(16)
                    lines.append(f'读 {name} 开头 16 字节：{head.hex()}')
                    break
    else:
        lines.append('文件服务未启动')
    return '\n'.join(lines)
