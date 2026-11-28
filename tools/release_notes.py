"""生成 GitHub Release 的发布说明（GitHub Actions 里运行）：
    python tools/release_notes.py <exe 路径> <输出文件>
内容 = 当前提交的说明（去掉 Co-Authored-By 署名行）+ 一行 “SHA256 (exe 文件名): 校验值”。
工具升级后弹出的更新公告、自动更新时的校验都会读它。全程按 UTF-8 处理，避免 Windows 机器上中文乱码。
"""
import hashlib
import os
import subprocess
import sys


def main():
    exe, out = sys.argv[1], sys.argv[2]
    msg = subprocess.run(['git', 'log', '-1', '--format=%B'], capture_output=True, check=True).stdout.decode('utf-8')
    lines = [x.rstrip() for x in msg.replace('\r\n', '\n').split('\n') if not x.strip().lower().startswith('co-authored-by:')]
    h = hashlib.sha256()
    with open(exe, 'rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    body = '\n'.join(lines).strip() + f'\n\nSHA256 ({os.path.basename(exe)}): {h.hexdigest()}\n'
    with open(out, 'w', encoding='utf-8', newline='\n') as fp:
        fp.write(body)
    sys.stdout.buffer.write(body.encode('utf-8'))


if __name__ == '__main__':
    main()
