#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
DeepSeek Agent - single-file AI agent
  python agent.py                    交互式终端
  python agent.py 帮我优化 utils.py    交代一件具体的事，办完退出
                                       工作目录 = 启动时的目录，随时可用一句话切换
依赖: 仅 Python 标准库
平台: Windows / Linux / macOS / Termux
热键: Ctrl+C 任务中发停止信号, 空闲时退出
记忆: 用户记忆 [跨项目] 存在程序目录 .agent_user/ ; 项目记忆与概括存在 <工作目录>/.agent/
退出码: 0 成功 / 1 失败或未执行 / 130 用户中断
"""
import os, sys, json, re, time, shutil, difflib, socket, ipaddress, unicodedata, signal, hashlib, shlex
import threading, subprocess, platform, atexit, contextlib, tempfile, math
import urllib.request, urllib.error
from collections import OrderedDict
from urllib.parse import urlparse

# ---------- UTF-8 ----------
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUNBUFFERED", "1")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ---------- Platform ----------
PLAT = platform.system()
IS_WIN = PLAT == "Windows"
IS_TERMUX = (
    os.environ.get("TERMUX_VERSION")
    or "com.termux" in os.environ.get("PREFIX", "")
    or os.path.exists("/data/data/com.termux/files/usr")
)
if IS_WIN:
    os.environ.setdefault("PYTHONLEGACYWINDOWSSTDIO", "0")

HAS_READLINE = False
try:
    import readline  # noqa: F401
    HAS_READLINE = True
    try:
        readline.set_history_length(500)
    except Exception:
        pass
except Exception:
    pass

_ANSI_SEQ = re.compile(r"\x1b\[[0-9;]*m")

def _rl_prompt(s):
    r"""给 readline 的提示符: 不可见序列用 \x01..\x02 包住, 否则 readline 把 ANSI 也算成
    宽度, 长输入换行后光标算错位 -> 打的字看不见或错位。没有 readline 时原样返回"""
    if HAS_READLINE and not IS_WIN:
        return _ANSI_SEQ.sub(lambda m: "\x01" + m.group(0) + "\x02", s)
    return s

# ---------- Paths ----------
def _exe_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))

_EXE_DIR = _exe_dir()
KEY_FILE = os.path.join(_EXE_DIR, "key.txt")

# 用户级记忆: 永远跟着程序自己走，跨项目共享
USER_HOME = os.path.join(_EXE_DIR, ".agent_user")
USER_MEM_FILE = os.path.join(USER_HOME, "memory.json")
USER_SUM_FILE = os.path.join(USER_HOME, "summary.md")

_SENSITIVE_FILES = {os.path.abspath(KEY_FILE)}
# shell 命令里出现这些文件名 = 试图把凭据读走/外发 [只拦独立文件名, .env.example 之类不受影响]
_SECRET_HINTS = (".env", "id_rsa", "id_ed25519", "id_dsa", ".netrc", ".npmrc",
                 ".pypirc", "credentials.json", "secrets.json")

try:
    BASE = os.getcwd()
except Exception:
    BASE = _EXE_DIR

AGENT_DIR = os.path.join(BASE, ".agent")
MEM_FILE = os.path.join(AGENT_DIR, "memory.json")
SUMMARY_FILE = os.path.join(AGENT_DIR, "summary.md")
TASKS_FILE = os.path.join(AGENT_DIR, "tasks.json")
SESS_DIR = os.path.join(AGENT_DIR, "sessions")
BACKUP_DIR = os.path.join(AGENT_DIR, "backups")
BACKUP_INDEX = os.path.join(BACKUP_DIR, "index.json")
HIST_FILE = os.path.join(AGENT_DIR, "history.jsonl")
PID_FILE = os.path.join(AGENT_DIR, "agent.pid")
CONFIG_FILE = os.path.join(AGENT_DIR, "config.json")

_SYSTEM_CACHE = {}
_BANNER_PRINTED = False

def _pid_hook(name):
    """切换工作目录时同步 PID 文件 [定义顺序无关: 启动早期为空操作]"""
    fn = globals().get(name)
    if fn:
        try:
            fn()
        except Exception:
            pass

def _set_base(new_dir, move_pid=True):
    global BASE, AGENT_DIR, MEM_FILE, SUMMARY_FILE, TASKS_FILE, SESS_DIR
    global BACKUP_DIR, BACKUP_INDEX, HIST_FILE, PID_FILE, CONFIG_FILE
    if move_pid:
        _pid_hook("clear_pid")
    BASE = os.path.abspath(new_dir)
    AGENT_DIR = os.path.join(BASE, ".agent")
    MEM_FILE = os.path.join(AGENT_DIR, "memory.json")
    SUMMARY_FILE = os.path.join(AGENT_DIR, "summary.md")
    TASKS_FILE = os.path.join(AGENT_DIR, "tasks.json")
    SESS_DIR = os.path.join(AGENT_DIR, "sessions")
    BACKUP_DIR = os.path.join(AGENT_DIR, "backups")
    BACKUP_INDEX = os.path.join(BACKUP_DIR, "index.json")
    HIST_FILE = os.path.join(AGENT_DIR, "history.jsonl")
    PID_FILE = os.path.join(AGENT_DIR, "agent.pid")
    CONFIG_FILE = os.path.join(AGENT_DIR, "config.json")
    _SYSTEM_CACHE.clear()
    try:
        if "SESSIONS" in globals():
            with SESSIONS_LOCK:
                SESSIONS.pop(MAIN_SID, None)
    except Exception:
        pass
    if move_pid:
        _pid_hook("write_pid")

_env_cwd = os.environ.get("AGENT_CWD", "").strip()
if _env_cwd:
    _cand = os.path.expanduser(_env_cwd)
    if os.path.isdir(_cand):
        _set_base(_cand)

# ---------- Config ----------
API_URL = os.environ.get("DEEPSEEK_API_URL", "https://api.deepseek.com/chat/completions")
# 价格 [元 / 百万 tokens], 用于任务结束后估算本次花费; 可按你的账单改
PRICE_IN = float(os.environ.get("AGENT_PRICE_IN", "2.0"))
PRICE_OUT = float(os.environ.get("AGENT_PRICE_OUT", "8.0"))
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
TEMPERATURE = float(os.environ.get("DEEPSEEK_TEMPERATURE", "0.2"))
API_TIMEOUT = int(os.environ.get("DEEPSEEK_TIMEOUT", "120"))
SHELL_TIMEOUT = int(os.environ.get("AGENT_SHELL_TIMEOUT", "120"))
MAX_ROUNDS = int(os.environ.get("AGENT_MAX_ROUNDS", "24"))
MAX_TOKENS = int(os.environ.get("AGENT_MAX_TOKENS", "4096"))
MAX_TOOL_OUTPUT = 4000
MAX_TOOL_CHARS = 3000
MAX_READ_CHARS = 4000
MAX_HISTORY_TURNS = 12
KEEP_RESULT_CHARS = 180
EARLY_RESULT_TURNS = 5
DROP_TOOL_AFTER_TURNS = 8
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FETCH_BYTES = 1000 * 1000
MAX_SUMMARY_IN_PROMPT = 1500
BACKUP_KEEP = 300
READ_CACHE_MAX = 512
HIST_MAX_BYTES = 8 * 1024 * 1024
# 上下文预算 [字符，约 3 字符/token]: 超预算时先压缩单轮工具结果，再压缩历史
CTX_CHAR_BUDGET = int(os.environ.get("AGENT_CTX_BUDGET", "90000"))
TURN_TOOL_CHARS = int(os.environ.get("AGENT_TURN_TOOL_CHARS", "24000"))
ENABLE_SHELL = os.environ.get("AGENT_SHELL", "1") != "0"
CONFIRM = os.environ.get("AGENT_CONFIRM", "1") != "0"
SSRF_ALLOW_PRIVATE = os.environ.get("AGENT_SSRF_ALLOW", "0") == "1"
NO_COLOR = os.environ.get("NO_COLOR") is not None
READ_CACHE_ENABLED = os.environ.get("AGENT_READ_CACHE", "1") != "0"

API_KEY = ""
_usage = {"prompt": 0, "completion": 0, "calls": 0}
MAIN_SID = "main"
CHAT_LOCK = threading.Lock()
STOP_FLAG = threading.Event()
PRINT_LOCK = threading.Lock()
_READ_CACHE = OrderedDict()
READ_CACHE_LOCK = threading.RLock()
_BALANCE_CACHE = {"ts": 0.0, "text": ""}
BALANCE_TTL = 60
MEM_LOCK = threading.RLock()
TASK_LOCK = threading.RLock()
BACKUP_LOCK = threading.RLock()
SESSION_EPOCH = 0

DANGER = [
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(\s|$|\*)",
    r"\brm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+/(\s|$|\*)",
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*\s+/\s*(\*)?(\s|$)",
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*\s+~",
    r"\brm\s+[^\n]*\s+\*\s*$",
    r"\bformat\s+[a-zA-Z]:",
    r"\bmkfs(\.[a-z0-9]+)?\b",
    r"\bdd\s+if=/dev/zero\b",
    r"\bdd\s+[^\n]*\bof=/dev/(sd|nvme|hd|mmcblk)",
    r"\b(shutdown|reboot|halt|poweroff)\b",
    r":\s*\(\s*\)\s*\{[^}]*\}\s*;\s*:",
    r"\bdel\s+/[sfq]\b",
    r"\brd\s+/s\b",
    r"\bRemove-Item\b[^\n]*-Recurse",
    r"\bgit\s+push\b[^\n]*(\s-f(\s|$)|--force)",
    r"\bchmod\s+-R\s+777\s+/(\s|$)",
    r">\s*/dev/sd[a-z]",
    r"\|\s*(sudo\s+)?(sh|bash|zsh|python[0-9.]*|perl)\b",
    r"\btruncate\s+-s\s*0\b",
    r">\s*/etc/",
    r"\bmv\s+[^\n]*\s+/dev/null\b",
]

# rm 目标解析: 命中 工作目录 / 其祖先 / 家目录 / 根 一律拦
_RM_RE = re.compile(r"\brm\s+((?:-[a-zA-Z]+\s+)*)([^\s;|&<>]+)")

# ---------- ANSI [低饱和配色 + 蓝白主视觉] ----------
# 全站一套色: 蓝调单色系 (色相都在 228~232), 深浅只调明度, 不再混青蓝和灰
# 绿 / 黄 / 红只留给状态语义, 其余文字一律落在这条蓝阶上
# ---------- ANSI [低饱和配色 + 蓝白主视觉] ----------
# 取自你手上那版: 青蓝 256 色 (39/75/117/33) 打底, 再加 DeepSeek 品牌蓝 #4D6BFE 的真彩,
# 白/浅蓝/中蓝/品牌蓝四层拉开, 语义色 (绿/黄/红) 只管结果
_ANSI = dict(
    bold="\033[1m", dim="\033[2m", italic="\033[3m", underline="\033[4m",
    cyan="\033[38;5;110m", green="\033[38;5;114m", yellow="\033[38;5;179m", blue="\033[38;5;33m",
    magenta="\033[38;5;139m", red="\033[38;5;167m", gray="\033[38;5;245m",
    bcyan="\033[38;5;75m", bgreen="\033[38;5;114m", byellow="\033[38;5;180m", bblue="\033[38;5;75m",
    bmagenta="\033[38;5;139m", bred="\033[38;5;174m", bg_code="\033[48;5;236m", reset="\033[0m",
    w_deep="\033[38;5;27m", w_mid="\033[38;5;33m", w_soft="\033[38;5;39m",
    w_ice="\033[38;5;75m", w_pale="\033[38;5;117m", w_white="\033[38;5;255m",
    w_gray="\033[38;5;250m",
    w_brand="\033[38;2;77;107;254m", w_brand_soft="\033[38;2;124;147;255m",
    w_brand_deep="\033[38;2;60;84;214m", w_white_pure="\033[38;2;255;255;255m",
)

# 蓝阶别名: 老的 w_b0…w_b6 仍然可用, 只是换成上面这套颜色
_ANSI.update(
    w_b0=_ANSI["w_white_pure"], w_b1=_ANSI["w_pale"], w_b2=_ANSI["w_ice"],
    w_b3=_ANSI["w_soft"], w_b4=_ANSI["w_mid"], w_b5=_ANSI["w_brand"],
    w_b6=_ANSI["w_brand_deep"],
)
_BLUE = ["w_b0", "w_b1", "w_b2", "w_b3", "w_b4", "w_b5", "w_b6"]
_DIM_BLUE = (150, 160, 190)

def _enable_windows_ansi():
    if not IS_WIN:
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        mode = ctypes.c_ulong(0)
        for handle_id in (-11, -12):
            h = kernel32.GetStdHandle(handle_id)
            if kernel32.GetConsoleMode(h, ctypes.byref(mode)):
                kernel32.SetConsoleMode(h, mode.value | 0x0004)
        return True
    except Exception:
        return False

if IS_WIN and not _enable_windows_ansi():
    NO_COLOR = True

def _c(s, *keys):
    if NO_COLOR:
        return s
    return "".join(_ANSI.get(k, "") for k in keys) + s + _ANSI["reset"]

_LOG_LEVELS = {
    "INFO":  "w_ice",     # 75 冰青: 环境和杂项信息
    "WARN":  "yellow",    # 179 黄: 要留意的
    "ERROR": "bred",      # 174 亮红: 出错
    "OK":    "green",     # 114 绿: 跑成功
    "TOOL":  "w_pale",    # 117 浅青: 真正在动手(shell / 读写)
    "AI":    "w_white",   # 255 亮白: 模型的话
    "DeepSeek": "w_brand",# #4D6BFE 品牌蓝: 模型的招牌行
    "USER":  "w_soft",    # 39 青蓝: 你说的话
}

# 需要加粗的标签: 成功/失败和模型名显眼一点
_LOG_BOLD = {"OK", "ERROR", "DeepSeek"}

# ---------- 底部状态行 [任务用时] ----------
_STATUS = {"on": False, "hold": 0, "quiet": False, "phase": ""}

def _status_draw(text):
    if _STATUS["hold"]:
        return          # 正在等用户回答, 别盖住问题行
    with PRINT_LOCK:
        if _STATUS["on"]:
            sys.stdout.write("\r\033[K")
        sys.stdout.write("\r" + text)
        sys.stdout.flush()
        _STATUS["on"] = True

def _status_clear():
    if _STATUS["hold"]:
        return
    if not _STATUS["on"]:
        return
    try:
        with PRINT_LOCK:
            if _STATUS["on"]:
                sys.stdout.write("\r\033[K")
                sys.stdout.flush()
                _STATUS["on"] = False
    except Exception:
        _STATUS["on"] = False

@contextlib.contextmanager
def _status_hold():
    """问用户期间挂起状态行, 免得秒表压住 '是否执行?' """
    _status_clear()
    _STATUS["hold"] += 1
    try:
        yield
    finally:
        _STATUS["hold"] -= 1
        _STATUS["on"] = False

def _hms(sec):
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"

class _Ticker:
    """任务进行中, 在最后一行秒表式刷新已用时间

    等模型开口的时候不能只给一个数字, 得让人看出来"还在等、没死" ——
    所以超过几秒就把状态换成文字, 太久再补一句可以中断。
    """

    def __init__(self):
        self.t0 = time.time()
        self._stop = threading.Event()
        self._th = None

    def start(self):
        def run():
            while not self._stop.wait(1.0):
                el = time.time() - self.t0
                if _STATUS["quiet"]:
                    continue      # 正在吐字, 别把秒表塞进回答里
                txt = "  ⏱ " + _hms(el) + " 已用"
                if _STATUS["phase"] == "wait":
                    if el >= 30:
                        txt += "（还在等模型，Ctrl+C 可以中断）"
                    elif el >= 5:
                        txt += "（等模型开口）"
                _status_draw(_c(txt, "w_gray"))
        self._th = threading.Thread(target=run, daemon=True)
        self._th.start()
        return self

    def stop(self):
        self._stop.set()
        _status_clear()
        if self._th:
            self._th.join(timeout=0.3)

def _balance_brief():
    """只取一行能看的余额, 放在完成行末尾"""
    try:
        txt = _get_balance(force=True)
    except Exception:
        return ""
    m = re.search(r"([A-Z]{3}) 总额=([\d.]+)", txt or "")
    if m:
        return f"{m.group(1)} {m.group(2)}"
    return ""

def _log(level, msg):
    _status_clear()
    ts = time.strftime("%H:%M:%S")
    color = _LOG_LEVELS.get(level, "")
    with PRINT_LOCK:
        bold = "bold" if level in _LOG_BOLD else ""
        tag = _c(f"[{level}]", color, bold) if color else f"[{level}]"
        print(_c(f"[{ts}] ", "gray") + tag + " " + msg, flush=True)
    _STATUS["quiet"] = False

# ---------- 自然语言意图识别 ----------
# 返回 [action, arg] 或 [None, None]
# action: exit / stop / help / cwd / cd / undo / cost / balance / reset / model / md / file
def _parse_intent(raw):
    t = raw.strip()
    if not t:
        return (None, None)
    low = t.lower()

    # 斜杠命令兼容
    if t.startswith("/"):
        head = t.split(None, 1)
        cmd = head[0].lower()
        arg = head[1].strip() if len(head) > 1 else ""
        if cmd in ("/exit", "/quit"):
            return ("exit", "")
        if cmd == "/stop":
            return ("stop", "")
        if cmd in ("/help", "/?"):
            return ("help", "")
        if cmd == "/undo":
            return ("undo", "")
        if cmd == "/cost":
            return ("cost", "")
        if cmd == "/reset":
            return ("reset", "")
        if cmd == "/cd":
            return ("cd", arg) if arg else ("cwd", "")
        if cmd == "/model":
            return ("model", arg)
        if cmd == "/md":
            return ("md", arg)
        if cmd == "/file":
            return ("file", arg)
        return (None, None)

    # 自然语言识别只对短句生效，长句直接走模型
    if len(t) > 30:
        return (None, None)

    # 退出
    if low in ("exit", "quit", "bye", "q"):
        return ("exit", "")
    if re.match(r"^(要?退出|退出程序|关闭程序|结束程序|关掉|拜拜了?|再见|结束|走了|拜拜)$", t):
        return ("exit", "")

    # 停止
    if low in ("stop", "abort", "cancel", "halt"):
        return ("stop", "")
    if re.match(r"^(停止|停下|别做了?|停一下|中断|算了别做了?|停手|别跑了?|停|暂停)$", t):
        return ("stop", "")

    # 帮助
    if low in ("help", "?", "h"):
        return ("help", "")
    if re.match(r"^(帮助|怎么用|有什么功能|能做什么|介绍一下?|用法|说明|功能)$", t):
        return ("help", "")

    # 当前目录
    if low in ("pwd", "cwd"):
        return ("cwd", "")
    if re.match(r"^(当前目录|现在目录|我在哪|我在哪里|现在在哪|工作目录|目录|当前路径|现在路径)$", t):
        return ("cwd", "")

    # 切目录 [整句只认一个路径 token，避免把后面的中文一起吃进来]
    m = re.match(r"^(?:切换到?|切到?|进入|去|到|改成|改到|转到|换到|换目录到|chdir)\s+(\S+?)"
                 r"(?:\s*(?:看看|看一看|看一下|瞅瞅|那边|这边|吧|呗|下))?\s*$", t, re.I)
    if m:
        arg = m.group(1).strip('"\'')
        looks_like_path = (
            "/" in arg or "\\" in arg or ":" in arg
            or arg.startswith("~") or arg.startswith(".")
            or bool(re.match(r"^[A-Za-z]:", arg))
        )
        if looks_like_path and "://" not in arg and len(arg) <= 300:
            return ("cd", arg)

    # 余额
    if low in ("balance",):
        return ("balance", "")
    if re.match(r"^(余额|账户余额|还有多少钱|还有多少|账上还有多少|账户还有多少|查看余额|看看余额)$", t):
        return ("balance", "")

    # 用量
    if low in ("cost", "usage"):
        return ("cost", "")
    if re.match(r"^(用量|成本|花了多少|token用量|用量统计|查看用量|看看用量|用量多少)$", t):
        return ("cost", "")

    # 撤销
    if low in ("undo",):
        return ("undo", "")
    if re.match(r"^(撤销|回滚|撤回|上一步|撤销上一步|撤回上一步|撤销刚才|回滚刚才)$", t):
        return ("undo", "")

    # 清空/重置
    if low in ("reset", "clear"):
        return ("reset", "")
    if re.match(r"^(清空|重置|清空会话|清空上下文|重来|重新开始|开新话题|换个话题|新话题)$", t):
        return ("reset", "")

    # 换模型 [只认显式的换模型说法，不再吞掉以“用/改成”开头的任务]
    m = re.match(r"^(?:切换模型到?|换(?:个)?模型(?:到|为|成)?|模型切换(?:到|为)?|模型换成?)\s+(.+)$", t, re.I)
    if m:
        arg = m.group(1).strip().strip('"\'')
        if arg and len(arg) <= 64:
            return ("model", arg)
    if re.match(r"^(换个?模型|换模型|换一?个模型)$", t):
        return ("model", "")

    return (None, None)

def _help_text():
    """两列对齐: 左命令 / 右说明, 按显示宽度补空格"""
    W, B, D = "w_white", "w_ice", "w_gray"

    def col(rows):
        plain = [_strip_ansi(l) for l, _ in rows]
        w = max(_disp_width(x) for x in plain)
        out = []
        for (l, r), p in zip(rows, plain):
            pad = " " * max(2, w - _disp_width(p) + 4)
            out.append("  " + _c(l, B) + (pad + _c(r, D) if r else ""))
        return out

    lines = [_c("DeepSeek Agent", W) + "   " + _c("单文件终端智能体", D), ""]
    lines += [_c("用法", W), "  python3 agent.py", ""]
    lines += [_c("启动", W),
              "  " + _c("python3 agent.py", B) + "       直接开始对话",
              "  " + _c("python3 agent.py 帮我优化 utils.py", B) + "   交代一件事，办完就走", ""]
    lines += [_c("对话指令", W)] + col([
        ("退出 / 结束 / 再见", "退出程序"),
        ("停止 / 停下 / 别做了", "停止当前任务"),
        ("帮助 / 怎么用", "显示本说明"),
        ("当前目录 / 我在哪", "显示当前工作目录"),
        ("切到 <目录>", "切换工作目录 [也可说 进入 <目录>]"),
        ("余额 / 还有多少钱", "查看账户余额"),
        ("用量 / 花了多少", "查看 token 用量"),
        ("撤销 / 回滚", "回滚上次文件或目录修改 [可连续]"),
        ("清空 / 重置 / 重来", "清空会话并丢弃本轮未落盘内容"),
        ("换模型到 <名称>", "切换模型并写入配置"),
    ]) + [""]
    lines += [_c("记忆", W)] + col([
        ("用户记忆 程序目录/.agent_user/", "跨项目，跟着程序走"),
        ("项目记忆 <工作目录>/.agent/", "memory.json + summary.md"),
    ]) + ["", _c("任何输入都会当作任务交给模型", D)]
    return "\n".join(lines)

# ---------- Banner [sqlmap 风格 / 蓝白调 / 蓝鲸] ----------
AGENT_VERSION = "1.4.0"
REPO_URL = "https://github.com/whoishow/agent"
# DeepSeek 官方蓝鲸轮廓 [回环身躯 + 右上翘尾]，盲文点阵绘制
# 盲文点阵鲸鱼: 四档大小, 按终端宽度挑最大的一档合身的
# (9 行最舒展, 6 行是底线; 再窄就不画图了)
_WHALE_TIERS = [
    [                               # 33 列
        "  ⠀⠀⠀⠀⠀⢀⣀⣤⣤⣤⣤⣤⣤⣤⣴⣿⠆⠀⠀⠀⢀⣾⣦⡀⠀⠀⠀⠀⠀⠀⢀",
        "  ⠀⠀⣠⣴⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⣤⣀⠀⠀⠘⣿⣿⣿⣿⣦⣤⣶⣶⣾⣿",
        "  ⢀⣾⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣄⡀⠙⢿⣿⣿⣿⣿⣿⣿⡿⠋",
        "  ⣿⣿⡿⠛⠛⠛⠛⠻⢿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣶⣴⣿⣿⣿⠋⠁⠀⠀⠀",
        "  ⣿⣿⣇⠀⠀⠀⠀⠀⠀⠀⠙⠻⣿⣿⣿⣿⣿⣿⡁⠈⢻⣿⣿⣿⣿⣿⠀⠀⠀⠀⠀",
        "  ⠻⣿⣿⣦⠀⠀⠀⠀⠀⠀⠀⠀⠈⠻⣿⣿⣿⣿⣿⣶⣿⣿⣿⣿⡿⠃⠀⠀⠀⠀⠀",
        "  ⠀⠹⣿⣿⣷⣄⠀⠀⠀⠀⣠⣄⡀⠀⠈⠻⣿⣿⣿⣿⣿⣿⡿⠟⠁⠀⠀⠀⠀⠀⠀",
        "  ⠀⠀⠈⠛⢿⣿⣷⣦⣄⣀⣽⣿⣿⣶⣦⣀⣼⣿⣿⣿⣿⣿⣦⣤⣀⠀⠀⠀⠀⠀⠀",
        "  ⠀⠀⠀⠀⠀⠙⠛⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⠟⠛⠉⠉⠛⠛⠋⠉⠀⠀⠀⠀⠀⠀",
    ],
    [                               # 28 列
        "  ⠀⠀⠀⠀⣀⣀⣤⣤⣤⣤⣤⣾⣿⠗⠀⠀⠀⢰⣷⣄⡀⠀⠀⠀⠀⣀",
        "  ⠀⢀⣴⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⣤⣀⠀⠸⣿⣿⣿⣦⣶⣿⣿⣿",
        "  ⣠⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣦⣀⢘⣿⣿⣿⣿⠿⠛⠁",
        "  ⣿⣿⠁⠀⠀⠉⠉⠛⠿⣿⣿⣿⣿⣿⣿⠟⢿⣿⣿⣿⣿⣿⠁⠀⠀⠀",
        "  ⣿⣿⣆⠀⠀⠀⠀⠀⠀⠈⠻⣿⣿⣿⣿⣦⣀⣽⣿⣿⣿⠇⠀⠀⠀⠀",
        "  ⠈⢿⣿⣧⡀⠀⠀⠀⢀⡀⠀⠈⠻⣿⣿⣿⣿⣿⣿⡿⠋⠀⠀⠀⠀⠀",
        "  ⠀⠈⠛⢿⣿⣶⣄⣀⣼⣿⣷⣦⣀⠈⣻⣿⣿⣿⣯⣀⣀⠀⠀⠀⠀⠀",
        "  ⠀⠀⠀⠀⠙⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⠟⠉⠙⠛⠋⠉⠀⠀⠀⠀⠀",
    ],
    [                               # 24 列
        "  ⠀⠀⠀⣀⣤⣤⣤⣤⣤⣴⣿⠗⠀⠀⢠⣾⣄⡀⠀⠀⠀⣠",
        "  ⢀⣴⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⣦⡄⠈⢿⣿⣿⣾⣿⣿⡿",
        "  ⣿⣿⡿⠿⠿⢿⣿⣿⣿⣿⣿⣿⣿⣿⣶⣄⣽⣿⡿⠛⠉⠀",
        "  ⣿⣿⠀⠀⠀⠀⠈⠙⢿⣿⣿⣿⣿⡋⣻⣿⣿⣿⠇⠀⠀⠀",
        "  ⠻⣿⣧⡀⠀⠀⠀⠀⠀⠙⢿⣿⣿⣿⣿⣿⣿⠏⠀⠀⠀⠀",
        "  ⠀⠙⢿⣿⣦⣀⠀⣺⣶⣤⡀⣹⣿⣿⣿⣿⣅⠀⠀⠀⠀⠀",
        "  ⠀⠀⠀⠉⠛⢿⣿⣿⣿⣿⣿⣿⡿⠛⠛⠛⠛⠃⠀⠀⠀⠀",
    ],
    [                               # 21 列
        "  ⠀⠀⣀⣤⣴⣿⣿⣿⣿⣟⠀⠀⢠⣷⣤⡀⢀⣀⣠",
        "  ⣠⣾⣿⣿⣿⣿⣿⣿⣿⣿⣷⣦⡀⠻⣿⣿⣿⣿⠟",
        "  ⣿⡟⠉⠉⠛⠻⢿⣿⣿⣿⣿⡿⣿⣾⣿⣿⠋⠀⠀",
        "  ⣿⣷⡀⠀⠀⠀⠀⠙⢿⣿⣿⣦⣾⣿⣿⠏⠀⠀⠀",
        "  ⠈⠻⣿⣦⡀⢀⣤⣤⡀⠙⢿⣿⣿⣿⡋⠀⠀⠀⠀",
        "  ⠀⠀⠈⠻⣿⣿⣿⣿⣿⣷⣿⠟⠛⢿⠟⠂⠀⠀⠀",
    ],
]


# 横幅只留鱼和右侧信息, 不做艺术字了; 版本号沿用 sqlmap 那种小签
_VERSION_CHIP = "{%s#stable}" % AGENT_VERSION

# 鱼的深浅: 纯色不铺渐变, 取"亮一点的中蓝", 黑底上不至于糊成一团
_WHALE_COLORS = ["w_brand_soft", "w_brand_soft", "w_brand", "w_brand",
                 "w_brand", "w_brand_deep", "w_brand_deep", "w_brand_deep", "w_brand_deep"]

def _fold(txt, w):
    """按显示宽度折行: 中文逐字断, 英文挑空格断, URL 在斜杠后断"""
    if w <= 1 or _disp_width(txt) <= w:
        return [txt]
    out, cur = [], ""
    for ch in txt:
        if cur and _disp_width(cur + ch) > w:
            cut = max(cur.rfind(" "), cur.rfind("/"), cur.rfind("，"), cur.rfind("、"))
            if cut >= max(1, w // 3):
                out.append(cur[:cut + 1].rstrip())
                cur = cur[cut + 1:]
            else:
                out.append(cur.rstrip())
                cur = ""
        cur += ch
    if cur.strip():
        out.append(cur.rstrip())
    return out or [txt]

def _banner_side(max_w=0, full=True):
    """右侧信息栏: 名称、版本、它是什么、当前模型、能做什么、仓库

    max_w > 0 时按这个宽度折行, 窄了就只留最关键的四行 —— 宁可少说两句,
    也不整块掉到艺术字下面去.
    """
    if max_w and max_w < 34:
        full = False
    items = [
        ("DeepSeek Python Agent ✦", "w_white_pure", True),
        (_VERSION_CHIP, "w_soft", False),
        ("", "", False),
        ("一个用 Python 写的 DeepSeek 代码编辑助手", "w_pale", False),
    ]
    _model_line = f"当前接入模型： {MODEL}"
    if max_w and _disp_width(_model_line) > max_w:
        # 栏太窄就把模型名挪到下一行, 别在 deepseek-flash 中间劈开
        items += [("当前接入模型：", "w_ice", False), (f"  {MODEL}", "w_ice", False)]
    else:
        items.append((_model_line, "w_ice", False))
    if full:
        items += [
            ("", "", False),
            ("功能", "w_soft", False),
            ("  1. 读取文件时按需取片段，省 token", "w_ice", False),
            ("  2. 执行 shell 命令，危险操作先问你", "w_ice", False),
            ("  3. 记住你的偏好和项目约定", "w_ice", False),
        ]
    items.append(("", "", False))
    if not max_w or max_w >= 57:                    # 放得下完整地址
        items.append((f"仓库地址：{REPO_URL}", "w_pale", False))
    elif max_w >= 35:                               # 省掉 https:// 也放得下
        items.append((f"仓库地址：{REPO_URL.replace('https://', '')}", "w_pale", False))
    else:                                           # 再窄就分两行, 链接单独一行不被劈开
        items.append(("仓库", "w_pale", False))
        items.append((REPO_URL.replace("https://", ""), "w_pale", False))
    if not max_w:
        return items
    out = []
    for txt, col, bold in items:
        if not txt:
            out.append(("", col, bold))
            continue
        indent = txt[:len(txt) - len(txt.lstrip(" "))]      # 折行后保持缩进对齐
        for n, line in enumerate(_fold(txt, max_w)):
            out.append(((indent + line if n else line), col, bold))
    return out

def _banner():
    global _BANNER_PRINTED
    if _BANNER_PRINTED:
        return
    _BANNER_PRINTED = True
    tw = _term_width()
    # 只用 90% 宽: 一是别贴着右边缘折行, 二是手机上缩放字体后回流的余量大
    avail = max(16, min(tw - 2, int(tw * 0.9)))
    art = _WHALE_TIERS[-1]                          # 太窄先兜到最小那档
    for tier in _WHALE_TIERS:
        if max(_disp_width(l) for l in tier) <= avail:
            art = tier
            break
    art_w = max(_disp_width(l) for l in art)
    RIGHT_MIN = 24                                   # 右栏再窄就没法读, 不如换上下排
    side_by_side = tw - art_w - 4 >= RIGHT_MIN
    right_w = tw - art_w - 4 if side_by_side else max(0, tw - 2)
    side = _banner_side(right_w, full=(right_w >= 40))
    left = [(art[i], _WHALE_COLORS[i % len(_WHALE_COLORS)]) for i in range(len(art))]
    print()
    if side_by_side:
        top = max(0, (len(left) - len(side)) // 2)   # 右栏对着鱼垂直居中
        for i in range(max(len(left), top + len(side))):
            txt, col = left[i] if i < len(left) else ("", "")
            right = ""
            if 0 <= i - top < len(side):
                stxt, scol, sbold = side[i - top]
                if stxt:
                    right = _c(stxt, scol, "bold") if sbold else _c(stxt, scol)
            pad = " " * max(1, art_w - _disp_width(txt) + 4)
            print((_c(txt, col) if txt else "") + pad + right)
    else:
        lead = " " * max(0, (tw - art_w) // 2)       # 上下排时鱼也居中
        for txt, col in left:
            print(lead + (_c(txt, col) if txt else ""))
        print()
        for txt, col, bold in side:
            if txt:
                print("  " + (_c(txt, col, "bold") if bold else _c(txt, col)))
    print()
    _log("INFO", f"{time.strftime('%Y-%m-%d %H:%M:%S')} [当前运行的平台] {PLAT}{' / Termux' if IS_TERMUX else ''}")
    _log("INFO", f"目录 {BASE}")
    _log("INFO", f"记忆 {AGENT_DIR}  [用户级 {USER_HOME}]")
    if not ENABLE_SHELL:
        _log("WARN", "shell 已关闭 [AGENT_SHELL=0]")
    _log("INFO", "“帮助”看用法，说“退出”结束")
    print()

# ---------- Text width ----------
def _term_width(default=88):
    try:
        # 不用 40 兜底: 之前手机把字放大到只剩 30 来列时, 这里仍报 40,
        # 于是横幅按宽屏排版, 词标一路折行看着就像“字没了”
        return max(12, min(shutil.get_terminal_size((default, 24)).columns, 200))
    except Exception:
        return default

_ZWJ = "\u200d"
_VS = ("\ufe0e", "\ufe0f")

def _disp_width(s):
    """终端显示宽度: 东亚宽字符=2, 组合符=0, 同一字素簇的 emoji 只算 2; ANSI 不算宽"""
    s = _strip_ansi(s)
    w, i, n = 0, 0, len(s)
    while i < n:
        ch = s[i]
        if ch == _ZWJ or ch in _VS or unicodedata.combining(ch):
            i += 1; continue
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 2; i += 1
            while i < n:
                if s[i] in _VS:
                    i += 1
                elif s[i] == _ZWJ and i + 1 < n:
                    i += 2
                else:
                    break
            continue
        w += 1; i += 1
    return w

# ---------- Markdown render ----------
def _inline(s):
    if NO_COLOR:
        s = re.sub(r"`([^`]+)`", r"\1", s)
        return re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    out, i, n = [], 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "`":
            j = s.find("`", i + 1)
            if j != -1:
                out.append(_c(s[i + 1:j], "bg_code", "byellow")); i = j + 1; continue
        if s.startswith("**", i):
            j = s.find("**", i + 2)
            if j != -1:
                out.append(_c(s[i + 2:j], "bold")); i = j + 2; continue
        if s.startswith("~~", i):
            j = s.find("~~", i + 2)
            if j != -1:
                out.append("\033[9m" + s[i + 2:j] + _ANSI["reset"]); i = j + 2; continue
        if ch == "[":
            m = re.match(r"\[([^\]]+)\]\(([^)]+)\)", s[i:])
            if m:
                out.append(_c(m.group(1), "bblue", "underline") + _c(f" {m.group(2)}", "gray"))
                i += m.end(); continue
        out.append(ch); i += 1
    return "".join(out)

def _render_code_block(code, lang):
    lines = code.split("\n")
    body = "\n".join((_c(l, "gray") if not NO_COLOR else l) for l in lines)
    width = min(max((_disp_width(l) for l in lines), default=10) + 2, _term_width())
    label = f" {lang} " if lang else " code "
    bar = _c("│", "gray")
    out = [_c("┌", "gray") + _c(label, "cyan") + _c("─" * max(1, width - _disp_width(label)) + "┐", "gray")]
    for l in body.split("\n"):
        plain = re.sub(r"\033\[[0-9;]*m", "", l)
        out.append(bar + " " + l + " " * max(0, width - _disp_width(plain) - 1) + bar)
    out.append(_c("└" + "─" * (width + 1) + "┘", "gray"))
    return "\n".join(out)

def _render_md_py(text):
    lines = text.replace("\r\n", "\n").split("\n")
    out, i, n = [], 0, len(lines)
    while i < n:
        line, stripped = lines[i], lines[i].strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence, lang = stripped[:3], stripped[3:].strip()
            i += 1; buf = []
            while i < n and not lines[i].strip().startswith(fence):
                buf.append(lines[i]); i += 1
            i += 1
            out.append(_render_code_block("\n".join(buf), lang)); continue
        if stripped and len(stripped) >= 3 and re.match(r"^([-*_=])\1{2,}$", stripped.replace(" ", "")):
            out.append(_c("─" * min(_term_width(), 60), "gray")); i += 1; continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            lv, title = len(m.group(1)), _inline(m.group(2).strip())
            if lv == 1:
                out.append(""); out.append(_c(" " + title + " ", "cyan"))
                out.append(_c("━" * min(_disp_width(re.sub(r"\033\[[0-9;]*m", "", title)) + 2, _term_width()), "cyan"))
            elif lv == 2:
                out.append(""); out.append(_c("▌ ", "cyan") + _c(title, "cyan"))
            else:
                out.append(_c("  " + "#" * lv + " ", "gray") + _c(title, "gray"))
            i += 1; continue
        if re.match(r"^\s*>", line):
            buf = []
            while i < n and re.match(r"^\s*>", lines[i]):
                buf.append(re.sub(r"^\s*>\s?", "", lines[i])); i += 1
            for b in "\n".join(buf).split("\n"):
                out.append(_c("  ▕ ", "magenta") + _c(_inline(b), "italic"))
            continue
        m = re.match(r"^(\s*)[-*+]\s+\[( |x|X)\]\s+(.*)$", line)
        if m:
            box = _c("[x]", "green") if m.group(2).lower() == "x" else _c("[ ]", "gray")
            out.append(" " * len(m.group(1)) + box + " " + _inline(m.group(3))); i += 1; continue
        m = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
        if m:
            out.append(" " * len(m.group(1)) + _c(m.group(2) + ".", "green") + " " + _inline(m.group(3)))
            i += 1; continue
        m = re.match(r"^(\s*)([-*+])\s+(.*)$", line)
        if m:
            out.append(" " * len(m.group(1)) + _c("-", "green") + " " + _inline(m.group(3))); i += 1; continue
        if not stripped:
            out.append(""); i += 1; continue
        out.append(_inline(line)); i += 1
    final = []
    for l in out:
        if l == "" and final and final[-1] == "":
            continue
        final.append(l)
    return "\n".join(final).rstrip("\n")

def _wrap_ansi(styled, width):
    """按显示宽度折行, ANSI 序列不占宽, 尽量在空格处断开"""
    if width < 12:
        return [styled]
    out, cur, w = [], "", 0
    i, n = 0, len(styled)
    while i < n:
        if styled[i] == "\033":
            j = styled.find("m", i)
            j = n - 1 if j < 0 else j
            cur += styled[i:j + 1]; i = j + 1; continue
        ch = styled[i]
        cw = _disp_width(ch)
        if w + cw > width and cur.strip():
            cut = cur.rfind(" ")
            if cut > 0 and _disp_width(_strip_ansi(cur[:cut])) > width * 0.55:
                out.append(cur[:cut]); cur = cur[cut + 1:]
            else:
                out.append(cur); cur = ""
            w = _disp_width(_strip_ansi(cur))
            if ch == " ":
                i += 1; continue
        cur += ch; w += cw; i += 1
    if cur.strip():
        out.append(cur)
    return out or [""]

def _style_marker(mk):
    """列表 / 引用 / 复选框的引导符"""
    if mk.strip().startswith(">"):
        return _c("▕ ", "gray")
    body, trail = mk.rstrip(), mk[len(mk.rstrip()):]
    if body in ("-", "*", "+"):
        return _c("-", "green") + trail
    if re.match(r"^\d+[.)]$", body):
        return _c(body, "green") + trail
    if "[" in body:
        return body + trail
    return _c(body, "gray") + trail

_MD_MARK = re.compile(r"^(\s*)([-*+]\s+\[[ xX]\]\s+|[-*+]\s+|\d+[.)]\s+|>\s?)(.*)$")

class _MDStream:
    """流式 markdown: 攒到一行再成型, 代码围栏内原样输出, 不重排不断行"""
    def __init__(self):
        self.buf = ""
        self.fence = ""
        self.started = False

    def feed(self, text):
        self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self._emit(line)

    def flush(self):
        if self.buf:
            self._emit(self.buf)
            self.buf = ""
        if self.fence:
            self.fence = ""

    def _emit(self, line):
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            if not self.fence:
                self.fence = s[:3]
            else:
                self.fence = ""
            return
        width = max(40, _term_width()) - 2
        if self.fence:
            for part in _wrap_ansi(_c("  │ " + line, "w_gray"), width - 4):
                self._out(part)
            return
        m = _MD_MARK.match(line)
        if m and not s.startswith("#"):
            lead, marker, rest = m.group(1), m.group(2), m.group(3)
            hang = len(lead) + _disp_width(marker)
            body = _inline(rest)
            chunks = _wrap_ansi(body, max(24, width - hang))
            for i, ch in enumerate(chunks):
                self._out((lead + _style_marker(marker) if i == 0 else " " * hang) + ch)
            return
        for part in _render_md_py(line).split("\n"):
            for ch in _wrap_ansi(part, width):
                self._out(ch)

    def _out(self, styled):
        _status_clear()
        if not self.started:
            styled = styled.lstrip("\n")
            if not styled:
                return
            self.started = True
        sys.stdout.write(styled + "\n")
        sys.stdout.flush()

def color_diff(text):
    lines = []
    for l in text.splitlines():
        if l.startswith(("+++", "---")): lines.append(_c(l, "bold"))
        elif l.startswith("+"): lines.append(_c(l, "green"))
        elif l.startswith("-"): lines.append(_c(l, "red"))
        elif l.startswith("@@"): lines.append(_c(l, "cyan"))
        else: lines.append(l)
    return "\n".join(lines)

# ---------- Persistence ----------
def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        # 解析失败: 先把坏文件改名留证, 免得下一次 _save_json 把原有数据覆盖成空
        try:
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                os.replace(path, path + ".corrupt")
                _log("WARN", f"文件损坏，已另存为 {path}.corrupt")
        except Exception:
            pass
        return default

def _save_json(path, data):
    """原子写 JSON; 失败返回 False 并留日志 [调用方必须检查]"""
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp, path)
        return True
    except Exception as e:
        _log("ERROR", f"写入失败 {path}: {type(e).__name__}: {e}")
        return False

def _atomic_write_text(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, path)

def _write_secret_file(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        if os.name == "posix":
            os.chmod(path, 0o600)
    except Exception:
        pass

def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")

def _save_config(**kv):
    cfg = _load_json(CONFIG_FILE, {})
    if not isinstance(cfg, dict):
        cfg = {}
    cfg.update(kv)
    return _save_json(CONFIG_FILE, cfg)

# ---------- Result [工具结果统一契约] ----------
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_FAIL_PREFIXES = (
    "ERROR", "BLOCKED", "fail", "not found", "not a directory", "denied", "cancelled",
    "regex error", "timeout[", "request failed", "dns failed", "only http/https",
    "private IP denied", "localhost denied", "blocked redirect", "file too large",
    "empty host", "bad url",
)

def _strip_ansi(s):
    return _ANSI_RE.sub("", s) if s else s

class Result:
    """ok + text。工具内部返回它，或返回字符串由 _as_result 归一。"""
    __slots__ = ("ok", "text")

    def __init__(self, ok, text):
        self.ok = bool(ok)
        self.text = "" if text is None else str(text)

    def __str__(self):
        return self.text

    def __bool__(self):
        return self.ok

    def __repr__(self):
        return f"Result({self.ok}, {self.text[:40]!r})"

def _as_result(v):
    if isinstance(v, Result):
        return v
    s = "" if v is None else str(v)
    # 空输出 = 没做事, 一律按失败算, 不假装成功
    return Result(bool(s.strip()) and not s.startswith(_FAIL_PREFIXES), s)

def _ok(text):
    return Result(True, text)

def _err(text):
    return Result(False, text)

# ---------- Memory [双层] ----------
# 项目层: <BASE>/.agent/memory.json + summary.md
# 用户层: <程序目录>/.agent_user/memory.json + summary.md

def _mem_file(scope):
    return MEM_FILE if scope == "project" else USER_MEM_FILE

def _sum_file(scope):
    return SUMMARY_FILE if scope == "project" else USER_SUM_FILE

def _norm_store(raw):
    st = {"next_id": 1, "entries": []}
    if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
        ents = []
        for e in raw["entries"]:
            if not isinstance(e, dict) or not e.get("key"):
                continue
            ents.append({
                "id": int(e.get("id") or (len(ents) + 1)),
                "key": str(e.get("key")),
                "value": str(e.get("value", "")),
                "created": str(e.get("created") or ""),
                "updated": str(e.get("updated") or ""),
            })
        st["entries"] = ents
        mx = max([int(raw.get("next_id") or 1)] + [e["id"] + 1 for e in ents]) if ents else int(raw.get("next_id") or 1)
        st["next_id"] = mx
        return st
    if isinstance(raw, dict):
        # 兼容旧版扁平 {key: value}
        nid = 1
        for k, v in raw.items():
            st["entries"].append({"id": nid, "key": str(k), "value": str(v), "created": "", "updated": ""})
            nid += 1
        st["next_id"] = nid
    return st

def _load_store(scope):
    with MEM_LOCK:
        return _norm_store(_load_json(_mem_file(scope), None))

def _summary_read(scope):
    try:
        with open(_sum_file(scope), encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except Exception:
        return ""

def _summary_write(scope, text):
    try:
        _atomic_write_text(_sum_file(scope), text.rstrip() + "\n")
        return True
    except Exception as e:
        _log("ERROR", f"概括写入失败: {type(e).__name__}: {e}")
        return False

def _mem_set(scope, key, value):
    """返回 (ok, eid, action)"""
    with MEM_LOCK:
        st = _norm_store(_load_json(_mem_file(scope), None))
        hit = next((e for e in st["entries"] if e["key"] == key), None)
        if hit:
            hit["value"] = value
            hit["updated"] = _now()
            eid = hit["id"]
            action = "updated"
        else:
            eid = st["next_id"]
            st["next_id"] = eid + 1
            st["entries"].append({"id": eid, "key": key, "value": value,
                                  "created": _now(), "updated": _now()})
            action = "remembered"
        if not _save_json(_mem_file(scope), st):
            return False, 0, "write failed"
        return True, eid, action

def _mem_get(scope, key):
    st = _load_store(scope)
    hit = next((e for e in st["entries"] if e["key"] == key), None)
    return hit

def _mem_del(scope, key):
    """返回 deleted / missing / error"""
    with MEM_LOCK:
        st = _norm_store(_load_json(_mem_file(scope), None))
        before = len(st["entries"])
        st["entries"] = [e for e in st["entries"] if e["key"] != key]
        if len(st["entries"]) == before:
            return "missing"
        return "deleted" if _save_json(_mem_file(scope), st) else "error"

def _mem_format(scope, e):
    return f"[{scope}] #{e['id']} {e['key']} = {e['value']}"

def _load_tasks():
    with TASK_LOCK:
        d = _load_json(TASKS_FILE, [])
        return d if isinstance(d, list) else []

def _save_tasks(t):
    with TASK_LOCK:
        return _save_json(TASKS_FILE, t)

# ---------- PID ----------
def pid_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if IS_WIN:
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h); return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0); return True
    except (OSError, ProcessLookupError, PermissionError):
        return False
    except Exception:
        return False

def write_pid():
    try:
        os.makedirs(AGENT_DIR, exist_ok=True)
        old = None
        if os.path.exists(PID_FILE):
            try:
                with open(PID_FILE) as f:
                    old = int(f.read().strip())
            except Exception:
                old = None
        if old and old != os.getpid() and pid_alive(old):
            _log("WARN", f"检测到另一个实例正在运行 [pid={old}]")
        with open(PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception as e:
        _log("ERROR", f"PID 写入失败: {e}")

def clear_pid():
    try:
        if os.path.exists(PID_FILE):
            with open(PID_FILE) as f:
                cur = f.read().strip()
            if cur == str(os.getpid()):
                os.remove(PID_FILE)
    except Exception:
        pass

atexit.register(clear_pid)

# ---------- Config / credentials ----------
def apply_config():
    global MODEL, TEMPERATURE, API_URL, MAX_ROUNDS, PRICE_IN, PRICE_OUT
    cfg = _load_json(CONFIG_FILE, {})
    if not isinstance(cfg, dict):
        return
    try:
        if not os.environ.get("DEEPSEEK_MODEL") and cfg.get("model"): MODEL = str(cfg["model"])
        if not os.environ.get("DEEPSEEK_TEMPERATURE") and cfg.get("temperature") is not None:
            TEMPERATURE = float(cfg["temperature"])
        if not os.environ.get("DEEPSEEK_API_URL") and cfg.get("api_url"): API_URL = str(cfg["api_url"])
        if not os.environ.get("AGENT_PRICE_IN") and cfg.get("price_in") is not None: PRICE_IN = float(cfg["price_in"])
        if not os.environ.get("AGENT_PRICE_OUT") and cfg.get("price_out") is not None: PRICE_OUT = float(cfg["price_out"])
        if not os.environ.get("AGENT_MAX_ROUNDS") and cfg.get("max_rounds"): MAX_ROUNDS = int(cfg["max_rounds"])
    except Exception:
        pass

# ---------- 打开链接 ----------
def _open_url(url):
    """用系统默认方式打开链接 [Termux 优先 termux-open-url]"""
    if IS_TERMUX:
        for cmd in (["termux-open-url", url], ["termux-open", url]):
            try:
                if subprocess.run(cmd, capture_output=True, timeout=10).returncode == 0:
                    return True
            except Exception:
                continue
        return False
    try:
        import webbrowser
        return bool(webbrowser.open(url))
    except Exception:
        return False

def _warn_secret_perms(path):
    try:
        if os.name == "posix" and os.path.exists(path):
            if os.stat(path).st_mode & 0o077:
                _log("WARN", f"{os.path.basename(path)} 权限过宽，建议执行: chmod 600 {path}")
    except Exception:
        pass

def load_api_key():
    k = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if k:
        return k
    if os.path.exists(KEY_FILE):
        _warn_secret_perms(KEY_FILE)
        try:
            with open(KEY_FILE, encoding="utf-8") as f:
                k = f.read().strip()
            if k:
                return k
        except Exception:
            pass
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except Exception:
        interactive = False
    if not interactive:
        return ""
    _log("WARN", "未找到 DEEPSEEK_API_KEY")
    _log("INFO", "打开浏览器: https://platform.deepseek.com/api_keys")
    _open_url("https://platform.deepseek.com/api_keys")
    _log("INFO", "粘贴 API Key 后回车 [留空退出]")
    try:
        k = input(_rl_prompt(_c("api-key: ", "cyan"))).strip()
    except Exception:
        k = ""
    if k:
        try:
            _write_secret_file(KEY_FILE, k)
            _log("OK", f"已保存到 {KEY_FILE} [权限 600]")
        except Exception as e:
            _log("ERROR", f"保存失败: {e}")
    return k

# ---------- TTY ----------
def disable_flow_control():
    if IS_WIN:
        return
    try:
        import termios
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return
        attrs = termios.tcgetattr(fd)
        attrs[0] &= ~termios.IXON
        termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
    except Exception:
        pass

# ---------- Tools ----------
TOOLS = [
    {"type": "function", "function": {"name": "read",
        "description": "read file [cached: unchanged files return a short [cache] notice; use force=true to re-read full content; offset/limit are 1-based line numbers]",
        "parameters": {"type": "object",
            "properties": {"path": {"type": "string"},
                           "offset": {"type": "integer"},
                           "limit": {"type": "integer"},
                           "force": {"type": "boolean", "default": False}},
            "required": ["path"]}}},
    {"type": "function", "function": {"name": "write", "description": "overwrite file [auto backup]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "append", "description": "append to file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "patch", "description": "replace unique snippet [old->new, auto backup]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}, "required": ["path", "old", "new"]}}},
    {"type": "function", "function": {"name": "edit_lines", "description": "replace line range [1-based, end inclusive]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}, "new": {"type": "string"}}, "required": ["path", "start", "end", "new"]}}},
    {"type": "function", "function": {"name": "apply_patch", "description": "apply unified diff [context lines are verified strictly]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "diff": {"type": "string"}}, "required": ["path", "diff"]}}},
    {"type": "function", "function": {"name": "edit", "description": "replace old with new [count=0 all, count=1 first]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}, "count": {"type": "integer", "default": 0}}, "required": ["path", "old", "new"]}}},
    {"type": "function", "function": {"name": "list", "description": "list directory",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "default": "."}, "recursive": {"type": "boolean"}}, "required": []}}},
    {"type": "function", "function": {"name": "tree", "description": "tree directory [depth]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "default": "."}, "depth": {"type": "integer", "default": 3}}, "required": []}}},
    {"type": "function", "function": {"name": "glob", "description": "find by pattern",
        "parameters": {"type": "object", "properties": {"pattern": {"type": "string"}, "root": {"type": "string", "default": "."}}, "required": ["pattern"]}}},
    {"type": "function", "function": {"name": "grep", "description": "regex search",
        "parameters": {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string", "default": "."}, "glob": {"type": "string", "default": "*"}}, "required": ["pattern"]}}},
    {"type": "function", "function": {"name": "fetch", "description": "fetch URL text [blocks private/loopback incl. redirects]",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}, "max": {"type": "integer", "default": 4000}}, "required": ["url"]}}},
    {"type": "function", "function": {"name": "render", "description": "render Markdown [optionally to file]",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}, "to_file": {"type": "string"}}, "required": ["text"]}}},
    {"type": "function", "function": {"name": "mkdir", "description": "create directory",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "move", "description": "move/rename",
        "parameters": {"type": "object", "properties": {"src": {"type": "string"}, "dst": {"type": "string"}}, "required": ["src", "dst"]}}},
    {"type": "function", "function": {"name": "delete", "description": "delete file/dir [interactive confirm in terminal only]",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "recursive": {"type": "boolean"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "file_diff", "description": "colored diff of two files",
        "parameters": {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}}, "required": ["a", "b"]}}},
    {"type": "function", "function": {"name": "now", "description": "current time", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "remember", "description": "store numbered memory entry. scope=project -> <cwd>/.agent/memory.json; scope=user -> program dir .agent_user/memory.json [cross-project profile/preferences]",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "string"},
            "scope": {"type": "string", "enum": ["project", "user"], "default": "project"}}, "required": ["key", "value"]}}},
    {"type": "function", "function": {"name": "recall", "description": "recall memory by key [scope auto: project then user]",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"},
            "scope": {"type": "string", "enum": ["auto", "project", "user"], "default": "auto"}}, "required": ["key"]}}},
    {"type": "function", "function": {"name": "forget", "description": "delete memory entry by key",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"},
            "scope": {"type": "string", "enum": ["auto", "project", "user"], "default": "auto"}}, "required": ["key"]}}},
    {"type": "function", "function": {"name": "memory_list", "description": "list memory entries and summaries",
        "parameters": {"type": "object", "properties": {"scope": {"type": "string", "enum": ["all", "project", "user"], "default": "all"}}, "required": []}}},
    {"type": "function", "function": {"name": "summary", "description": "read or write the condensed project/user memory summary [project -> <cwd>/.agent/summary.md; user -> program dir .agent_user/summary.md]",
        "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["get", "set", "append"], "default": "get"},
            "text": {"type": "string"}, "scope": {"type": "string", "enum": ["project", "user"], "default": "project"}}, "required": []}}},
    {"type": "function", "function": {"name": "task_add", "description": "add task to .agent/tasks.json",
        "parameters": {"type": "object", "properties": {"title": {"type": "string"}, "note": {"type": "string", "default": ""}}, "required": ["title"]}}},
    {"type": "function", "function": {"name": "task_list", "description": "list tasks [filter by status]",
        "parameters": {"type": "object", "properties": {"status": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {"name": "task_update", "description": "update task status/note",
        "parameters": {"type": "object", "properties": {"id": {"type": "integer"}, "status": {"type": "string"}, "note": {"type": "string"}}, "required": ["id"]}}},
]
if ENABLE_SHELL:
    TOOLS.append({"type": "function", "function": {"name": "shell",
        "description": "execute system command [PowerShell on Windows, sh on Linux/Termux]. Always pass purpose: one short sentence saying what you are trying to achieve, shown to the user before a risky command runs.",
        "parameters": {"type": "object", "properties": {
            "cmd": {"type": "string"},
            "cwd": {"type": "string"},
            "purpose": {"type": "string"}}, "required": ["cmd"]}}})

# ---------- Tool implementations ----------
def _resolve(p):
    p = os.path.expanduser(str(p))
    return p if os.path.isabs(p) else os.path.join(BASE, p)

def _clip(s, n=MAX_TOOL_CHARS):
    if s is None:
        return ""
    return s if len(s) <= n else s[:n] + f"\n...[truncated {len(s) - n} chars]"

def _deny_secret(p):
    """凭据文件 [key.txt] 对全部工具一致拒绝; 解析符号链接, 防 ln -s 绕过"""
    try:
        rp = os.path.realpath(p)
        return any(rp == os.path.realpath(f) for f in _SENSITIVE_FILES)
    except Exception:
        return False

def _backup(p):
    """备份单个文件; 返回 (ok, msg)。不存在的文件视为无需备份 (True, '')"""
    if not os.path.exists(p) or not os.path.isfile(p):
        return True, ""
    try:
        with BACKUP_LOCK:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            idx = _load_json(BACKUP_INDEX, [])
            if not isinstance(idx, list):
                idx = []
            tag = time.strftime("%Y%m%d%H%M%S") + f"-{time.time_ns() % 1000000000:09d}"
            fp = hashlib.sha1(os.path.abspath(p).encode("utf-8")).hexdigest()[:8]
            rel = f"{tag}_{fp}_{os.path.basename(p)}"
            dst = os.path.join(BACKUP_DIR, rel)
            shutil.copy2(p, dst)
            idx.append({"file": rel, "target": os.path.abspath(p), "kind": "file", "ts": _now()})
            _prune_backups(idx)
            if not _save_json(BACKUP_INDEX, idx):
                return False, "备份索引写入失败"
            return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"

def _backup_dir(p):
    """备份整个目录 [目录删除可回滚]; 返回 (ok, msg)"""
    if not os.path.isdir(p) or os.path.islink(p):
        return True, ""
    try:
        with BACKUP_LOCK:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            idx = _load_json(BACKUP_INDEX, [])
            if not isinstance(idx, list):
                idx = []
            tag = time.strftime("%Y%m%d%H%M%S") + f"-{time.time_ns() % 1000000000:09d}"
            fp = hashlib.sha1(os.path.abspath(p).encode("utf-8")).hexdigest()[:8]
            rel = f"{tag}_{fp}_{os.path.basename(p) or 'root'}.dir"
            dst = os.path.join(BACKUP_DIR, rel)
            shutil.copytree(p, dst, symlinks=True)
            size = sum(len(files) for _, _, files in os.walk(dst))
            idx.append({"file": rel, "target": os.path.abspath(p), "kind": "dir",
                        "files": size, "ts": _now()})
            _prune_backups(idx)
            if not _save_json(BACKUP_INDEX, idx):
                return False, "备份索引写入失败"
            return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"

def _prune_backups(idx):
    """按份数淘汰最旧备份 [调用方持有 BACKUP_LOCK]"""
    while len(idx) > BACKUP_KEEP:
        old = idx.pop(0)
        path = os.path.join(BACKUP_DIR, str(old.get("file", "")))
        try:
            if old.get("kind") == "dir":
                shutil.rmtree(path, ignore_errors=True)
            else:
                os.remove(path)
        except Exception:
            pass

def _undo():
    """回滚最近一次备份 [文件/目录]; 支持连续回滚"""
    with BACKUP_LOCK:
        if not os.path.isdir(BACKUP_DIR):
            return "没有可回滚的备份"
        idx = _load_json(BACKUP_INDEX, [])
        if not isinstance(idx, list) or not idx:
            return "没有可回滚的备份"
        rec = idx[-1]
        src = os.path.join(BACKUP_DIR, str(rec.get("file", "")))
        target = str(rec.get("target", ""))
        kind = str(rec.get("kind") or "file")
        alive = os.path.isdir(src) if kind == "dir" else os.path.isfile(src)
        if not target or not alive:
            idx.pop()
            _save_json(BACKUP_INDEX, idx)
            return "备份记录损坏，已跳过"
        d = os.path.dirname(target)
        if d:
            os.makedirs(d, exist_ok=True)
        if kind == "dir":
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(src, target, symlinks=True)
            shutil.rmtree(src, ignore_errors=True)
        else:
            shutil.copy2(src, target)
            try:
                os.remove(src)
            except Exception:
                pass
        idx.pop()
        _save_json(BACKUP_INDEX, idx)
        try:
            with READ_CACHE_LOCK:
                _READ_CACHE.pop(target, None)
        except Exception:
            pass
        return f"已回滚 {target}"

def _syntax_check(p):
    if not p.endswith(".py"):
        return ""
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            src = f.read()
        compile(src, p, "exec")
    except SyntaxError as e:
        return f"\n[syntax] {e.msg} [line {e.lineno}]"
    except Exception:
        pass
    return ""

def _file_sig(p):
    try:
        st = os.stat(p)
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None

def _read(p, offset=0, limit=None, force=False):
    p = _resolve(p)
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(p):
        return f"not found: {p}"
    if os.path.isdir(p):
        return _list(p, False)
    try:
        size = os.path.getsize(p)
    except Exception:
        size = 0
    if size > MAX_FILE_BYTES:
        return f"file too large [{size} bytes > {MAX_FILE_BYTES}; use grep or shell instead]"
    sig = _file_sig(p)

    if offset or limit:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except Exception as e:
            return f"ERROR: {type(e).__name__}: {e}"
        total = len(lines)
        o = max(0, int(offset or 1) - 1)
        if total and o >= total:
            return f"ERROR: offset {offset} beyond EOF [{total} lines]"
        lim = int(limit) if limit else None
        seg = lines[o:o + lim] if lim is not None else lines[o:]
        rows = [f"{o + i + 1:>5}| {ln}" for i, ln in enumerate(seg)]
        return _clip("\n".join(rows), MAX_READ_CHARS) or f"(empty range: no line at offset {offset or 1})"

    if READ_CACHE_ENABLED and not force:
        with READ_CACHE_LOCK:
            entry = _READ_CACHE.get(p)
            if entry and entry.get("sig") == sig:
                _READ_CACHE.move_to_end(p)
                return (f"[cache] {p} unchanged since {entry['ts']} "
                        f"[{entry['lines']} lines, {entry['chars']} chars]. "
                        f"force=true 只是跳过缓存, 内容照样截到 {MAX_READ_CHARS} 字符; "
                        f"要看别的区间请用 offset/limit.")

    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    if READ_CACHE_ENABLED:
        with READ_CACHE_LOCK:
            _READ_CACHE[p] = {
                "sig": sig,
                "ts": time.strftime("%H:%M:%S"),
                "lines": (txt.count("\n") + 1) if txt else 0,
                "chars": len(txt),
            }
            _READ_CACHE.move_to_end(p)
            while len(_READ_CACHE) > READ_CACHE_MAX:
                _READ_CACHE.popitem(last=False)

    if len(txt) > MAX_READ_CHARS:
        lines = txt.splitlines()
        acc, cut = 0, len(lines)
        for i, ln in enumerate(lines):
            acc += len(ln) + 1
            if acc > MAX_READ_CHARS:
                cut = i
                break
        head = "\n".join(lines[:cut])
        return (head +
                f"\n[truncated: file has {len(lines)} lines / {len(txt)} chars; "
                f"use offset/limit for more]")
    return _clip(txt, MAX_READ_CHARS)

def _drop_cache(*paths):
    with READ_CACHE_LOCK:
        for p in paths:
            _READ_CACHE.pop(p, None)

def _write(p, content, mode="w"):
    p = _resolve(p)
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    if mode == "w":
        ok, why = _backup(p)
        if not ok:
            return f"ERROR: backup failed [{why}]; write aborted"
    try:
        with open(p, mode, encoding="utf-8") as f:
            f.write(content)
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    _drop_cache(p)
    return f"{'appended' if mode == 'a' else 'written'} {p} [{len(content)} chars]{_syntax_check(p)}"

def _patch(p, old, new):
    p = _resolve(p)
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(p):
        return f"not found: {p}"
    with open(p, encoding="utf-8", errors="replace") as f:
        txt = f.read()
    n = txt.count(old)
    if n == 0:
        return "fail: old not found"
    if n > 1:
        return f"fail: old occurs {n} times [must be unique]"
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; patch aborted"
    try:
        _atomic_write_text(p, txt.replace(old, new, 1))
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    _drop_cache(p)
    return f"replaced 1 in {p}{_syntax_check(p)}"

def _edit(p, old, new, count=0):
    p = _resolve(p)
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(p):
        return f"not found: {p}"
    with open(p, encoding="utf-8", errors="replace") as f:
        txt = f.read()
    total = txt.count(old) if old else 0
    if not old or total == 0:
        return "ERROR: old not found"
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; edit aborted"
    if count and count > 0:
        replaced, new_txt = min(total, count), txt.replace(old, new, count)
    else:
        replaced, new_txt = total, txt.replace(old, new)
    try:
        _atomic_write_text(p, new_txt)
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    _drop_cache(p)
    return f"OK: replaced {replaced} in {p}{_syntax_check(p)}"

def _edit_lines(p, start, end, new):
    p = _resolve(p)
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(p):
        return f"not found: {p}"
    with open(p, encoding="utf-8", errors="replace") as f:
        orig = f.read()
    trailing_nl = orig.endswith("\n")
    lines = orig.splitlines()
    s, e = int(start), int(end)
    if s < 1 or e < s or s > len(lines) + 1:
        return f"fail: invalid line range [file has {len(lines)} lines]"
    e = min(e, len(lines))
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; edit aborted"
    new_lines = lines[:s - 1] + (new.splitlines() if new else []) + lines[e:]
    try:
        _atomic_write_text(p, "\n".join(new_lines) + ("\n" if trailing_nl else ""))
    except Exception as ex:
        return f"ERROR: {type(ex).__name__}: {ex}"
    _drop_cache(p)
    return f"replaced lines {s}-{e} in {p} [now {len(new_lines)} lines]{_syntax_check(p)}"

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

def _apply_unified(orig, diff_text):
    src = orig.splitlines()
    lines = diff_text.splitlines()
    hunks, i = [], 0
    while i < len(lines):
        m = _HUNK_RE.match(lines[i])
        if not m:
            i += 1
            continue
        old_start = int(m.group(1))
        old_cnt = int(m.group(2)) if m.group(2) is not None else 1
        new_cnt = int(m.group(4)) if m.group(4) is not None else 1
        i += 1
        body = []
        while i < len(lines) and not lines[i].startswith("@@"):
            bl = lines[i]
            if bl.startswith("\\"):
                i += 1
                continue
            body.append(" " if bl == "" else bl)
            i += 1
        hunks.append((old_start, old_cnt, new_cnt, body))
    if not hunks:
        return None
    out, cursor = [], 0
    for old_start, old_cnt, new_cnt, body in hunks:
        start_idx = old_start - 1 if old_cnt > 0 else old_start
        if start_idx < cursor or start_idx > len(src):
            return None
        out.extend(src[cursor:start_idx])
        cursor = start_idx
        oc = nc = 0
        for bl in body:
            tag, content = bl[0], bl[1:]
            if tag == " ":
                if cursor >= len(src) or src[cursor] != content:
                    return None
                out.append(content); cursor += 1; oc += 1; nc += 1
            elif tag == "-":
                if cursor >= len(src) or src[cursor] != content:
                    return None
                cursor += 1; oc += 1
            elif tag == "+":
                out.append(content); nc += 1
            else:
                return None
        if oc != old_cnt or nc != new_cnt:
            return None
    out.extend(src[cursor:])
    return "\n".join(out) + ("\n" if orig.endswith("\n") else "")

def _apply_patch(p, diff_text):
    p = _resolve(p)
    if not os.path.exists(p):
        return f"not found: {p}"
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    with open(p, encoding="utf-8", errors="replace") as f:
        orig = f.read()
    result = _apply_unified(orig, diff_text)
    if result is None:
        return "fail: cannot apply patch [bad format or context mismatch]"
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; patch aborted"
    try:
        _atomic_write_text(p, result)
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    _drop_cache(p)
    return f"patch applied {p}{_syntax_check(p)}"

def _list(path=".", recursive=False):
    p = _resolve(path)
    if not os.path.isdir(p):
        return f"not a directory: {p}"
    if recursive:
        items = []
        for root, dirs, files in os.walk(p, followlinks=False):
            dirs[:] = [d for d in dirs if d not in (".git", ".agent", "__pycache__", "node_modules", ".venv", "storage")]
            items.extend(sorted(os.path.relpath(os.path.join(root, x), p) for x in files))
    else:
        items = sorted(x + ("/" if os.path.isdir(os.path.join(p, x)) else "") for x in os.listdir(p))
    return _clip("\n".join(items), 1200)

def _tree(path=".", depth=3):
    p = _resolve(path)
    if not os.path.isdir(p):
        return f"not a directory: {p}"
    out = [str(p)]
    skip = {".git", ".agent", ".agent_backups", "__pycache__", "node_modules", ".venv", "storage"}

    def walk(d, prefix, lvl):
        if lvl > depth:
            return
        try:
            ents = sorted(e for e in os.listdir(d) if e not in skip)
        except Exception:
            return
        for i, name in enumerate(ents):
            full, last = os.path.join(d, name), i == len(ents) - 1
            isdir = os.path.isdir(full) and not os.path.islink(full)
            out.append(prefix + ("└── " if last else "├── ") + name + ("/" if isdir else ("@ " if os.path.islink(full) else "")))
            if isdir:
                walk(full, prefix + ("    " if last else "│   "), lvl + 1)

    walk(p, "", 1)
    return _clip("\n".join(out), 1800)

def _glob(pattern, root="."):
    import glob as _g
    r = _resolve(root)
    hits = sorted(os.path.relpath(x, r) for x in _g.glob(os.path.join(r, pattern), recursive=True))
    return _clip("\n".join(hits), 1200) or "(no match)"

def _grep(pattern, path=".", g="*"):
    base = _resolve(path)
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"regex error: {e}"
    res, walk_files = [], []
    if os.path.isfile(base):
        walk_files = [base]
    else:
        for root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs if d not in (".git", ".agent", ".agent_backups", "__pycache__", "node_modules", ".venv", "storage")]
            for f in files:
                if g == "*" or f.endswith(g.lstrip("*")):
                    walk_files.append(os.path.join(root, f))
    for f in walk_files:
        if _deny_secret(f):
            continue
        try:
            if os.path.getsize(f) > 2 * 1024 * 1024:
                continue
        except Exception:
            continue
        try:
            label = os.path.relpath(f, BASE)
        except Exception:
            label = f
        try:
            with open(f, encoding="utf-8", errors="ignore") as fh:
                for i, line in enumerate(fh, 1):
                    if rx.search(line):
                        res.append(f"{label}:{i}:{line.strip()[:200]}")
                        if len(res) >= 200:
                            return _clip("\n".join(res), 1500) + "\n...(>200 matches)"
        except Exception:
            pass
    return _clip("\n".join(res), 1500) or "(no match)"

_SEG_SPLIT = re.compile(r"\|\||&&|[;|\n]|`|\$\(")

def _segments(cmd):
    """按 ; | && || 换行 命令替换 切段, 供逐段结构化判定"""
    return [s.strip() for s in _SEG_SPLIT.split(cmd) if s.strip()]

def _tokens(seg):
    try:
        return shlex.split(seg)
    except Exception:
        return seg.split()

def _temp_roots():
    cands = [tempfile.gettempdir(), os.environ.get("TMPDIR"), "/tmp"]
    pfx = os.environ.get("PREFIX")
    if pfx:
        cands.append(os.path.join(pfx, "tmp"))
    roots = []
    for c in cands:
        if c:
            try:
                roots.append(os.path.abspath(c))
            except Exception:
                pass
    return roots

def _in_tmp(abs_path):
    for r in _temp_roots():
        if abs_path == r or abs_path.startswith(r + os.sep):
            return True
    return False

def _check_danger(cmd):
    """返回拦截理由 [str], 安全则返回 None。
    正则粗筛 + 按段结构化判定 (rm 目标 / find 删除 / xargs rm / chmod -R 777)"""
    for pat in DANGER:
        if re.search(pat, cmd):
            return "危险命令模式"
    base = os.path.abspath(BASE)
    home = os.path.abspath(os.path.expanduser("~"))
    for m in _RM_RE.finditer(cmd):
        tgt = m.group(2).strip("'\"")
        if not tgt or tgt.startswith("-"):
            continue
        abs_t = os.path.abspath(_resolve(tgt))
        if abs_t == os.path.abspath(os.sep):
            return f"rm {abs_t} 根目录"
        if abs_t == base or base.startswith(abs_t + os.sep):
            return f"rm {abs_t} 工作目录或其上级"
        if abs_t == home or home.startswith(abs_t + os.sep):
            return f"rm {abs_t} 家目录或其上级"
        if re.search(r"[rR]", m.group(1) or ""):
            inside = abs_t == base or abs_t.startswith(base + os.sep)
            if not inside and not _in_tmp(abs_t):
                return f"rm -rf {abs_t} 在工作目录和临时目录之外"
    if re.search(r"\|\s*xargs\s+(?:-\S+\s+)*rm\b", cmd.replace("\\", "/")):
        return "xargs rm 删除目标不可控"
    for seg in _segments(cmd):
        toks = _tokens(seg)
        if not toks:
            continue
        prog = os.path.basename(toks[0])
        if prog == "find" and any(t in ("-delete", "-exec", "-execdir", "-ok") for t in toks):
            roots = [t for t in toks[1:] if not t.startswith("-") and t not in ("(", ")", "!", ",")]
            if not roots:
                return "find 删除: 未指定搜索目录"
            for r in roots:
                abs_r = os.path.abspath(_resolve(r))
                inside = abs_r == base or abs_r.startswith(base + os.sep)
                if not inside and not _in_tmp(abs_r):
                    return f"find 在 {abs_r} 删除 [工作目录外]"
        if prog == "chmod" and "777" in toks:
            flags = "".join(t for t in toks if t.startswith("-"))
            if re.search(r"[rR]", flags):
                return "chmod -R 777 权限全开"
    flat = re.sub(r"[\"']", "", cmd).replace("\\", "/")
    for f in _SENSITIVE_FILES:
        name = os.path.basename(f)
        if name and name.lower() in flat.lower():
            return f"凭据文件 {name}"
    for name in _SECRET_HINTS:
        if re.search(r"(?:^|[\s/'=])" + re.escape(name) + r"(?=$|[\s'\"])", flat):
            return f"凭据文件 {name}"
    return None

def _shell_cmdline(cmd):
    if IS_WIN:
        # PowerShell 在中文系统按 GBK 输出, 先把控制台编码钉到 UTF-8
        pre = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
               "$OutputEncoding=[Text.Encoding]::UTF8;")
        return ["powershell", "-NoProfile", "-Command", pre + cmd]
    candidates = ["/bin/sh", "/usr/bin/sh"]
    prefix = os.environ.get("PREFIX", "")
    if prefix:
        candidates.append(os.path.join(prefix, "bin", "sh"))
    for sh in candidates:
        if os.path.exists(sh):
            return [sh, "-c", cmd]
    return ["sh", "-c", cmd]

_CMD_HINTS = (
    (r"^\s*(sudo\s+)?rm\b", "删除文件或目录"),
    (r"^\s*(sudo\s+)?(mv|move)\b", "移动或重命名文件"),
    (r"^\s*(sudo\s+)?cp\b", "复制文件"),
    (r"^\s*(sudo\s+)?(mkdir|touch)\b", "新建目录或文件"),
    (r"^\s*(sudo\s+)?chmod\b", "修改文件权限"),
    (r"^\s*(sudo\s+)?chown\b", "修改文件属主"),
    (r"^\s*(sudo\s+)?(apt|apt-get|yum|dnf|brew|pkg|pip3?|npm|pnpm|yarn)\b", "安装或升级软件包"),
    (r"^\s*(sudo\s+)?git\b", "执行 git 操作"),
    (r"^\s*(python3?|node|bash|sh|zsh)\b", "运行脚本或程序"),
    (r"^\s*(curl|wget)\b", "下载网络内容"),
    (r"^\s*(tar|unzip|zip|gzip)\b", "打包或解包"),
    (r"^\s*(kill|pkill|killall)\b", "结束进程"),
    (r"^\s*(find|grep|rg|ls|cat|head|tail|wc|du|df)\b", "查看文件或目录"),
    (r"^\s*systemctl\b", "管理后台服务"),
)

def _describe_cmd(cmd):
    """没有 purpose 时, 按命令形态给一句人话 [先看危险形态, 再看首词]"""
    c = " ".join(cmd.split())
    if re.search(r"\|\s*(sudo\s+)?(sh|bash|zsh)\b", c):
        return "把管道里的内容直接交给 shell 执行"
    if re.search(r"\bfind\b.*\s-delete\b", c) or re.search(r"\bfind\b.*-exec\s+rm\b", c):
        return "批量删除匹配到的文件"
    if re.search(r">\s*/(etc|dev|boot|usr|bin)\b", c):
        return "向系统目录写入内容"
    if re.search(r"\btruncate\b|\bdd\b.*\bof=", c):
        return "清空或覆盖文件内容"
    if re.search(r"\bmv\b.*\s/dev/null\b", c):
        return "把文件丢进 /dev/null [等于删除]"
    for pat, desc in _CMD_HINTS:
        if re.match(pat, c):
            return desc
    return ""

def _confirm_shell(cmd, purpose="", why=""):
    """危险命令确认: [shell] 具体命令 / 这条命令想做什么 / 是否执行"""
    note = (purpose or "").strip() or _describe_cmd(cmd) or why or "执行这条命令"
    one = " ".join(cmd.split())
    if len(one) > 160:
        one = one[:157] + "…"
    with _status_hold():
        print(f"  {_c('[shell]', 'bred', 'bold')} {_c(one, 'w_white')}")
        print(f"  {_c(note, 'gray')}")
        try:
            ans = input(_rl_prompt(f"  {_c('是否执行?', 'yellow', 'bold')} [y/N]: ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
    return ans == "y"

def _can_prompt():
    """要问用户时: 确认开关开着, 且在终端交互线程里"""
    return (CONFIRM and threading.current_thread() is threading.main_thread()
            and sys.stdin is not None and sys.stdin.isatty())

def _shell(cmd, cwd=None, purpose=""):
    bad = _check_danger(cmd)
    if bad:
        if _can_prompt():
            if not _confirm_shell(cmd, purpose, bad):
                return f"denied [{bad}]"
        else:
            return f"BLOCKED: dangerous command in non-interactive mode [{bad}]; retry from terminal for interactive confirm"
    env = os.environ.copy()
    # 别把自家凭据带进子进程: printenv/env 的输出会回流到模型上下文和历史记录
    for _k in [k for k, v in env.items() if isinstance(v, str) and API_KEY and API_KEY in v]:
        env.pop(_k, None)
    env.pop("DEEPSEEK_API_KEY", None)
    env["PYTHONUTF8"], env["PYTHONIOENCODING"] = "1", "utf-8"
    if IS_WIN:
        env["PYTHONLEGACYWINDOWSSTDIO"] = "0"
    argv = _shell_cmdline(cmd)
    cwd_arg = _resolve(cwd) if cwd else BASE
    if not os.path.isdir(cwd_arg):
        return f"ERROR: cwd not found: {cwd_arg}"
    proc = None
    try:
        if IS_WIN:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    cwd=cwd_arg, env=env)
        else:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    cwd=cwd_arg, env=env, start_new_session=True)
        try:
            out_s, err_s = proc.communicate(timeout=SHELL_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                if IS_WIN:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=5)
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.communicate(timeout=3)
            except Exception:
                pass
            return _err(f"timeout[{SHELL_TIMEOUT}s]")
    except KeyboardInterrupt:
        try:
            if proc is not None and proc.poll() is None:
                if IS_WIN:
                    proc.kill()
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
        raise
    except FileNotFoundError:
        return f"ERROR: shell interpreter unavailable: {argv[0]}"
    except PermissionError:
        return f"ERROR: cwd permission denied: {cwd_arg}"
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    rc = proc.returncode
    out = f"exit={rc}"
    if out_s:
        out += f"\n{out_s}"
    if err_s:
        out += f"\n[stderr]\n{err_s}"
    text = _clip(out)
    return _ok(text) if rc == 0 else _err(text)

def _resolve_host_ips(host):
    """A/AAAA 全量解析: 任何一条解析到内网都视为不可访问"""
    ips = []
    try:
        for info in socket.getaddrinfo(host, None, 0, socket.SOCK_STREAM):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except Exception as e:
        return [], str(e)
    return ips, ""

def _ip_blocked(ip):
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified)

def _url_allowed(url):
    try:
        u = urlparse(url)
    except Exception:
        return False, "bad url"
    if u.scheme not in ("http", "https"):
        return False, "only http/https"
    if SSRF_ALLOW_PRIVATE:
        return True, ""
    host = (u.hostname or "").strip().lower()
    if not host:
        return False, "empty host"
    if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
        return False, "localhost denied"
    try:
        ip = ipaddress.ip_address(host)
        if _ip_blocked(ip):
            return False, f"private IP denied: {ip}"
    except ValueError:
        pass
    ips, err = _resolve_host_ips(host)
    if err:
        return False, f"dns failed: {err}"
    for ip_s in ips:
        try:
            ip = ipaddress.ip_address(ip_s)
            if _ip_blocked(ip):
                return False, f"private IP denied: {ip}"
        except ValueError:
            continue
    return True, ""

class _FetchBlocked(Exception):
    pass

class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, why = _url_allowed(newurl)
        if not ok:
            raise _FetchBlocked(why)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def _fetch(url, maxn=4000):
    ok, why = _url_allowed(url)
    if not ok:
        return why
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    opener = urllib.request.build_opener(_SafeRedirect)
    try:
        with opener.open(req, timeout=30) as r:
            raw = r.read(MAX_FETCH_BYTES + 1)
            enc = r.headers.get_content_charset() or "utf-8"
            cut = len(raw) > MAX_FETCH_BYTES
            if cut:
                raw = raw[:MAX_FETCH_BYTES]
    except _FetchBlocked as e:
        return f"blocked redirect: {e}"
    except Exception as e:
        return f"request failed: {e}"
    txt = raw.decode(enc, errors="replace")
    txt = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", txt)
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    out = _clip(re.sub(r"\s+", " ", txt).strip(), int(maxn))
    if cut:
        out += "\n...[http body truncated]"
    return out

def _mkdir(p):
    p = _resolve(p)
    os.makedirs(p, exist_ok=True)
    return f"created {p}"

def _move(src, dst):
    s, d = _resolve(src), _resolve(dst)
    if _deny_secret(s) or _deny_secret(d):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(s):
        return f"not found: {s}"
    os.makedirs(os.path.dirname(d) or ".", exist_ok=True)
    try:
        shutil.move(s, d)
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    _drop_cache(s, d)
    return f"moved {s} -> {d}"

def _dir_bulk(p, max_files=20000, max_bytes=512 * 1024 * 1024):
    """目录规模探测: 超过阈值返回 (文件数, 字节数), 否则 None"""
    n, total = 0, 0
    for root, dirs, files in os.walk(p, followlinks=False):
        for f in files:
            n += 1
            try:
                total += os.path.getsize(os.path.join(root, f))
            except Exception:
                pass
            if n > max_files or total > max_bytes:
                return (n, total)
    return None

def _delete(p, recursive=False):
    p = _resolve(p)
    if _deny_secret(p):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(p):
        return f"not found: {p}"
    is_dir = os.path.isdir(p) and not os.path.islink(p)
    if _can_prompt():
        what = "整个目录，含全部内容" if is_dir else "文件"
        with _status_hold():
            print(f"  {_c('[delete]', 'bred', 'bold')} {_c(p, 'w_white')}")
            print(f"  {_c(what + '，删掉后可回滚', 'gray')}")
            try:
                ans = input(_rl_prompt(f"  {_c('是否删除?', 'yellow', 'bold')} [y/N]: ")).strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = ""
        if ans != "y":
            return "cancelled"
    elif is_dir and recursive and _dir_bulk(p):
        return "BLOCKED: 目录过大，非交互模式不做整目录备份 [请在终端确认后删除]"
    try:
        if is_dir:
            if not recursive:
                if os.listdir(p):
                    return "ERROR: 目录非空，需要 recursive=true [会整目录备份]"
                os.rmdir(p)          # 空目录, 无需备份
            else:
                ok, why = _backup_dir(p)
                if not ok:
                    return f"ERROR: backup failed [{why}]; delete aborted"
                shutil.rmtree(p)
        else:
            ok, why = _backup(p)
            if not ok:
                return f"ERROR: backup failed [{why}]; delete aborted"
            os.remove(p)
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    _drop_cache(p)
    return f"deleted {p}" + ("" if is_dir and not recursive else "  [已备份，可说 撤销 回滚]")

def _file_diff(a, b):
    pa, pb = _resolve(a), _resolve(b)
    if _deny_secret(pa) or _deny_secret(pb):
        return "ERROR: access denied [credential file]"
    if not os.path.exists(pa): return f"not found: {pa}"
    if not os.path.exists(pb): return f"not found: {pb}"
    with open(pa, encoding="utf-8", errors="replace") as f:
        ta = f.read().splitlines(keepends=True)
    with open(pb, encoding="utf-8", errors="replace") as f:
        tb = f.read().splitlines(keepends=True)
    d = "".join(difflib.unified_diff(ta, tb, fromfile=str(pa), tofile=str(pb)))
    return color_diff(_clip(d, 4000)) if d else "(no diff)"

def _scope_or_default(v, allow=("project", "user")):
    s = str(v or "").strip().lower()
    return s if s in allow else allow[0]

def _do_inner(name, a):
    if name == "read": return _read(a["path"], a.get("offset"), a.get("limit"), bool(a.get("force")))
    if name == "write": return _write(a["path"], a.get("content", ""), "w")
    if name == "append": return _write(a["path"], a.get("content", ""), "a")
    if name == "patch": return _patch(a["path"], a["old"], a["new"])
    if name == "edit": return _edit(a["path"], a["old"], a["new"], int(a.get("count") or 0))
    if name == "edit_lines": return _edit_lines(a["path"], a["start"], a["end"], a["new"])
    if name == "apply_patch": return _apply_patch(a["path"], a["diff"])
    if name == "list": return _list(a.get("path", "."), bool(a.get("recursive")))
    if name == "tree": return _tree(a.get("path", "."), int(a.get("depth", 3)))
    if name == "glob": return _glob(a["pattern"], a.get("root", "."))
    if name == "grep": return _grep(a["pattern"], a.get("path", "."), a.get("glob", "*"))
    if name == "shell" and ENABLE_SHELL: return _shell(a["cmd"], a.get("cwd"), a.get("purpose", ""))
    if name == "fetch": return _fetch(a["url"], a.get("max", 4000))
    if name == "render":
        text = _render_md_py(a["text"])
        target = a.get("to_file")
        if target:
            tp = _resolve(target)
            if _deny_secret(tp):
                return "ERROR: access denied [credential file]"
            ok, why = _backup(tp)
            if not ok:
                return f"ERROR: backup failed [{why}]; write aborted"
            try:
                _atomic_write_text(tp, a["text"])
            except Exception as e:
                return f"ERROR: {type(e).__name__}: {e}"
            _drop_cache(tp)
        return _clip(text, 4000) + (f"\n[written {target}]" if target else "")
    if name == "mkdir": return _mkdir(a["path"])
    if name == "move": return _move(a["src"], a["dst"])
    if name == "delete": return _delete(a["path"], bool(a.get("recursive")))
    if name == "file_diff": return _file_diff(a["a"], a["b"])
    if name == "now": return time.strftime("%Y-%m-%d %H:%M:%S %Z")
    if name == "remember":
        k = str(a.get("key", "")).strip()
        if not k: return "ERROR: empty key"
        scope = _scope_or_default(a.get("scope"))
        ok, eid, act = _mem_set(scope, k, str(a.get("value", "")))
        if not ok:
            return f"ERROR: memory write failed [{act}]; nothing saved"
        return f"OK: [{scope}] #{eid} {act} {k} [file: {_mem_file(scope)}]"
    if name == "recall":
        k = str(a.get("key", "")).strip()
        scope = str(a.get("scope") or "auto").lower()
        order = ["project", "user"] if scope not in ("project", "user") else [scope]
        for sc in order:
            hit = _mem_get(sc, k)
            if hit:
                return _mem_format(sc, hit)
        return f"ERROR: no memory for {k}"
    if name == "forget":
        k = str(a.get("key", "")).strip()
        scope = str(a.get("scope") or "auto").lower()
        order = ["project", "user"] if scope not in ("project", "user") else [scope]
        for sc in order:
            status = _mem_del(sc, k)
            if status == "deleted":
                return f"OK: [{sc}] forgotten {k}"
            if status == "error":
                return f"ERROR: memory write failed; {k} still present"
        return f"ERROR: no memory for {k}"
    if name == "memory_list":
        scope = str(a.get("scope") or "all").lower()
        scopes = ["project", "user"] if scope == "all" else [scope if scope in ("project", "user") else "project"]
        lines = []
        for sc in scopes:
            st = _load_store(sc)
            lines.append(f"== {sc} [{_mem_file(sc)}] ==")
            sm = _summary_read(sc)
            if sm:
                lines.append(f"summary: {sm[:500]}")
            if not st["entries"]:
                lines.append("(no entries)")
            for e in st["entries"]:
                lines.append(_mem_format(sc, e))
        return _clip("\n".join(lines), 2500) or "(no memory)"
    if name == "summary":
        scope = _scope_or_default(a.get("scope"))
        act = str(a.get("action") or "get").lower()
        text = str(a.get("text") or "")
        if act == "get" or not text:
            return _summary_read(scope) or "(no summary)"
        with MEM_LOCK:
            if act == "append":
                old = _summary_read(scope)
                new = (old.rstrip() + "\n" + text).strip() if old.strip() else text
            else:
                new = text
            if not _summary_write(scope, new):
                return "ERROR: summary write failed; nothing saved"
        return f"OK: [{scope}] summary saved [{len(new)} chars] [file: {_sum_file(scope)}]"
    if name == "task_add":
        title = str(a.get("title", "")).strip()
        if not title: return "ERROR: empty title"
        ts = _load_tasks()
        tid = max([t.get("id", 0) for t in ts], default=0) + 1
        ts.append({"id": tid, "title": title, "note": a.get("note", ""),
                   "status": "todo", "created": _now(), "updated": _now()})
        if not _save_tasks(ts):
            return f"ERROR: task write failed; #{tid} not saved"
        return f"OK: task #{tid} added: {title}"
    if name == "task_list":
        ts = _load_tasks()
        if a.get("status"):
            ts = [t for t in ts if t.get("status") == a["status"]]
        if not ts: return "(no tasks)"
        return "\n".join(f"#{t.get('id')} [{t.get('status','todo')}] {t.get('title','')}"
                         + (f" - {t['note']}" if t.get("note") else "") for t in ts)
    if name == "task_update":
        tid = int(a.get("id") or 0)
        ts = _load_tasks()
        hit = next((t for t in ts if t.get("id") == tid), None)
        if hit is None: return f"ERROR: task #{tid} not found"
        if a.get("status"): hit["status"] = a["status"]
        if a.get("note") is not None: hit["note"] = a["note"]
        hit["updated"] = _now()
        if not _save_tasks(ts):
            return f"ERROR: task write failed; #{tid} unchanged"
        return f"OK: task #{tid} -> [{hit.get('status')}]"
    return f"ERROR: unknown tool {name}"

def do(name, a):
    """统一出口: 异常与字符串结果都归一成 Result, 并剥掉 ANSI 供模型消费"""
    try:
        res = _as_result(_do_inner(name, a))
    except FileNotFoundError as e:
        res = _err(f"ERROR: file not found: {getattr(e, 'filename', '')}")
    except PermissionError as e:
        res = _err(f"ERROR: permission denied: {getattr(e, 'filename', '')}")
    except IsADirectoryError as e:
        res = _err(f"ERROR: is a directory: {getattr(e, 'filename', '')}")
    except KeyError as e:
        res = _err(f"ERROR: missing argument {e}")
    except Exception as e:
        res = _err(f"ERROR: {type(e).__name__}: {e}")
    return Result(res.ok, _strip_ansi(res.text))

def _prompt_sig():
    parts = []
    for f in (USER_MEM_FILE, USER_SUM_FILE, MEM_FILE, SUMMARY_FILE):
        parts.append(str(_file_sig(f)))
    return "|".join(parts)

def build_system_prompt():
    key = (PLAT, MODEL, BASE, IS_TERMUX, IS_WIN, _prompt_sig())
    if key in _SYSTEM_CACHE:
        return _SYSTEM_CACHE[key]
    env = f"{PLAT}{'/Termux' if IS_TERMUX else ''}"
    shell_note = "shell=powershell" if IS_WIN else "shell=sh"
    usum = _summary_read("user")[:MAX_SUMMARY_IN_PROMPT] or "(none)"
    psum = _summary_read("project")[:MAX_SUMMARY_IN_PROMPT] or "(none)"
    def _entries_block(scope):
        st = _load_store(scope)
        rows = [f"#{e['id']} {e['key']} = {e['value']}" for e in st["entries"][-40:]]
        return _clip("\n".join(rows), MAX_SUMMARY_IN_PROMPT) if rows else "(none)"
    uent = _entries_block("user")
    pent = _entries_block("project")
    s = (
        f"code-editing agent. env={env}\n"
        f"{shell_note}\n"
        "utf8 host-enforced: never run reconfigure/chcp/PYTHONUTF8 self-fix.\n"
        "prefer patch/edit over write. no git push/remote/config unless asked.\n"
        "reply in the user's language and in plain words: no canned opening or closing, "
        "no praise padding, no fake enthusiasm.\n"
        "when calling shell, fill purpose with one short sentence about the intent "
        "so the user can judge a risky command.\n"
        "cli has no options: everything on the command line is one plain sentence. "
        "if it looks like a flag, infer what the user wanted and answer in words.\n"
        "cwd is switched by the user saying 切到 <目录>; you cannot change it yourself, so ask them to say it.\n"
        "budget your steps: read with offset/limit once you know the range, instead of chains of sed -n; "
        "greps only to locate. put independent checks in one shell call. every call costs a round.\n"
        "tools: remember/recall/forget/memory_list/summary; task_add/task_list/task_update; data=.agent/\n"
        "memory scopes: project = current workspace .agent/ [memory.json + summary.md]; "
        "user = program dir .agent_user/ [cross-project profile].\n"
        "record stable user facts and preferences with scope=user; record project facts with scope=project; "
        "keep summary concise and refresh it after major work.\n"
        "read is cached: an unchanged file returns a short [cache] notice. "
        "If you see [cache] but the content is no longer in this conversation, "
        "call read[path, force=true].\n"
        f"cwd: {BASE}\n"
        f"project_memory: {AGENT_DIR}\n"
        f"user_memory: {USER_HOME}\n"
        f"[user summary]\n{usum}\n"
        f"[user memory entries]\n{uent}\n"
        f"[project summary]\n{psum}\n"
        f"[project memory entries]\n{pent}\n"
    )
    _SYSTEM_CACHE[key] = s
    return s

# ---------- Session ----------
def session_file(sid):
    safe = "".join(c for c in str(sid) if c.isalnum() or c in "-_")[:64] or "default"
    return os.path.join(SESS_DIR, safe + ".json")

def save_session(sid, messages):
    try:
        os.makedirs(SESS_DIR, exist_ok=True)
        simple = [{"role": m["role"], "content": m.get("content") or ""}
                  for m in messages
                  if m.get("role") in ("user", "assistant") and not m.get("tool_calls")]
        if not _save_json(session_file(sid), simple[-100:]):
            _log("ERROR", "会话保存失败: 磁盘或权限问题")
            return False
        return True
    except Exception as e:
        _log("ERROR", f"会话保存失败: {type(e).__name__}: {e}")
        return False

SESSIONS = OrderedDict()
SESSIONS_LOCK = threading.RLock()

def get_main_session():
    with SESSIONS_LOCK:
        msgs = SESSIONS.get(MAIN_SID)
        if msgs is not None:
            return msgs
    data = _load_json(session_file(MAIN_SID), None)
    with SESSIONS_LOCK:
        msgs = SESSIONS.get(MAIN_SID)
        if msgs is not None:
            return msgs
        if isinstance(data, list) and data:
            msgs = [{"role": "system", "content": build_system_prompt()}] + [
                m for m in data if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
        else:
            msgs = [{"role": "system", "content": build_system_prompt()}]
        SESSIONS[MAIN_SID] = msgs
        return msgs

def reset_main_session():
    """清空会话; epoch 自增, 运行中的轮次结束后不会再写回旧会话"""
    global SESSION_EPOCH
    with SESSIONS_LOCK:
        SESSION_EPOCH += 1
        SESSIONS.pop(MAIN_SID, None)
    try:
        if os.path.exists(session_file(MAIN_SID)):
            os.remove(session_file(MAIN_SID))
    except Exception:
        pass

# ---------- Context prune ----------
def _shrink_tool_call_args(m):
    new_tcs = []
    for tc in m.get("tool_calls") or []:
        fn = dict(tc.get("function") or {})
        try:
            args = json.loads(fn.get("arguments") or "{}")
            for k in ("content", "diff", "new", "old", "value"):
                v = args.get(k)
                if isinstance(v, str) and len(v) > 200:
                    args[k] = v[:200] + "…"
            fn["arguments"] = json.dumps(args, ensure_ascii=False)
        except Exception:
            pass
        new_tcs.append({"id": tc.get("id"),
                        "type": tc.get("type", "function"),
                        "function": fn})
    out = {"role": "assistant",
           "content": (m.get("content") or "")[:300],
           "tool_calls": new_tcs}
    if m.get("reasoning_content"):
        out["reasoning_content"] = m["reasoning_content"]
    return out

def prune(messages):
    if not messages or messages[0].get("role") != "system":
        return messages
    sysmsg, rest = messages[0], messages[1:]
    turns, cur = [], []
    for m in rest:
        if m.get("role") == "user" and cur:
            turns.append(cur); cur = [m]
        else:
            cur.append(m)
    if cur:
        turns.append(cur)
    if len(turns) <= MAX_HISTORY_TURNS:
        return [sysmsg] + rest
    kept = turns[-MAX_HISTORY_TURNS:]
    total = len(kept)
    flat = []
    for i, t in enumerate(kept):
        age = total - 1 - i
        if age >= DROP_TOOL_AFTER_TURNS:
            for m in t:
                if m.get("role") == "user":
                    flat.append(m)
                elif m.get("role") == "assistant" and m.get("content"):
                    flat.append({"role": "assistant",
                                 "content": (m["content"] or "")[:300]})
        elif age >= EARLY_RESULT_TURNS:
            for m in t:
                if m.get("role") == "tool":
                    c = m.get("content") or ""
                    if len(c) > KEEP_RESULT_CHARS:
                        m = dict(m); m["content"] = c[:KEEP_RESULT_CHARS] + "…"
                    flat.append(m)
                elif m.get("role") == "assistant" and m.get("tool_calls"):
                    flat.append(_shrink_tool_call_args(m))
                else:
                    flat.append(m)
        else:
            flat.extend(t)
    return [sysmsg] + flat

def _msg_chars(msgs):
    n = 0
    for m in msgs:
        n += len(m.get("content") or "")
        if m.get("tool_calls"):
            n += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    return n

def _fit_budget(msgs, budget=None):
    """硬预算兜底: 从最旧的工具结果开始对半压缩 [只替换副本, 不动会话原件]"""
    budget = budget or CTX_CHAR_BUDGET
    total = _msg_chars(msgs)
    if total <= budget:
        return msgs
    for i, m in enumerate(msgs):
        if total <= budget:
            break
        if m.get("role") != "tool":
            continue
        c = m.get("content") or ""
        if len(c) <= 400:
            continue
        keep = max(400, len(c) // 2)
        total -= len(c) - keep
        m = dict(m); m["content"] = c[:keep] + "…"
        msgs[i] = m
    return msgs

def _strip_reasoning(msgs):
    out = []
    for m in msgs:
        if m.get("role") == "assistant" and "reasoning_content" in m:
            m = {k: v for k, v in m.items() if k != "reasoning_content"}
        out.append(m)
    return out

def _accumulate_usage(u):
    if not u:
        return
    _usage["calls"] += 1
    _usage["prompt"] += u.get("prompt_tokens", 0)
    _usage["completion"] += u.get("completion_tokens", 0)

def _cost(p, c):
    return p / 1e6 * PRICE_IN + c / 1e6 * PRICE_OUT

def _spend_line(p, c):
    """一次调用的花费说明 [自然表述, 不套模板]"""
    if p <= 0 and c <= 0:
        return "没有产生 token 消耗"
    return f"{p} 输入 / {c} 输出 tokens，约 ¥{_cost(p, c):.4f}"

def _done_line(elapsed, p, c, ok=True):
    """完成行: 结果 / 用时 / 用量与花费 / 剩余额度, 用全角空格分栏"""
    shown = max(1.0, math.ceil(elapsed))      # 亚秒级任务别显示成 00:00:00
    bits = ["跑完了" if ok else "没跑成", "用时 " + _hms(shown)]
    if p or c:
        bits.append(f"{p} 输入 / {c} 输出")
        bits.append(f"¥{_cost(p, c):.4f}")
    else:
        bits.append("没有 token 消耗")
    bal = _balance_brief()
    if bal:
        bits.append("余额 " + bal)
    return "　".join(bits)

def _log_history(role, text):
    try:
        os.makedirs(AGENT_DIR, exist_ok=True)
        try:
            if os.path.getsize(HIST_FILE) > HIST_MAX_BYTES:
                os.replace(HIST_FILE, HIST_FILE + ".1")
        except Exception:
            pass
        with open(HIST_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "role": role, "text": text}, ensure_ascii=False) + "\n")
    except Exception:
        pass

# ---------- Balance ----------
def _get_balance(force=False):
    if not API_KEY:
        return "no api key"
    now = time.time()
    if not force and _BALANCE_CACHE["text"] and now - _BALANCE_CACHE["ts"] < BALANCE_TTL:
        return _BALANCE_CACHE["text"]
    url = "https://api.deepseek.com/user/balance"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        result = f"查询失败: {e}"
        _BALANCE_CACHE.update(ts=now, text=result)
        return result
    if not data.get("is_available"):
        result = "余额不足"
    else:
        infos = data.get("balance_infos") or []
        if not infos:
            result = "无余额信息"
        else:
            parts = []
            for info in infos:
                cur = info.get("currency", "?")
                total = info.get("total_balance", "?")
                granted = info.get("granted_balance", "0")
                topped = info.get("topped_up_balance", "0")
                parts.append(f"{cur} 总额={total} [赠金={granted}, 充值={topped}]")
            result = " | ".join(parts)
    _BALANCE_CACHE.update(ts=now, text=result)
    return result

# ---------- API ----------
def call_api_stream(messages, with_tools=True):
    tools_to_send = TOOLS if with_tools else []
    api_msgs = _fit_budget(prune(messages))
    if not tools_to_send:
        api_msgs = _strip_reasoning(api_msgs)
    payload = {"model": MODEL, "messages": api_msgs,
               "temperature": TEMPERATURE, "stream": True, "max_tokens": MAX_TOKENS}
    if tools_to_send:
        payload["tools"] = tools_to_send
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json",
               "Accept": "text/event-stream",
               "Authorization": f"Bearer {API_KEY}"}
    url = API_URL

    last_err, resp = None, None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=API_TIMEOUT); break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            last_err = f"HTTP {e.code}: {body[:500]}"
            if e.code in (400, 404) and "model" in body.lower():
                last_err += f" [当前模型名 {MODEL} 可能不被接受，说“模型 deepseek-flash”切回默认]"
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1)); continue
            break
        except Exception as e:
            last_err = str(e)
            if attempt < 2:
                time.sleep(1.0); continue
            break
    if resp is None:
        yield {"_error": last_err or "unknown error"}; return

    content_parts, reasoning_parts, tool_calls = [], [], {}
    got_data, non_data_lines = False, []
    try:
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line: continue
            if not line.startswith("data:"):
                if len(non_data_lines) < 10: non_data_lines.append(line)
                continue
            got_data = True
            chunk_str = line[5:].strip()
            if chunk_str == "[DONE]": break
            try:
                chunk = json.loads(chunk_str)
            except Exception:
                continue
            _accumulate_usage(chunk.get("usage"))
            choices = chunk.get("choices") or []
            if not choices: continue
            delta = choices[0].get("delta") or {}
            if delta.get("reasoning_content"):
                reasoning_parts.append(delta["reasoning_content"])
            if delta.get("content"):
                content_parts.append(delta["content"])
                yield {"_token": delta["content"]}
            for tc in delta.get("tool_calls") or []:
                raw_idx = tc.get("index")
                idx = int(raw_idx) if raw_idx is not None else 0
                slot = tool_calls.setdefault(idx, {"id": "", "type": "function",
                                                   "function": {"name": "", "arguments": ""}})
                if tc.get("id"): slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"): slot["function"]["name"] = fn["name"]   # 名字只出现一次, 赋值而非累加
                if fn.get("arguments"): slot["function"]["arguments"] += fn["arguments"]
    except Exception as e:
        yield {"_error": f"stream read failed: {e}"}; return
    finally:
        try: resp.close()
        except Exception: pass

    if not got_data and non_data_lines:
        text = "\n".join(non_data_lines)
        try:
            obj = json.loads(text)
            err = obj.get("error") if isinstance(obj, dict) else None
            if err:
                msg = err.get("message") if isinstance(err, dict) else str(err)
                yield {"_error": f"backend error: {msg}"}; return
        except Exception:
            pass
        yield {"_error": f"backend returned non-SSE: {text[:300]}"}; return

    msg = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        msg["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls:
        msg["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
    yield {"_message": msg}

def run_task_events(messages, max_rounds=None):
    if max_rounds is None:
        max_rounds = MAX_ROUNDS
    repeat_counts = {}
    for _ in range(max_rounds):
        if STOP_FLAG.is_set():
            yield ("error", {"message": "stopped"}); return
        msg, had_error = None, False
        for item in call_api_stream(messages):
            if STOP_FLAG.is_set():
                yield ("error", {"message": "stopped"}); return
            if "_token" in item:
                yield ("token", {"text": item["_token"]})
            elif "_error" in item:
                had_error = True
                yield ("error", {"message": item["_error"]})
            elif "_message" in item:
                msg = item["_message"]
        if had_error: return
        if msg is None:
            yield ("error", {"message": "empty response"}); return
        content = msg.get("content") or ""
        if not msg.get("tool_calls"):
            out = {"role": "assistant", "content": content}
            if msg.get("reasoning_content"):
                out["reasoning_content"] = msg["reasoning_content"]
            messages.append(out)
            yield ("done", {"content": content}); return
        out = {"role": "assistant", "content": content, "tool_calls": msg["tool_calls"]}
        if msg.get("reasoning_content"):
            out["reasoning_content"] = msg["reasoning_content"]
        messages.append(out)
        turn_chars = 0
        for i, tc in enumerate(msg["tool_calls"]):
            # 部分代理不回 id: 补一个确定的 id, 保证 tool 消息能对上
            tc_id = tc.get("id") or f"call_{int(time.time() * 1000)}_{i}"
            tc["id"] = tc_id
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    args = {}
            except Exception:
                args = {}
            yield ("tool_start", {"name": name, "args": args, "id": tc_id})
            _key = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
            repeat_n = repeat_counts.get(_key, 0) + 1
            repeat_counts[_key] = repeat_n
            res = do(name, args)
            text = res.text
            if turn_chars + len(text) > TURN_TOOL_CHARS:
                room = max(200, TURN_TOOL_CHARS - turn_chars)
                text = _clip(text, room)
            turn_chars += len(text)
            short = text if len(text) <= MAX_TOOL_OUTPUT else text[:MAX_TOOL_OUTPUT] + "\n...(truncated)"
            yield ("tool_done", {"name": name, "result": short, "ok": res.ok, "id": tc_id})
            if repeat_n >= 3:
                text += f"\n[提示] 这条命令用同样的参数已经跑了 {repeat_n} 次，换个更直接的做法。"
            messages.append({"role": "tool", "tool_call_id": tc_id, "content": text})
    # 轮数用完: 不硬停, 先请模型用已经看到的东西把结论说清
    messages.append({"role": "user", "content": (
        f"[系统] 工具调用已经用了 {max_rounds} 轮。不要再调用工具，"
        "直接用已经看到的内容回答；没查完的部分，说清还差什么、下一步该看哪里。")})
    final = ""
    for item in call_api_stream(messages, with_tools=False):
        if STOP_FLAG.is_set():
            break
        if "_token" in item:
            yield ("token", {"text": item["_token"]})
        elif "_message" in item:
            final = (item["_message"].get("content") or "").strip()
        elif "_error" in item:
            break
    if final:
        messages.append({"role": "assistant", "content": final})
        yield ("done", {"content": final}); return
    note = f"工具调用跑满 {max_rounds} 轮，先停在这。要接着查，说“继续”。"
    messages.append({"role": "assistant", "content": note})
    yield ("done", {"content": note})

def run_task(messages, max_rounds=None):
    streamed = False
    md = _MDStream()
    for ev, payload in run_task_events(messages, max_rounds):
        if ev == "tool_start":
            if streamed:
                print(); streamed = False
            a = payload.get("args") or {}
            tag = a.get("path") or a.get("cmd") or a.get("pattern") or a.get("url") or ""
            _log("TOOL", f"-> {payload['name']}" + (f"  {str(tag)[:80]}" if tag else ""))
        elif ev == "token":
            _STATUS["quiet"] = True
            if not streamed:
                ts = time.strftime("%H:%M:%S")
                with PRINT_LOCK:
                    sys.stdout.write(_c(f"[{ts}] ", "gray") + _c("[DeepSeek]", "w_brand", "bold") + " ")
                    sys.stdout.flush()
            md.feed(payload["text"])
            streamed = True
        elif ev == "done":
            if streamed:
                md.flush(); print()
                _STATUS["quiet"] = False
            else:
                _log("DeepSeek", _render_md_py(payload["content"])[:800])
            return payload["content"]
        elif ev == "error":
            if streamed: print()
            _log("ERROR", payload["message"])
            return ""
    return ""

# ---------- Core: handle one message ----------
def handle_message(text):
    if not CHAT_LOCK.acquire(blocking=False):
        return "busy"
    t0 = time.time()
    st = {"in_token": False, "ai_prefix": False, "streamed": False, "md": _MDStream()}

    def term_break():
        if st["in_token"]:
            with PRINT_LOCK:
                sys.stdout.write("\n"); sys.stdout.flush()
            st["in_token"] = False
            st["ai_prefix"] = False
            _STATUS["quiet"] = False
            _STATUS["phase"] = ""

    def log(level, msg):
        _status_clear()
        term_break()
        ts = time.strftime("%H:%M:%S")
        color = _LOG_LEVELS.get(level, "")
        bold = "bold" if level in _LOG_BOLD else ""
        with PRINT_LOCK:
            tag = _c(f"[{level}]", color, bold) if color else f"[{level}]"
            print(_c(f"[{ts}] ", "gray") + tag + " " + msg, flush=True)
        _STATUS["quiet"] = False

    def t_token(t):
        _STATUS["quiet"] = True
        _STATUS["phase"] = "stream"
        # 只有真的吐出可见字符才打前缀: 模型决定直接调工具时首包常常是空白,
        # 以前那样会留下一行 "[DeepSeek]" 然后干等, 看着像它不说话了
        if t.strip() and not st["ai_prefix"]:
            _status_clear()                         # 先把秒表那行抹掉
            ts = time.strftime("%H:%M:%S")
            with PRINT_LOCK:
                sys.stdout.write(_c(f"[{ts}] ", "gray") + _c("[DeepSeek]", "w_brand", "bold") + " ")
                sys.stdout.flush()
            st["ai_prefix"] = True
        if st["ai_prefix"]:
            st["in_token"] = True
        with PRINT_LOCK:
            st["md"].feed(t)
        st["streamed"] = True

    success = False
    try:
        messages = get_main_session()
        if messages and messages[0].get("role") == "system":
            sp = build_system_prompt()
            if messages[0].get("content") != sp:
                messages[0]["content"] = sp
        snapshot = len(messages)
        u0 = (_usage["prompt"], _usage["completion"])
        epoch = SESSION_EPOCH
        messages.append({"role": "user", "content": text})
        _log_history("user", text)

        STOP_FLAG.clear()
        failed = False
        _STATUS["phase"] = "wait"
        ticker = _Ticker().start()
        try:
            for ev, payload in run_task_events(messages):
                if ev == "token":
                    t_token(payload["text"])
                elif ev == "tool_start":
                    _STATUS["phase"] = "wait"       # 下一轮请求又要等模型
                    a = payload.get("args") or {}
                    tag = a.get("path") or a.get("cmd") or a.get("pattern") or a.get("url") or ""
                    log("TOOL", f"-> {payload['name']}" + (f"  {str(tag)[:80]}" if tag else ""))
                elif ev == "tool_done":
                    res = str(payload.get("result", ""))
                    first = res.split("\n", 1)[0][:120]
                    if payload.get("ok"):
                        mark = _c("[OK]", "green", "bold")
                    else:
                        mark = _c("[ERR]", "bred", "bold")
                    log("TOOL", f"{mark} {_c(payload['name'], 'w_white')} "
                                f"{_c(first, 'gray')}")
                elif ev == "done":
                    if not st["streamed"]:
                        content = payload.get("content", "")
                        log("DeepSeek", _render_md_py(content)[:800])
                    else:
                        with PRINT_LOCK:
                            st["md"].flush()
                        term_break()
                        with PRINT_LOCK:
                            sys.stdout.write("\n"); sys.stdout.flush()
                    _log_history("assistant", payload.get("content", ""))
                elif ev == "error":
                    failed = True
                    log("ERROR", payload["message"])
            success = not failed
        except KeyboardInterrupt:
            failed = True
            log("ERROR", "已中断 [Ctrl+C]")
        except Exception as e:
            log("ERROR", f"异常: {e}")
        finally:
            ticker.stop()
            if success and SESSION_EPOCH == epoch:
                save_session(MAIN_SID, messages)
                log("OK", _done_line(time.time() - t0,
                                     _usage["prompt"] - u0[0], _usage["completion"] - u0[1]))
            elif success:
                log("INFO", "会话已在运行中被清空，本轮结果不写回")
            else:
                with SESSIONS_LOCK:
                    try: del messages[snapshot:]
                    except Exception: pass
                log("WARN", "本轮已中止，上下文已回滚，磁盘改动保留")
        return "ok" if success else "error"
    finally:
        term_break()
        CHAT_LOCK.release()

# ---------- CLI ----------
_BAL_PENDING = {"text": None, "shown": False}

def _balance_async():
    """余额查询放后台, 只存结果不打印。后台线程在 input() 打字时写 stdout 会把
    用户已经输入的字符冲掉 (readline 重画提示符, 原文字就没了)"""
    try:
        _BAL_PENDING["text"] = _get_balance()
    except Exception as e:
        _BAL_PENDING["text"] = f"查询失败: {e}"

def _balance_flush():
    """在提示符前补打余额; 只在交互循环静止时调用"""
    txt = _BAL_PENDING.get("text")
    if txt and not _BAL_PENDING["shown"]:
        _BAL_PENDING["shown"] = True
        _log("INFO", f"余额: {txt}")

def _short_dir(path):
    """家目录缩成 ~, 只留最后两级, 太长就截前面"""
    try:
        p = os.path.abspath(path)
        home = os.path.expanduser("~")
        if p == home:
            return "~"
        if p.startswith(home + os.sep):
            p = "~" + p[len(home):]
        parts = p.split(os.sep)
        if len(parts) > 4:
            p = "…" + os.sep + os.sep.join(parts[-2:])
        return p
    except Exception:
        return str(path)

def interactive():
    global MODEL
    disable_flow_control()
    _banner()
    _log("INFO", "用自然语言描述，比如: 帮我优化某个目录下的程序")
    th = threading.Thread(target=_balance_async, daemon=True)
    th.start()
    th.join(1.5)   # 等一小会儿: 余额在提示符前打完, 不跟输入抢同一行
    if IS_TERMUX:
        _log("INFO", "Termux 准备: apt update && apt install python; 访问共享存储前先 termux-setup-storage")
    while True:
        try:
            _balance_flush()      # 后台余额在这里落笔, 输入期间不写 stdout
            _status_clear()
            print(_c("╭─ ", "w_brand_deep") + _c(_short_dir(BASE), "w_gray"))
            user = input(_rl_prompt(_c("╰─", "w_brand_deep") + _c("❯ ", "w_pale", "bold")))
        except (EOFError, KeyboardInterrupt):
            print(); break
        if "\x13" in user:
            STOP_FLAG.set()
            user = user.replace("\x13", "")
            _log("INFO", "现在没有在跑的任务")
        user = user.strip()
        if not user:
            continue

        action, arg = _parse_intent(user)

        if action == "exit":
            break
        if action == "stop":
            STOP_FLAG.set(); _log("OK", "已发送停止信号"); continue
        if action == "help":
            print(_help_text()); continue
        if action == "cwd":
            _log("INFO", f"当前目录: {BASE} [项目记忆: {AGENT_DIR}]"); continue
        if action == "cd":
            cand = _resolve(arg)
            if os.path.isdir(cand):
                _set_base(cand)
                _log("OK", f"工作目录已切换到 {BASE} [项目记忆: {AGENT_DIR}]")
            else:
                _log("ERROR", f"目录不存在: {cand}")
            continue
        if action == "undo":
            _log("OK", _undo()); continue
        if action == "cost":
            _log("INFO", f"调用={_usage['calls']} 输入={_usage['prompt']} 输出={_usage['completion']} 合计={_usage['prompt'] + _usage['completion']}")
            _log("INFO", f"余额: {_get_balance(force=True)}")
            continue
        if action == "balance":
            _log("INFO", f"余额: {_get_balance(force=True)}")
            continue
        if action == "model":
            if not arg:
                _log("WARN", "要换到哪个模型? 比如: 换模型到 deepseek-v4-pro")
                continue
            MODEL = arg
            if _save_config(model=arg):
                _log("OK", f"模型已切换为 {MODEL} [已写入 config.json，下次启动沿用]")
            else:
                _log("WARN", f"模型已切换为 {MODEL} [仅本次有效，config.json 写入失败]")
            continue
        if action == "reset":
            reset_main_session()
            _log("OK", "会话已清空"); continue
        if action == "md":
            print(_render_md_py(arg)); continue
        if action == "file":
            try:
                with open(_resolve(arg), encoding="utf-8", errors="replace") as f:
                    print(_render_md_py(f.read()))
            except Exception as e:
                _log("ERROR", f"读取失败: {e}")
            continue

        # 都不是 → 交给模型
        res = handle_message(user)
        if res == "busy":
            _log("WARN", "上一轮还在跑，等它结束或按 Ctrl+C 叫停")

# ---------- Entry ----------
NEED_PAUSE = False

def _install_sigint():
    def _handler(signum, frame):
        # 只做最轻的事: 置停止位, 抹掉秒表那一行, 然后抛 KeyboardInterrupt
        # 不能碰 PRINT_LOCK —— 信号在主线程里跑, 主线程正持锁时会把自己锁死
        STOP_FLAG.set()
        try:
            if _STATUS.get("on"):
                os.write(1, b"\r\033[K")
                _STATUS["on"] = False
        except Exception:
            pass
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGINT, _handler)
    except Exception:
        pass

def main():
    """返回进程退出码: 0 成功 / 1 失败或未执行 / 130 用户中断"""
    global NEED_PAUSE, API_KEY
    # 没有选项: 命令后面写什么都原样当任务交给模型, 由它判断你想干什么
    task = " ".join(sys.argv[1:]).strip()
    os.makedirs(AGENT_DIR, exist_ok=True)
    write_pid()
    apply_config()
    _install_sigint()

    API_KEY = load_api_key()
    if not API_KEY:
        _log("ERROR", "未提供 API Key")
        _log("INFO", "设置 DEEPSEEK_API_KEY，或在脚本目录创建 key.txt [权限 600]")
        NEED_PAUSE = True
        return 1

    if task:
        NEED_PAUSE = True
        _banner()
        _log("USER", task)
        t0 = time.time()
        messages = [{"role": "system", "content": build_system_prompt()},
                    {"role": "user", "content": task}]
        u0 = (_usage["prompt"], _usage["completion"])
        ticker = _Ticker().start()
        out = run_task(messages)
        ticker.stop()
        p, c = _usage["prompt"] - u0[0], _usage["completion"] - u0[1]
        if not out:
            _log("ERROR", _done_line(time.time() - t0, p, c, ok=False))
            return 1
        _log("OK", _done_line(time.time() - t0, p, c))
        return 0
    NEED_PAUSE = True
    interactive()
    return 0

if __name__ == "__main__":
    code = 0
    try:
        code = main() or 0
    except KeyboardInterrupt:
        print()
        code = 130
    except SystemExit as e:
        code = int(e.code or 0)
    except Exception as e:
        _log("ERROR", f"致命错误: {type(e).__name__}: {e}")
        NEED_PAUSE = True
        code = 1
    finally:
        if NEED_PAUSE and IS_WIN:
            try:
                input("\n按回车退出...")
            except Exception:
                pass
    sys.exit(code)
