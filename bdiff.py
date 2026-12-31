#!/usr/bin/env python3
"""把最近一次改动按 git 风格列出来: 红=删除 绿=新增, 每个文件带 +x/-y 统计。

用法:
    python3 bdiff.py                # 每个被改过的文件, 拿最新备份和现在的文件比
    python3 bdiff.py -n 3           # 最多看 3 个文件
    python3 bdiff.py agent.py       # 只看某个文件
    python3 bdiff.py --stat         # 只看 +x/-y 汇总
    python3 bdiff.py --list         # 最近 10 份备份
"""
import difflib
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
BACKUP_DIR = os.path.join(BASE, ".agent", "backups")
INDEX = os.path.join(BACKUP_DIR, "index.json")

NO_COLOR = bool(os.environ.get("NO_COLOR"))
C_RED = "\x1b[38;2;248;81;73m"
C_GRN = "\x1b[38;2;63;185;80m"
C_CYN = "\x1b[38;2;83;145;254m"
C_DIM = "\x1b[38;2;130;140;155m"
C_BOLD = "\x1b[1m"
C_OFF = "\x1b[0m"


def c(s, col):
    return s if NO_COLOR else col + s + C_OFF


def read_lines(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return None


def load_index():
    try:
        with open(INDEX, encoding="utf-8") as f:
            idx = json.load(f)
        return idx if isinstance(idx, list) else []
    except (OSError, ValueError):
        return []


def entries_newest_first():
    """索引按追加顺序, 倒序即最新在前; 只留 kind=file。"""
    out = []
    for e in reversed(load_index()):
        if not isinstance(e, dict) or e.get("kind") != "file":
            continue
        src = os.path.join(BACKUP_DIR, str(e.get("file", "")))
        tgt = str(e.get("target", ""))
        if os.path.isfile(src) and tgt:
            out.append((src, tgt, str(e.get("ts", ""))))
    return out


def short_name(tgt):
    try:
        rel = os.path.relpath(tgt, BASE)
    except ValueError:
        rel = tgt
    return rel if not rel.startswith("..") else tgt


def diff_one(src, tgt):
    """返回 (added, removed, diff 行列表); 内容一样返回 (0, 0, [])"""
    old = read_lines(src)
    new = read_lines(tgt)
    if new is None:
        return 0, 0, []
    old = old or []
    if old == new:
        return 0, 0, []
    name = short_name(tgt)
    d = list(difflib.unified_diff(old, new, fromfile="a/" + name, tofile="b/" + name, lineterm="", n=2))
    add = sum(1 for l in d if l.startswith("+") and not l.startswith("+++"))
    rem = sum(1 for l in d if l.startswith("-") and not l.startswith("---"))
    colored = []
    for l in d:
        if l.startswith("+++") or l.startswith("---"):
            colored.append(c(l, C_BOLD))
        elif l.startswith("@@"):
            colored.append(c(l, C_CYN))
        elif l.startswith("+"):
            colored.append(c(l, C_GRN))
        elif l.startswith("-"):
            colored.append(c(l, C_RED))
        else:
            colored.append(l)
    return add, rem, colored


def main(argv):
    limit = 6
    only = None
    stat_only = False
    show_list = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--stat":
            stat_only = True
        elif a == "--list":
            show_list = True
        elif a in ("-n", "--num") and i + 1 < len(argv):
            try:
                limit = max(1, int(argv[i + 1]))
            except ValueError:
                pass
            i += 1
        elif not a.startswith("-"):
            only = a
        i += 1

    ents = entries_newest_first()
    if show_list:
        print(c("最近备份 (新→旧)", C_BOLD))
        for src, tgt, ts in ents[:10]:
            print("  %s  %s  %s" % (c(ts[5:], C_DIM), os.path.basename(src), short_name(tgt)))
        return 0

    seen, picked = set(), []
    for src, tgt, ts in ents:
        key = os.path.realpath(tgt)
        if key in seen:
            continue
        seen.add(key)
        if only:
            if only not in key and only != os.path.basename(tgt):
                continue
        elif not key.startswith(os.path.realpath(BASE) + os.sep):
            continue                      # 别把邻接仓库的备份混进来
        add, rem, body = diff_one(src, tgt)
        if not body:
            continue
        picked.append((tgt, src, ts, add, rem, body))
        if len(picked) >= limit:
            break

    if not picked:
        print(c("没有未记录的改动 (当前文件与最新备份一致)", C_DIM))
        return 0

    tot_a = tot_r = 0
    for tgt, src, ts, add, rem, body in picked:
        tot_a += add
        tot_r += rem
        head = "%s  %s  %s" % (c(short_name(tgt), C_BOLD), c("+%d" % add, C_GRN), c("-%d" % rem, C_RED))
        print(head + "  " + c(ts, C_DIM))
        if not stat_only:
            print("\n".join(body))
        print()
    print(c("共 %d 个文件  " % len(picked), C_BOLD) + c("+%d" % tot_a, C_GRN) + " " + c("-%d" % tot_r, C_RED))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except BrokenPipeError:            # 接 head/less 提前关闭时安静退出
        os._exit(0)
