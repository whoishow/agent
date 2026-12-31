#!/usr/bin/env python3
"""把当前改动存一版 git: 每改完一版就 commit, 除非用户说不要。

用法:
    python3 gsave.py                      # 自动写一条含改动文件列表的提交信息
    python3 gsave.py "调整图标配色"        # 自定义提交信息
    python3 gsave.py -m "..." --stat       # 提交后只看统计
    python3 gsave.py --log                 # 看最近 10 版
    python3 gsave.py --show                # 看上一版改了什么(红绿)
"""
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
NO_COLOR = bool(os.environ.get("NO_COLOR"))
G = "\x1b[38;2;63;185;80m"
R = "\x1b[38;2;248;81;73m"
C = "\x1b[38;2;83;145;254m"
D = "\x1b[38;2;130;140;155m"
B = "\x1b[1m"
OFF = "\x1b[0m"


def paint(s, col):
    return s if NO_COLOR else col + s + OFF


def git(*args, capture=True):
    p = subprocess.run(["git", *args], cwd=BASE,
                       stdout=subprocess.PIPE if capture else None,
                       stderr=subprocess.STDOUT if capture else None,
                       text=True)
    return p.returncode, (p.stdout or "")


def main(argv):
    args = sys.argv[1:]
    if "--log" in args:
        rc, out = git("log", "--oneline", "--stat", "-n", "10", "--date=short",
                      "--pretty=format:%h %ad %s")
        print(out or "还没有任何提交")
        return rc
    if "--show" in args:
        rc, out = git("show", "--stat", "--pretty=medium", "HEAD")
        print(out)
        rc2, d = git("show", "--format=", "HEAD")
        for line in d.splitlines():
            if line.startswith("+"):
                print(paint(line, G))
            elif line.startswith("-"):
                print(paint(line, R))
            else:
                print(line)
        return rc
    msg = None
    for a in args:
        if not a.startswith("-"):
            msg = a
            break
    if git("rev-parse", "--is-inside-work-tree")[0] != 0:
        print("当前目录不是 git 仓库; 先跑 git init", file=sys.stderr)
        return 1
    rc, st = git("status", "--porcelain")
    changed = [l for l in st.splitlines() if l.strip()]
    if not changed:
        print(paint("没有需要提交的改动", D))
        return 0
    git("add", "-A")
    if not msg:
        files = []
        for l in changed:
            f = l[3:].strip().split(" -> ")[-1]
            if f not in files:
                files.append(f)
        msg = "更新 " + ", ".join(files[:3]) + (" 等 %d 个文件" % len(files) if len(files) > 3 else "")
    rc, out = git("commit", "-m", msg, "-q")
    if rc != 0:
        print(out)
        return rc
    rc, head = git("log", "-1", "--pretty=format:%h %s")
    print(paint("已提交 " + head, B))
    rc, num = git("show", "--numstat", "--format=", "HEAD")
    tot_a = tot_d = 0
    for line in num.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        a, d, f = parts
        tot_a += int(a) if a.isdigit() else 0
        tot_d += int(d) if d.isdigit() else 0
        print("  %-28s %s %s" % (f, paint("+" + a, G), paint("-" + d, R)))
    print(paint("共 +%d -%d" % (tot_a, tot_d), D))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except BrokenPipeError:
        os._exit(0)
