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
import os, sys, json, re, time, shutil, difflib, socket, ipaddress, unicodedata, signal, hashlib, shlex, codecs, fnmatch
import threading, subprocess, platform, atexit, contextlib, tempfile, math
import urllib.request, urllib.error
from collections import OrderedDict
from urllib.parse import urlparse

# ---------- Platform / terminal ----------
PLAT = platform.system()
IS_WIN = PLAT == "Windows"
IS_TERMUX = (
    os.environ.get("TERMUX_VERSION")
    or "com.termux" in os.environ.get("PREFIX", "")
    or os.path.exists("/data/data/com.termux/files/usr")
)
if IS_WIN:
    os.environ.setdefault("PYTHONLEGACYWINDOWSSTDIO", "0")

def _stream_is_tty(stream):
    try:
        return bool(stream is not None and stream.isatty())
    except Exception:
        return False

_TTY_OUT = _stream_is_tty(sys.stdout)
_CONSOLE_CP_RESTORE = []

def _use_utf8_console_codepage():
    """交互式 Windows 控制台统一切到 UTF-8；退出时恢复原代码页。"""
    if not (IS_WIN and _TTY_OUT):
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        old_out = int(k.GetConsoleOutputCP())
        old_in = int(k.GetConsoleCP())
        if old_out and old_out != 65001 and k.SetConsoleOutputCP(65001):
            _CONSOLE_CP_RESTORE.append((False, old_out))
        if old_in and old_in != 65001 and k.SetConsoleCP(65001):
            _CONSOLE_CP_RESTORE.append((True, old_in))
    except Exception:
        pass

def _restore_console_codepage():
    if not _CONSOLE_CP_RESTORE:
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        for is_input, old in reversed(_CONSOLE_CP_RESTORE):
            try:
                if is_input:
                    k.SetConsoleCP(old)
                else:
                    k.SetConsoleOutputCP(old)
            except Exception:
                pass
    except Exception:
        pass
    _CONSOLE_CP_RESTORE.clear()

_use_utf8_console_codepage()
atexit.register(_restore_console_codepage)

# ---------- UTF-8 ----------
# AGENT_ENCODING 用于旧式管道/重定向（例如 Windows PowerShell 5.1 里设成 gbk）。
# 未指定时输出用 UTF-8，stdin 保留运行环境本来的编码，避免管道中文输入被错解。
os.environ.setdefault("PYTHONUTF8", "1")
if not (os.environ.get("AGENT_ENCODING") or "").strip():
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUNBUFFERED", "1")
_REQUESTED_ENCODING = (os.environ.get("AGENT_ENCODING") or "").strip()
_STDIO_ENCODING = _REQUESTED_ENCODING or "utf-8"
try:
    codecs.lookup(_STDIO_ENCODING)
except LookupError:
    _STDIO_ENCODING = "utf-8"
try:
    sys.stdout.reconfigure(encoding=_STDIO_ENCODING, errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding=_STDIO_ENCODING, errors="replace", line_buffering=True)
    if _REQUESTED_ENCODING:
        sys.stdin.reconfigure(encoding=_STDIO_ENCODING, errors="replace")
    else:
        sys.stdin.reconfigure(errors="replace")
except Exception:
    pass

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
# agent2 单文件形态：程序目录里有 web.py 才启用 Web 工作台，没有就纯终端
WEB_MODULE_FILE = os.path.join(_EXE_DIR, "web.py")

def _web_available():
    return os.path.isfile(WEB_MODULE_FILE)

# 用户级记忆: 永远跟着程序自己走，跨项目共享
USER_HOME = os.path.join(_EXE_DIR, ".agent_user")
USER_MEM_FILE = os.path.join(USER_HOME, "memory.json")
USER_SUM_FILE = os.path.join(USER_HOME, "summary.md")

_SENSITIVE_FILES = {os.path.abspath(KEY_FILE)}
# shell 命令里出现这些文件名 = 试图把凭据读走/外发 [只拦独立文件名, .env.example 之类不受影响]
_SECRET_HINTS = (
    ".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".netrc", ".npmrc",
    ".pypirc", ".git-credentials", "credentials.json", "secrets.json",
)
# 示例文件不含真实凭据，允许正常读取和编辑
_SECRET_ALLOW = {".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults"}

def _is_secret_basename(name):
    """按文件名判断是否属于凭据；对文件工具和 shell 使用同一套规则。"""
    low = str(name or "").lower()
    if low in _SECRET_ALLOW:
        return False
    if low == "key.txt" or low in _SECRET_HINTS:
        return True
    if low.startswith(".env."):
        return True
    return False

try:
    BASE = os.getcwd()
except Exception:
    BASE = _EXE_DIR

_PATH_FILES = {
    "AGENT_DIR": "", "MEM_FILE": "memory.json", "SUMMARY_FILE": "summary.md",
    "TASKS_FILE": "tasks.json", "SESS_DIR": "sessions", "BACKUP_DIR": "backups",
    "BACKUP_INDEX": "backups/index.json", "HIST_FILE": "history.jsonl",
    "PID_FILE": "agent.pid", "CONFIG_FILE": "config.json",
}

def _path_map(base):
    """[base 下的 .agent 路径表] import 与 _set_base 共用同一份定义"""
    d = os.path.join(base, ".agent")
    return {k: os.path.join(d, *v.split("/")) if v else d for k, v in _PATH_FILES.items()}

globals().update(_path_map(BASE))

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
    global BASE
    if move_pid:
        _pid_hook("clear_pid")
    BASE = os.path.abspath(new_dir)
    globals().update(_path_map(BASE))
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
def _env_number(name, default, cast=float, minimum=None, maximum=None):
    """读取数值环境变量。写错时回退默认值，而不是在 import 阶段直接崩溃。"""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = cast(str(raw).strip())
        if isinstance(value, float) and not math.isfinite(value):
            return default
        if minimum is not None and value < minimum:
            return default
        if maximum is not None and value > maximum:
            return default
        return value
    except (TypeError, ValueError, OverflowError):
        return default

API_URL = os.environ.get("DEEPSEEK_API_URL", "").strip() or "https://api.deepseek.com/chat/completions"
# 价格 [元 / 百万 tokens], 用于任务结束后估算本次花费; 可按你的账单改
PRICE_IN = _env_number("AGENT_PRICE_IN", 2.0, float, 0.0)
PRICE_OUT = _env_number("AGENT_PRICE_OUT", 8.0, float, 0.0)
MODEL = os.environ.get("DEEPSEEK_MODEL", "").strip() or "deepseek-flash"
TEMPERATURE = _env_number("DEEPSEEK_TEMPERATURE", 0.2, float, 0.0, 2.0)
API_TIMEOUT = _env_number("DEEPSEEK_TIMEOUT", 120, int, 1)
SHELL_TIMEOUT = _env_number("AGENT_SHELL_TIMEOUT", 120, int, 1)
MAX_ROUNDS = _env_number("AGENT_MAX_ROUNDS", 0, int, 0)   # 0 = 不限制工具轮数; 设 >0 才按轮数截断
MAX_TOKENS = 4096          # 单次回复 token 上限：固定值，不做成环境变量或设置项
SUBAGENT_ROUNDS = _env_number("AGENT_SUBAGENT_ROUNDS", 24, int, 1, 64)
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
CTX_CHAR_BUDGET = _env_number("AGENT_CTX_BUDGET", 90000, int, 4000)
TURN_TOOL_CHARS = _env_number("AGENT_TURN_TOOL_CHARS", 24000, int, 1000)
ENABLE_SHELL = os.environ.get("AGENT_SHELL", "1") != "0"
SOUND = os.environ.get("AGENT_SOUND", "1") != "0"      # 任务结束 / 等确认时响铃
CONFIRM = os.environ.get("AGENT_CONFIRM", "1") != "0"
SSRF_ALLOW_PRIVATE = os.environ.get("AGENT_SSRF_ALLOW", "0") == "1"
READ_CACHE_ENABLED = os.environ.get("AGENT_READ_CACHE", "1") != "0"
MAX_HISTORY_STORE_MSGS = 120
MAX_HISTORY_STORE_CHARS = 320000
MAX_SKILL_READ = 18000
MAX_INSTRUCTIONS_CHARS = 12000
JOB_OUTPUT_KEEP = 24000
JOB_WAIT_MAX = 30
JOB_KEEP = 24
_TERM_NAME = (os.environ.get("TERM") or "").strip().lower()
_AGENT_COLOR_FORCE = os.environ.get("AGENT_COLOR", "").strip().lower() in ("1", "true", "yes", "on")
NO_COLOR = os.environ.get("NO_COLOR") is not None

def _detect_unicode_ui(tty=None, encoding=None, term=None, is_win=None, env=None):
    """只在确定支持 Unicode 字形且宽度可靠的终端启用盲文/制表符装饰。"""
    env = os.environ if env is None else env
    tty = _TTY_OUT if tty is None else bool(tty)
    encoding = (getattr(sys.stdout, "encoding", "") or "") if encoding is None else encoding
    term = _TERM_NAME if term is None else str(term).strip().lower()
    is_win = IS_WIN if is_win is None else bool(is_win)
    opt = (env.get("AGENT_GLYPHS") or "").strip().lower()
    if opt in ("ascii", "plain", "safe", "0", "false"):
        return False
    if opt in ("unicode", "full", "1", "true"):
        return True
    if (env.get("AGENT_ASCII") or "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    if not tty:
        return False
    enc = str(encoding or "").lower().replace("_", "-")
    if "utf" not in enc:
        return False
    if term in ("dumb", "linux", "cons25", "vt100", "vt220"):
        return False
    if is_win:
        if any(env.get(k) for k in (
                "WT_SESSION", "WT_PROFILE_ID", "WEZTERM_EXECUTABLE", "TERM_PROGRAM", "ANSICON")):
            return True
        if (env.get("ConEmuANSI") or "").upper() == "ON":
            return True
        return "xterm" in term or "256color" in term
    return True

UNICODE_UI = _detect_unicode_ui()
PLAIN_UI = not UNICODE_UI
# ANSI_OK 管光标控制/状态行，NO_COLOR 只管颜色；旧控制台即使不能开 VT 也不会漏出 ESC 序列
ANSI_OK = False

_CONFIG_BASE = {
    "MODEL": MODEL, "TEMPERATURE": TEMPERATURE, "API_URL": API_URL,
    "PRICE_IN": PRICE_IN, "PRICE_OUT": PRICE_OUT, "MAX_ROUNDS": MAX_ROUNDS,
}
API_KEY = ""
_usage = {"prompt": 0, "completion": 0, "calls": 0}
# 本次任务运行中的实时输出用量: 每收到一段流式增量就累加, 状态行与 Web 都读它
_LIVE = {"tokens": 0.0, "t0": 0.0}

def _approx_tokens(text):
    """粗估 token 数: 中日韩字符约 1 token/字, 其余约 4 字符/token"""
    if not text:
        return 0.0
    wide = 0
    for ch in text:
        o = ord(ch)
        if 0x3040 <= o <= 0x30ff or 0x3400 <= o <= 0x9fff or 0xac00 <= o <= 0xd7af:
            wide += 1
    return wide + (len(text) - wide) / 4.0

def _live_reset():
    _LIVE["tokens"] = 0.0
    _LIVE["t0"] = 0.0

def _live_add(text):
    if not text:
        return
    _LIVE["tokens"] += _approx_tokens(text)
    if not _LIVE["t0"]:
        _LIVE["t0"] = time.time()

def _live_rate(now=None):
    """实时输出速率 [token/s]; 还没开始吐字时返回 0"""
    if not _LIVE["t0"] or _LIVE["tokens"] <= 0:
        return 0.0
    el = max(0.2, (now or time.time()) - _LIVE["t0"])
    return _LIVE["tokens"] / el

def _fmt_tokens(n):
    n = float(n)
    if n >= 1000000:
        return f"{n / 1000000:.1f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(int(n))
# Web 服务按运行设置这两个钩子；终端模式保持 None，行为不变。
_TOOL_GUARD = None       # (name, args) -> None 放行 / str 拒绝原因
_APPROVAL_HOOK = None    # (kind, detail) -> bool 是否允许
MAIN_SID = "main"
CHAT_LOCK = threading.Lock()
STOP_FLAG = threading.Event()
# Web 并发运行时每个线程独占的上下文(stop/usage/钩子)；终端模式不设置，回落到全局
_RUN_CTX = threading.local()


def _run_ctx():
    """当前线程的运行上下文 [stop, usage, guard, approval]"""
    ctx = getattr(_RUN_CTX, "ctx", None)
    if ctx is None:
        ctx = {"stop": None, "usage": None, "guard": None, "approval": None}
        _RUN_CTX.ctx = ctx
    return ctx


def _stopped():
    ev = _run_ctx().get("stop")
    return ev.is_set() if ev is not None else STOP_FLAG.is_set()


_OPEN_IO = []                        # [(stop_event, response)] 正在读的流
_OPEN_IO_LOCK = threading.Lock()


def _track_io(resp):
    """把当前响应挂到本线程的停止信号上, 停止时才有办法打断阻塞读"""
    with _OPEN_IO_LOCK:
        _OPEN_IO.append((_run_ctx().get("stop"), resp))


def _untrack_io(resp):
    with _OPEN_IO_LOCK:
        for i, (_ev, r) in enumerate(_OPEN_IO):
            if r is resp:
                del _OPEN_IO[i]
                break


def abort_stopped_io():
    """停止信号已置位、流还在阻塞读: 掐掉那条连接。

    只置 Event 是没用的 —— readline 卡在等待下一个字节时不会回头看 Event,
    实测要等到 API_TIMEOUT(120s) 才醒, 用户看到的就是"点了中止没反应"。
    """
    with _OPEN_IO_LOCK:
        pairs = list(_OPEN_IO)
    n = 0
    for ev, resp in pairs:
        if ev is None or not ev.is_set():
            continue
        try:
            sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            resp.close()
        except Exception:
            pass
        n += 1
    return n


def _guard_hook():
    g = _run_ctx().get("guard")
    return g if g is not None else _TOOL_GUARD


def _approval_hook():
    h = _run_ctx().get("approval")
    return h if h is not None else _APPROVAL_HOOK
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
    r"\b(?:Stop-Computer|Restart-Computer|Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition)\b",
    r"\bSet-ExecutionPolicy\b[^\n]*\b(?:Unrestricted|Bypass)\b",
    r"\|\s*(?:sudo\s+)?(?:powershell|pwsh|iex|Invoke-Expression)\b",
    r"\b(?:Invoke-Expression|iex)\s*\(",
    r"\b(?:fdisk|parted|wipefs|sfdisk)\b",
    r"\brm\s+[^\n]*--no-preserve-root\b",
    r"\bgit\s+clean\b[^\n]*(?:-[a-zA-Z]*f[a-zA-Z]*|--force)\b",
]

# rm 目标解析: 命中 工作目录 / 其祖先 / 家目录 / 根 一律拦
_RM_RE = re.compile(r"\b(?:rm|ri|remove-item)\s+((?:-[a-zA-Z]+\s+)*)([^\s;|&<>]+)", re.I)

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
    w_brand="\033[38;2;83;145;254m", w_brand_soft="\033[38;2;124;176;255m",
    w_brand_deep="\033[38;2;32;84;160m", w_white_pure="\033[38;2;255;255;255m",
)

def _enable_windows_ansi():
    """打开 Windows 控制台的 VT 处理；必须确认 stdout 真正设置成功。"""
    if not IS_WIN:
        return True
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetConsoleMode.restype = wintypes.BOOL
        stdout_ok = False
        for handle_id in (-11, -12):
            h = kernel32.GetStdHandle(handle_id)
            mode = wintypes.DWORD(0)
            if not h or not kernel32.GetConsoleMode(h, ctypes.byref(mode)):
                continue
            if mode.value & 0x0004:
                ok = True
            else:
                ok = bool(kernel32.SetConsoleMode(h, mode.value | 0x0004))
            if handle_id == -11:
                stdout_ok = ok
        return stdout_ok
    except Exception:
        return False

if IS_WIN:
    ANSI_OK = _enable_windows_ansi() if _TTY_OUT else False
else:
    ANSI_OK = _TTY_OUT and _TERM_NAME != "dumb"
if not _AGENT_COLOR_FORCE and (not _TTY_OUT or not ANSI_OK):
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
    if not ANSI_OK or _STATUS["hold"]:
        return          # 正在等用户回答, 别盖住问题行
    with PRINT_LOCK:
        if _STATUS["on"]:
            sys.stdout.write("\r\033[K")
        sys.stdout.write("\r" + text)
        sys.stdout.flush()
        _STATUS["on"] = True

def _status_clear():
    if not ANSI_OK:
        _STATUS["on"] = False
        return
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
                bar = "|" if PLAIN_UI else "│"
                body = _hms(el) + " 已用"
                if _LIVE["tokens"] > 0:
                    approx = "~" if PLAIN_UI else "≈"
                    body += (f"  {approx}{_fmt_tokens(_LIVE['tokens'])} token"
                             f"  {_live_rate():.1f} tok/s")
                if _STATUS["phase"] == "wait":
                    if el >= 30:
                        body += "  还在等模型 [Ctrl+C]"
                    elif el >= 5:
                        body += "  等模型开口"
                _status_draw(_c("  " + bar + " ", "w_brand_deep") + _c(body, "w_gray"))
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

_LOG_TAG_W = 6          # 标签固定宽度, 让消息正文左边对齐成一条直线

def _log(level, msg):
    _status_clear()
    ts = time.strftime("%H:%M:%S")
    color = _LOG_LEVELS.get(level, "")
    with PRINT_LOCK:
        if NO_COLOR:
            print(f"[{ts}] [{level}] {msg}", flush=True)
        else:
            bold = "bold" if level in _LOG_BOLD else ""
            tag = _c(f" {level:<{_LOG_TAG_W}}", color, bold) if color else f" {level:<{_LOG_TAG_W}}"
            print(_c(ts, "gray") + " " + _c("│", "w_brand_deep") + tag + " " + msg, flush=True)
    _STATUS["quiet"] = False

def _ai_prefix_line():
    """模型回答的前缀, 时间 / 竖线 / 标签三列与 _log 严格对齐"""
    ts = time.strftime("%H:%M:%S")
    if NO_COLOR:
        return f"[{ts}] [AI] "
    return (_c(ts, "gray") + " " + _c("│", "w_brand_deep")
            + _c(f" {'AI':<{_LOG_TAG_W}}", "w_brand", "bold") + " ")

def _arrow():
    """工具行的引导箭头: 旧式控制台退回 ASCII"""
    if PLAIN_UI:
        return "-> "
    return _c("→ ", "w_brand_soft")

# ---------- 自然语言意图识别 ----------
# 返回 [action, arg] 或 [None, None]
# action: exit / stop / help / cwd / cd / undo / cost / balance / reset / model / md / file / export
_SLASH_CMDS = {
    "/exit": "exit", "/quit": "exit", "/stop": "stop", "/help": "help", "/?": "help",
    "/undo": "undo", "/cost": "cost", "/reset": "reset",
    "/model": "model", "/md": "md", "/file": "file", "/export": "export",
    "/import": "import",
}
_SLASH_ARG_CMDS = ("/model", "/md", "/file", "/export", "/import")

_INTENT_WORDS = (
    ("exit", ("exit", "quit", "bye", "q")),
    ("stop", ("stop", "abort", "cancel", "halt")),
    ("help", ("help", "?", "h")),
    ("cwd", ("pwd", "cwd")),
    ("balance", ("balance",)),
    ("cost", ("cost", "usage")),
    ("undo", ("undo",)),
    ("reset", ("reset", "clear")),
    ("export", ("export",)),
    ("import", ("import",)),
)

_INTENT_PATTERNS = (
    ("exit", r"^(要?退出|退出程序|关闭程序|结束程序|关掉|拜拜了?|再见|结束|走了|拜拜)$"),
    ("stop", r"^(停止|停下|别做了?|停一下|中断|算了别做了?|停手|别跑了?|停|暂停)$"),
    ("help", r"^(帮助|怎么用|有什么功能|能做什么|介绍一下?|用法|说明|功能)$"),
    ("cwd", r"^(当前目录|现在目录|我在哪|我在哪里|现在在哪|工作目录|目录|当前路径|现在路径)$"),
    # 切目录: 整句只认一个路径 token，避免把后面的中文一起吃进来
    ("cd", r"^(?:切换到?|切到?|进入|去|到|改成|改到|转到|换到|换目录到|chdir)\s+(\S+?)"
           r"(?:\s*(?:看看|看一看|看一下|瞅瞅|那边|这边|吧|呗|下))?\s*$"),
    ("balance", r"^(余额|账户余额|还有多少钱|还有多少|账上还有多少|账户还有多少|查看余额|看看余额)$"),
    ("cost", r"^(用量|成本|花了多少|token用量|用量统计|查看用量|看看用量|用量多少)$"),
    ("export", r"^(导出记忆|记忆导出|导出记忆到文件|备份记忆|记忆备份)$"),
    ("import", r"^(?:导入记忆|记忆导入|恢复记忆|记忆恢复)(?:\s+(.+))?$"),
    ("undo", r"^(撤销|回滚|撤回|上一步|撤销上一步|撤回上一步|撤销刚才|回滚刚才)$"),
    ("reset", r"^(清空|重置|清空会话|清空上下文|重来|重新开始|开新话题|换个话题|新话题)$"),
    # 换模型 [只认显式的换模型说法，不再吞掉以“用/改成”开头的任务]
    ("model", r"^(?:切换模型到?|换(?:个)?模型(?:到|为|成)?|模型切换(?:到|为)?|模型换成?)\s+(.+)$"),
    ("model", r"^(?:换个?模型|换模型|换一?个模型)$"),
)

def _parse_intent(raw):
    """斜杠命令 / 短自然语言 → (意图, 参数)。长句直接交给模型。"""
    t = raw.strip()
    if not t:
        return (None, None)
    if t.startswith("/"):
        head = t.split(None, 1)
        cmd = head[0].lower()
        arg = head[1].strip() if len(head) > 1 else ""
        if cmd == "/cd":
            return ("cd", arg) if arg else ("cwd", "")
        act = _SLASH_CMDS.get(cmd)
        if not act:
            return (None, None)
        return (act, arg if cmd in _SLASH_ARG_CMDS else "")
    if len(t) > 30:
        return (None, None)
    low = t.lower()
    for intent, words in _INTENT_WORDS:
        if low in words:
            return (intent, "")
    for intent, pat in _INTENT_PATTERNS:
        m = re.match(pat, t, re.I)
        if not m:
            continue
        if intent == "cd":
            arg = m.group(1).strip('"\'')
            looks_like_path = ("/" in arg or "\\" in arg or ":" in arg
                               or arg.startswith("~") or arg.startswith(".")
                               or bool(re.match(r"^[A-Za-z]:", arg)))
            if looks_like_path and "://" not in arg and len(arg) <= 300:
                return ("cd", arg)
            continue
        if intent == "import" and m.groups():
            arg = (m.group(1) or "").strip().strip('"\'')
            return ("import", arg[:300])
        if intent == "model" and m.groups():
            arg = m.group(1).strip().strip('"\'')
            if arg and len(arg) <= 64:
                return ("model", arg)
            continue
        return (intent, "")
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

    has_web = _web_available()
    lines = [_c(AGENT_NAME, W) + "   " + _c("Web + 终端编程助手" if has_web else "单文件终端智能体", D), ""]
    lines += [_c("用法", W), "  python3 agent.py", ""]
    if has_web:
        lines += [_c("启动", W),
                  "  " + _c("python3 agent.py", B) + "                 终端交互 + Web 工作台一起启动",
                  "  " + _c("python3 agent.py --cli", B) + "           只开终端交互",
                  "  " + _c("python3 agent.py --port 9000", B) + "         只开 Web 工作台",
                  "  " + _c("python3 agent.py 帮我优化 utils.py", B) + "   交代一件事，办完就走", ""]
    else:
        lines += [_c("启动", W),
                  "  " + _c("python3 agent.py", B) + "                 直接开始对话",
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
        ("/export [md|json] [project|user]", "导出两层记忆与摘要到工作目录"),
        ("/import <文件> [scope] [replace]", "导入导出的 MD/JSON 记忆 [默认合并]"),
    ]) + [""]
    lines += [_c("扩展", W),
              "  " + _c("AGENTS.md", B) + "   放在工作目录或上级目录，自动作为项目指令",
              "  " + _c(".agent/skills/<名称>/SKILL.md", B) + "   项目技能；用户级放在程序目录 .agent_user/skills/",
              "  " + _c("subagent", B) + "   把独立的只读调查交给隔离子代理，不污染当前上下文",
              "  " + _c("后台任务", B) + "   模型用 shell(background=true) 启动，再用 job_output/job_kill 管理",
              ""]
    lines += [_c("任何输入都会当作任务交给模型", D)]
    return "\n".join(lines)

# ---------- Banner [sqlmap 风格 / 蓝白调 / 提示符图标] ----------
AGENT_VERSION = "1.6.0"
REPO_URL = "https://github.com/whoishow/agent"
WEB_UI_URL = ""                  # 终端与 Web 一起启动时填上地址, 横幅和提示符显示
# 横幅图标: 一只蓝鲸 (DeepSeek 蓝), 三档大小, 按终端宽度挑最大的一档合身的
# (27 列最舒展, 16 列是底线; 再窄就不画鲸了)
_WHALE_TIERS = [
    [                               # 27 列
        "            .",
        '           ":"',
        '         ___:____     |"\\/"|',
        "       ,'        `.    \\  /",
        "       |  O        \\___/  |",
        "     ~^~^~^~^~^~^~^~^~^~^~^~",
    ],
    [                               # 22 列
        "         .",
        '        ":"',
        '      ___:___   |"\\/"|',
        "    ,'       `.   \\  /",
        "    |  O      \\___/ |",
        "   ~^~^~^~^~^~^~^~^~^~",
    ],
    [                               # 16 列
        "      .",
        '     ":"',
        '   __:_  |"\\/"|',
        "  ,'    `.  \\ /",
        "  | O    \\_/ |",
        "  ~^~^~^~^~^~^",
    ],
]


# 横幅只留鱼和右侧信息, 不做艺术字了; 版本号沿用 sqlmap 那种小签
_VERSION_CHIP = "{%s#stable}" % AGENT_VERSION

# Web 首屏与终端欢迎共用这一份内容（测试会校验两边保持一致）
AGENT_NAME = "DeepSeek Agent"
AGENT_TAGLINE = "一个用 Python 写的 DeepSeek 代码编辑助手"
WELCOME_FEATURES = (
    "按需读文件，精准修改并自动备份",
    "后台任务与只读子代理分头调查",
    "读取 AGENTS.md 指令与可加载技能",
    "记住你的偏好和项目约定",
)
WELCOME_SUGGESTIONS = (
    ("快速了解这个项目", "先了解这个项目：阅读关键文件，总结结构、入口和运行方式。"),
    ("排查潜在问题与失败测试", "检查当前项目，找出可能导致 bug 或测试失败的问题，并给出修复建议。"),
    ("分析项目并规划改进", "阅读当前项目的 AGENTS.md 和目录结构，说明下一步可以做的改进。"),
    ("运行测试并分析结果", "运行这个项目现有的测试，如果失败请分析原因并提出修复方案。"),
)


def _welcome_expand(text):
    """终端输入 1-4 时，展开成与 Web 首屏相同的建议任务。"""
    t = text.strip()
    if t.isdigit() and 1 <= int(t) <= len(WELCOME_SUGGESTIONS):
        return WELCOME_SUGGESTIONS[int(t) - 1][1]
    return text


_WHALE_BODY = "w_brand"        # 鲸身: #5391fe
_WHALE_SOFT = "w_brand_soft"   # 喷水与浪花: 更亮的 #8ab4ff

def _whale_line(line, last=False):
    """给蓝鲸的一行上色。

    鲸身用主蓝; 头顶的喷水(首行)和脚下的浪花(末行)用亮蓝 ——
    只有两段纯色, 不做逐行渐变(渐变在 24 位色终端上看着脏)。
    """
    if not line.strip():
        return line
    return _c(line, _WHALE_SOFT if last else _WHALE_BODY)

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

def _cwd_fit(max_w=0):
    """头部那行当前目录: 放得下给全路径, 放不下退到 ~ 缩写, 再不行就只留尾巴."""
    cands = [BASE, _short_dir(BASE)]
    tail = os.path.join("…", os.path.basename(BASE))
    cands.append(tail)
    if not max_w:
        return cands[0]
    for c in cands:
        if _disp_width(c) <= max_w:
            return c
    return tail

def _banner_side(max_w=0, full=True):
    """右侧信息栏: 名称、版本、它是什么、当前模型、能做什么、仓库

    max_w > 0 时按这个宽度折行, 窄了就只留最关键的四行 —— 宁可少说两句,
    也不整块掉到艺术字下面去.
    """
    if max_w and max_w < 34:
        full = False
    # 头部三行: 名称版本 / 模型与计费 / 当前目录 (✻ 用品牌蓝, 其余纯白)
    head = "\033[38;2;83;145;254m✻\033[38;2;255;255;255m %s v%s" % (AGENT_NAME, AGENT_VERSION)
    items = [
        (head, "w_white_pure", True),
        (f"{MODEL} | API 按量计费" if MODEL else "API 按量计费", "w_ice", False),
        (_cwd_fit(max_w), "w_pale", False),
        ("", "", False),
        (AGENT_TAGLINE, "w_pale", False),
    ]
    if WEB_UI_URL:
        items += [("", "", False), (f"Web {WEB_UI_URL}", "w_ice", False)]
    if full:
        items.append(("", "", False))
        items += [(f"{i}. {feat}", "w_ice", False)
                  for i, feat in enumerate(WELCOME_FEATURES, 1)]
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

def _banner_plain(tw):
    """旧式控制台/日志的降级横幅：只用 ASCII 边框与正常中文，不依赖特殊字体。"""
    width = max(12, min(tw - 2, 64))
    print()
    print(_c("-" * width, "w_brand_deep"))
    print(_c(f"DeepSeek Agent {AGENT_VERSION}", "w_brand", "bold"))
    print(_c(AGENT_TAGLINE, "w_gray"))
    print()
    print(_c("模型: ", "w_ice") + MODEL)
    for feat in WELCOME_FEATURES:
        print("- " + feat)
    print(_c("仓库: ", "w_ice") + REPO_URL.replace("https://", ""))
    print(_c("-" * width, "w_brand_deep"))
    print()

def _banner_info():
    if not ENABLE_SHELL:
        _log("WARN", "shell 已关闭 [AGENT_SHELL=0]")
    plat = PLAT + (" / Termux" if IS_TERMUX else "")
    print(_c(f"  {plat} | Python {platform.python_version()} | 记忆 {_short_dir(AGENT_DIR)}", "gray"))
    print(_c("  “帮助”看用法，“退出”结束", "gray"))
    print()

def _banner():
    global _BANNER_PRINTED
    if _BANNER_PRINTED:
        return
    _BANNER_PRINTED = True
    tw = _term_width()
    if PLAIN_UI:
        _banner_plain(tw)
        _banner_info()
        return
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
    last_i = len(art) - 1                            # 末行带下划线, 单独上色
    left = [_whale_line(art[i], i == last_i) for i in range(len(art))]
    print()
    if side_by_side:
        top = max(0, (len(left) - len(side)) // 2)   # 右栏对着图标垂直居中
        for i in range(max(len(left), top + len(side))):
            txt = left[i] if i < len(left) else ""
            right = ""
            if 0 <= i - top < len(side):
                stxt, scol, sbold = side[i - top]
                if stxt:
                    right = _c(stxt, scol, "bold") if sbold else _c(stxt, scol)
            pad = " " * max(1, art_w - _disp_width(txt) + 4)
            print(txt + pad + right)
    else:
        lead = " " * max(0, (tw - art_w) // 2)       # 上下排时鱼也居中
        for txt in left:
            print(lead + txt)
        print()
        for txt, col, bold in side:
            if txt:
                print("  " + (_c(txt, col, "bold") if bold else _c(txt, col)))
    print()
    _banner_info()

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
    width = min(max((_disp_width(l) for l in lines), default=10) + 2, max(12, _term_width()))
    label = f" {lang} " if lang else " code "
    if PLAIN_UI:
        bar = _c("|", "gray")
        out = [_c("+", "gray") + _c(label, "cyan")
               + _c("-" * max(1, width - _disp_width(label)) + "+", "gray")]
        for l in body.split("\n"):
            plain = re.sub(r"\033\[[0-9;]*m", "", l)
            out.append(bar + " " + l + " " * max(0, width - _disp_width(plain) - 1) + bar)
        out.append(_c("+" + "-" * (width + 1) + "+", "gray"))
        return "\n".join(out)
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
            out.append(_c(("-" if PLAIN_UI else "─") * min(_term_width(), 60), "gray")); i += 1; continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            lv, title = len(m.group(1)), _inline(m.group(2).strip())
            if lv == 1:
                out.append(""); out.append(_c(" " + title + " ", "cyan"))
                out.append(_c(("=" if PLAIN_UI else "━") * min(_disp_width(re.sub(r"\033\[[0-9;]*m", "", title)) + 2, _term_width()), "cyan"))
            elif lv == 2:
                out.append(""); out.append(_c("## " if PLAIN_UI else "▌ ", "cyan") + _c(title, "cyan"))
            else:
                out.append(_c("  " + "#" * lv + " ", "gray") + _c(title, "gray"))
            i += 1; continue
        if re.match(r"^\s*>", line):
            buf = []
            while i < n and re.match(r"^\s*>", lines[i]):
                buf.append(re.sub(r"^\s*>\s?", "", lines[i])); i += 1
            for b in "\n".join(buf).split("\n"):
                out.append(_c("  | " if PLAIN_UI else "  ▕ ", "magenta") + _c(_inline(b), "italic"))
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
        return _c("> " if PLAIN_UI else "▕ ", "gray")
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
            for part in _wrap_ansi(_c(("  | " if PLAIN_UI else "  │ ") + line, "w_gray"), width - 4):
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

def _atomic_write_bytes(path, data):
    """同目录唯一临时文件 + fsync + 原子替换；保留已有文件的权限位。

    文本模式写文件在 Windows 上会把 \\n 偷偷改成 \\r\\n，也会在 Unix 与 Windows
    之间改掉换行风格或丢失 BOM。所有落盘统一走字节写，换行由调用方显式决定。
    """
    target = os.path.realpath(path) if os.path.islink(path) else path
    d = os.path.dirname(target) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".agent-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        try:
            if os.path.exists(target):
                shutil.copymode(target, tmp)
            else:
                os.chmod(tmp, 0o644)
        except Exception:
            pass
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise

def _atomic_write_text(path, text):
    """按给定内容原样写 UTF-8，不翻译换行；失败时不会留下半截目标文件。"""
    _atomic_write_bytes(path, str(text).encode("utf-8"))

def _save_json(path, data):
    """原子写 JSON; 失败返回 False 并留日志 [调用方必须检查]"""
    try:
        _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
        return True
    except Exception as e:
        _log("ERROR", f"写入失败 {path}: {type(e).__name__}: {e}")
        return False

def _normalize_text(text):
    return str(text).replace("\r\n", "\n").replace("\r", "\n")

def _read_document(path):
    """读文本并返回 (统一为 \\n 的内容, 原换行风格, 是否有 UTF-8 BOM)。

    编辑类工具用这个保存原文件的换行与 BOM，避免 Windows 上补丁把整个 LF 文件
    改成 CRLF，或者把 Linux 文件的 CRLF 全部抹掉。
    """
    with open(path, "rb") as f:
        raw = f.read()
    bom = raw.startswith(codecs.BOM_UTF8)
    try:
        text = raw.decode("utf-8-sig" if bom else "utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8-sig" if bom else "utf-8", errors="replace")
    if "\r\n" in text:
        newline = "\r\n"
    elif "\r" in text:
        newline = "\r"
    else:
        newline = "\n"
    return _normalize_text(text), newline, bom

def _write_document(path, text, newline="\n", bom=False):
    text = _normalize_text(text)
    if newline == "\r\n":
        data_text = text.replace("\n", "\r\n")
    elif newline == "\r":
        data_text = text.replace("\n", "\r")
    else:
        data_text = text
    raw = (codecs.BOM_UTF8 if bom else b"") + data_text.encode("utf-8")
    _atomic_write_bytes(path, raw)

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

# ---------- Memory Export [project+user -> md / json] ----------

def _export_args(arg):
    """解析 /export 参数: md|json 与 project|user, 其他词忽略"""
    fmt, scope = "md", "all"
    for tok in str(arg or "").lower().replace(",", " ").split():
        if tok == "json":
            fmt = "json"
        elif tok in ("md", "markdown"):
            fmt = "md"
        elif tok in ("project", "user"):
            scope = tok
        elif tok in ("all", "both"):
            scope = "all"
    return scope, fmt

def memory_snapshot(scope="all"):
    """导出结构 [终端与 Web 共用]: 各作用域的条目与摘要"""
    names = ["project", "user"] if scope not in ("project", "user") else [scope]
    snap = {"exported_at": _now(), "scopes": {}}
    for sc in names:
        st = _load_store(sc)
        snap["scopes"][sc] = {
            "file": _mem_file(sc),
            "summary_file": _sum_file(sc),
            "entries": st["entries"],
            "summary": _summary_read(sc),
        }
    return snap

def memory_markdown(snap):
    labels = {"project": "Project Memory", "user": "User Memory"}
    out = ["# Agent Memory Export", "", "exported: " + str(snap.get("exported_at") or ""), ""]
    for sc, data in snap.get("scopes", {}).items():
        out += ["## " + labels.get(sc, sc), "", "file: " + data["file"], ""]
        entries = data.get("entries", [])
        out += ["### entries (" + str(len(entries)) + ")", ""]
        if not entries:
            out += ["(none)", ""]
        for e in entries:
            out += ["#### #" + str(e["id"]) + " " + e["key"], ""]
            meta = " | ".join(x for x in (
                ("created " + e["created"]) if e.get("created") else "",
                ("updated " + e["updated"]) if e.get("updated") else "",
            ) if x)
            if meta:
                out += [meta, ""]
            out += [e.get("value", "") or "(empty)", ""]
        out += ["### summary", "", data.get("summary") or "(none)", ""]
    return "\n".join(out).rstrip() + "\n"

def memory_export_text(scope="all", fmt="md"):
    snap = memory_snapshot(scope)
    if fmt == "json":
        return json.dumps(snap, ensure_ascii=False, indent=2) + "\n"
    return memory_markdown(snap)

def memory_export_write(scope="all", fmt="md"):
    """写出到当前工作目录 [返回 (ok, path|error)]"""
    ext = "json" if fmt == "json" else "md"
    path = os.path.join(BASE, f"agent-memory-{scope}-{time.strftime('%Y%m%d-%H%M%S')}.{ext}")
    try:
        _atomic_write_text(path, memory_export_text(scope, fmt))
    except Exception as e:
        return False, f"ERROR: {type(e).__name__}: {e}"
    return True, path

# ---------- Memory Import [md / json -> project+user] ----------

def _import_args(arg):
    """解析 /import 参数: 范围 / 方式 / 文件路径"""
    scope, mode, path = "all", "merge", ""
    for tok in str(arg or "").replace(",", " ").split():
        low = tok.lower()
        if low in ("project", "user"):
            scope = low
        elif low in ("all", "both"):
            scope = "all"
        elif low in ("replace", "overwrite"):
            mode = "replace"
        elif low in ("merge", "md", "markdown", "json"):
            pass
        else:
            path = (path + " " + tok).strip()
    return scope, mode, path

def _md_scope_of(head):
    low = head.lower()
    if "user" in low or "用户" in head:
        return "user"
    if "project" in low or "项目" in head:
        return "project"
    return None

def _memory_parse_md(text):
    """解析导出用的 Markdown 结构 [## 作用域 / ### entries / #### key / ### summary]"""
    scopes, cur, sect, key, lines = {}, None, "", None, []
    started = [False]

    def put_value():
        nonlocal key, lines
        started[0] = False
        if cur and key:
            scopes.setdefault(cur, {"entries": [], "summary": ""})["entries"].append(
                {"key": key, "value": "\n".join(lines).strip()})
        key, lines = None, []

    for line in text.splitlines():
        if line.startswith("## "):
            put_value()
            cur = _md_scope_of(line[3:].strip())
            sect = ""
            continue
        if cur is None:
            continue
        if line.startswith("### "):
            put_value()
            sect = (line[4:].strip().split() or [""])[0].lower()
            continue
        if sect == "entries":
            if line.startswith("#### "):
                put_value()
                head = line[5:].strip()
                key = head.split(None, 1)[1].strip() if head.startswith("#") and " " in head else head
                continue
            if key is None:
                continue
            if not started[0]:
                if not line.strip():
                    continue
                if line.startswith("created ") or line.startswith("updated "):
                    started[0] = True
                    continue
                started[0] = True
            lines.append(line)
        elif sect == "summary":
            sc = scopes.setdefault(cur, {"entries": [], "summary": ""})
            sc["summary"] = (sc["summary"] + "\n" + line).strip("\n")
    put_value()
    return {"exported_at": "", "scopes": scopes} if any(
        v["entries"] or v["summary"] for v in scopes.values()) else None

def memory_import_parse(text):
    """解析导入文本 [JSON 快照 / 扁平 {key: value} / 导出 MD]，失败返回 None"""
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw[0] in "{[":
        try:
            data = json.loads(raw)
        except Exception:
            return None
        if isinstance(data, dict) and isinstance(data.get("scopes"), dict):
            out = {}
            for sc, d in data["scopes"].items():
                if sc in ("project", "user") and isinstance(d, dict):
                    out[sc] = {"entries": _norm_store({"entries": d.get("entries") or []})["entries"],
                               "summary": str(d.get("summary") or "")}
            return {"exported_at": str(data.get("exported_at") or ""), "scopes": out} if out else None
        if isinstance(data, dict):
            ents = _norm_store(data)["entries"]
            return {"exported_at": "", "scopes": {"project": {"entries": ents, "summary": ""}}} if ents else None
        return None
    return _memory_parse_md(raw)

def memory_import_apply(snap, scope="all", mode="merge"):
    """写入本地记忆 [返回 (stats, error)]；merge 按 key 覆盖，replace 整层替换"""
    scopes = (snap or {}).get("scopes") or {}
    names = [sc for sc in ("project", "user") if sc in scopes and scope in ("all", sc)]
    if not names:
        return None, "没有可导入的记忆内容"
    stats = {}
    with MEM_LOCK:
        for sc in names:
            data = scopes[sc]
            incoming = _norm_store({"entries": data.get("entries") or []})["entries"]
            st = _norm_store(_load_json(_mem_file(sc), None))
            added = updated = same = 0
            if mode == "replace":
                ents = []
                for i, e in enumerate(incoming, 1):
                    ents.append({"id": i, "key": e["key"], "value": e["value"],
                                 "created": e["created"] or _now(), "updated": e["updated"] or _now()})
                st = {"next_id": len(ents) + 1, "entries": ents}
                added = len(ents)
            else:
                for e in incoming:
                    hit = next((x for x in st["entries"] if x["key"] == e["key"]), None)
                    if hit is None:
                        eid = st["next_id"]
                        st["next_id"] = eid + 1
                        st["entries"].append({"id": eid, "key": e["key"], "value": e["value"],
                                              "created": e["created"] or _now(),
                                              "updated": e["updated"] or _now()})
                        added += 1
                    elif hit["value"] == e["value"]:
                        same += 1
                    else:
                        hit["value"] = e["value"]
                        hit["updated"] = _now()
                        updated += 1
            if not _save_json(_mem_file(sc), st):
                return None, f"{sc} 记忆写入失败"
            inc_sum = str(data.get("summary") or "").strip()
            cur_sum = _summary_read(sc)
            wrote_sum = False
            if inc_sum and (mode == "replace" or not cur_sum):
                wrote_sum = _summary_write(sc, inc_sum)
            stats[sc] = {"added": added, "updated": updated, "unchanged": same,
                         "total": len(st["entries"]), "summary": wrote_sum}
    return stats, None

def memory_import_text(text, scope="all", mode="merge"):
    """一步导入 [返回 (stats, error)]"""
    snap = memory_import_parse(text)
    if snap is None:
        return None, "无法解析导入内容 [需要导出的 MD 或 JSON]"
    return memory_import_apply(snap, scope, mode)

def memory_import_file(path, scope="all", mode="merge"):
    full = path if os.path.isabs(path) else os.path.join(BASE, path)
    try:
        with open(full, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception as e:
        return None, f"读取失败: {type(e).__name__}: {e}"
    return memory_import_text(text, scope, mode)

def memory_import_summary(stats):
    parts = []
    for sc, v in (stats or {}).items():
        parts.append(f"{sc}: 新增 {v['added']} 更新 {v['updated']} 未变 {v['unchanged']} 现共 {v['total']}"
                     + (" +摘要" if v["summary"] else ""))
    return " | ".join(parts) or "无变化"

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
        cfg = {}

    def pick_text(env_name, key, base):
        if os.environ.get(env_name, "").strip():
            return base
        val = cfg.get(key)
        return str(val).strip() if val is not None and str(val).strip() else base

    def pick_number(env_name, key, cast, base, minimum=None, maximum=None):
        if os.environ.get(env_name, "").strip():
            return base
        val = cfg.get(key)
        if val is None or isinstance(val, bool):
            return base
        try:
            num = cast(val)
            if isinstance(num, float) and not math.isfinite(num):
                return base
            if minimum is not None and num < minimum:
                return base
            if maximum is not None and num > maximum:
                return base
            return num
        except (TypeError, ValueError, OverflowError):
            return base

    MODEL = pick_text("DEEPSEEK_MODEL", "model", _CONFIG_BASE["MODEL"])
    API_URL = pick_text("DEEPSEEK_API_URL", "api_url", _CONFIG_BASE["API_URL"])
    TEMPERATURE = pick_number("DEEPSEEK_TEMPERATURE", "temperature", float,
                              _CONFIG_BASE["TEMPERATURE"], 0.0, 2.0)
    PRICE_IN = pick_number("AGENT_PRICE_IN", "price_in", float,
                           _CONFIG_BASE["PRICE_IN"], 0.0)
    PRICE_OUT = pick_number("AGENT_PRICE_OUT", "price_out", float,
                            _CONFIG_BASE["PRICE_OUT"], 0.0)
    MAX_ROUNDS = pick_number("AGENT_MAX_ROUNDS", "max_rounds", int,
                             _CONFIG_BASE["MAX_ROUNDS"], 0)   # 0 = 不限制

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
    {"type": "function", "function": {"name": "skill",
        "description": "load the full instructions of an available skill by name. The skill list is in the system prompt; read the skill before following its workflow.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {"name": "subagent",
        "description": "delegate a self-contained investigation to an isolated READ-ONLY subagent. It can read/search files, diff, fetch URLs and load skills, but cannot edit files, run shell or call other agents. Give it all needed context and ask for a concise evidence-based report with file:line references.",
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string", "description": "complete, self-contained research question and scope"},
            "max_rounds": {"type": "integer", "description": "tool rounds, 1-64 (default 24)"}},
            "required": ["task"]}}},
]
if ENABLE_SHELL:
    TOOLS.append({"type": "function", "function": {"name": "shell",
        "description": "execute system command [PowerShell on Windows, sh on Linux/Termux]. Set background=true for long-running servers/watchers and poll with job_output; foreground commands time out. Always pass purpose: one short sentence about the intent, shown before a risky command runs.",
        "parameters": {"type": "object", "properties": {
            "cmd": {"type": "string"},
            "cwd": {"type": "string"},
            "purpose": {"type": "string"},
            "background": {"type": "boolean", "default": False}}, "required": ["cmd"]}}})
    TOOLS.append({"type": "function", "function": {"name": "job_output",
        "description": "read output and status of a background shell job; wait is seconds to block for completion (0-30)",
        "parameters": {"type": "object", "properties": {
            "job_id": {"type": "string"},
            "wait": {"type": "integer", "default": 0},
            "tail": {"type": "integer", "default": 4000}}, "required": ["job_id"]}}})
    TOOLS.append({"type": "function", "function": {"name": "job_list",
        "description": "list background shell jobs and their status",
        "parameters": {"type": "object", "properties": {}}}})
    TOOLS.append({"type": "function", "function": {"name": "job_kill",
        "description": "stop a background shell job and its child processes",
        "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}}})

# ---------- Tool implementations ----------
def _resolve(p):
    p = os.path.expanduser(str(p))
    return p if os.path.isabs(p) else os.path.join(BASE, p)

def _clip(s, n=MAX_TOOL_CHARS):
    if s is None:
        return ""
    return s if len(s) <= n else s[:n] + f"\n...[truncated {len(s) - n} chars]"

def _deny_secret(p):
    """凭据文件对全部工具一致拒绝；同时检查请求路径、解析后的真实路径和硬链接。"""
    try:
        abs_p = os.path.abspath(str(p))
        candidates = [abs_p, os.path.realpath(abs_p)]
        for cand in candidates:
            if _is_secret_basename(os.path.basename(cand)):
                return True
        for f in _SENSITIVE_FILES:
            real_f = os.path.realpath(f)
            if any(cand == real_f for cand in candidates):
                return True
            try:
                if os.path.exists(abs_p) and os.path.exists(real_f) and os.path.samefile(abs_p, real_f):
                    return True
            except OSError:
                pass
    except Exception:
        pass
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
        src = _read_document(p)[0]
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
            lines = _read_document(p)[0].splitlines()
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
        txt = _read_document(p)[0]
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
    if mode not in ("w", "a"):
        return "ERROR: unsupported write mode"
    content = str(content)
    existed = os.path.exists(p)
    if existed and not os.path.isfile(p):
        return f"ERROR: not a regular file: {p}"
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    if mode == "w":
        ok, why = _backup(p)
        if not ok:
            return f"ERROR: backup failed [{why}]; write aborted"
        try:
            _atomic_write_bytes(p, content.encode("utf-8"))
        except Exception as e:
            return f"ERROR: {type(e).__name__}: {e}"
    else:
        if existed:
            try:
                txt, newline, bom = _read_document(p)
            except Exception as e:
                return f"ERROR: {type(e).__name__}: {e}"
            # 追加也先备份，撤销才能真正还原到追加之前
            ok, why = _backup(p)
            if not ok:
                return f"ERROR: backup failed [{why}]; append aborted"
            try:
                _write_document(p, txt + _normalize_text(content), newline, bom)
            except Exception as e:
                return f"ERROR: {type(e).__name__}: {e}"
        else:
            try:
                _atomic_write_bytes(p, content.encode("utf-8"))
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
    old, new = _normalize_text(old), _normalize_text(new)
    if not old:
        return "fail: old cannot be empty"
    txt, newline, bom = _read_document(p)
    n = txt.count(old)
    if n == 0:
        return "fail: old not found"
    if n > 1:
        return f"fail: old occurs {n} times [must be unique]"
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; patch aborted"
    try:
        _write_document(p, txt.replace(old, new, 1), newline, bom)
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
    old, new = _normalize_text(old), _normalize_text(new)
    txt, newline, bom = _read_document(p)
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
        _write_document(p, new_txt, newline, bom)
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
    orig, newline, bom = _read_document(p)
    trailing_nl = orig.endswith("\n")
    lines = orig.splitlines()
    s, e = int(start), int(end)
    if s < 1 or e < s or s > len(lines) + 1:
        return f"fail: invalid line range [file has {len(lines)} lines]"
    e = min(e, len(lines))
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; edit aborted"
    new_lines = lines[:s - 1] + (_normalize_text(new).splitlines() if new else []) + lines[e:]
    try:
        _write_document(p, "\n".join(new_lines) + ("\n" if trailing_nl else ""), newline, bom)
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
    orig, newline, bom = _read_document(p)
    result = _apply_unified(orig, diff_text)
    if result is None:
        return "fail: cannot apply patch [bad format or context mismatch]"
    ok, why = _backup(p)
    if not ok:
        return f"ERROR: backup failed [{why}]; patch aborted"
    try:
        _write_document(p, result, newline, bom)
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
                rel = os.path.relpath(os.path.join(root, f), base).replace(os.sep, "/")
                if g == "*" or fnmatch.fnmatch(f, g) or fnmatch.fnmatch(rel, g.replace("\\", "/")):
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
        if re.search(pat, cmd, re.I):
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
        flags = m.group(1) or ""
        recursive = bool(re.search(r"[rR]", flags)) or "recurse" in flags.lower()
        if recursive:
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
    flat = re.sub(r"[\"']", "", cmd).replace("\\", "/").lower()
    for f in _SENSITIVE_FILES:
        name = os.path.basename(f).lower()
        if name and name in flat:
            return f"凭据文件 {name}"
    # 与文件工具共用 _is_secret_basename：.env.local 也拦，.env.example 放行
    for tok in re.findall(r"[a-z0-9_.-]+", flat):
        base = os.path.basename(tok)
        if _is_secret_basename(base):
            return f"凭据文件 {base}"
    return None

def _shell_cmdline(cmd):
    if IS_WIN:
        # PowerShell 在中文系统按 GBK 输出, 先把控制台编码钉到 UTF-8
        pre = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
               "$OutputEncoding=[Text.Encoding]::UTF8;")
        exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return [exe, "-NoProfile", "-Command", pre + cmd]
    candidates = []
    prefix = os.environ.get("PREFIX", "")
    if prefix:
        candidates.append(os.path.join(prefix, "bin", "sh"))
    candidates.extend(["/bin/sh", "/usr/bin/sh"])
    which_sh = shutil.which("sh")
    if which_sh:
        candidates.append(which_sh)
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

def _bell():
    """终端响铃: 任务结束或等待危险命令确认时提示 (AGENT_SOUND=0 关闭)"""
    if not SOUND:
        return
    try:
        if sys.stdout is not None and sys.stdout.isatty():
            sys.stdout.write("\a")
            sys.stdout.flush()
    except Exception:
        pass

def _confirm_shell(cmd, purpose="", why=""):
    """危险命令确认: [shell] 具体命令 / 这条命令想做什么 / 是否执行"""
    note = (purpose or "").strip() or _describe_cmd(cmd) or why or "执行这条命令"
    one = " ".join(cmd.split())
    if len(one) > 160:
        one = one[:157] + "…"
    _bell()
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

def _child_env():
    env = os.environ.copy()
    # 别把自家凭据带进子进程: printenv/env 的输出会回流到模型上下文和历史记录
    for _k in [k for k, v in env.items() if isinstance(v, str) and API_KEY and API_KEY in v]:
        env.pop(_k, None)
    env.pop("DEEPSEEK_API_KEY", None)
    env["PYTHONUTF8"], env["PYTHONIOENCODING"] = "1", "utf-8"
    if IS_WIN:
        env["PYTHONLEGACYWINDOWSSTDIO"] = "0"
    return env

def _kill_process_tree(proc, grace=1.5):
    """结束整棵子进程树。Unix 用进程组，Windows 用 taskkill /T。"""
    if proc is None or proc.poll() is not None:
        return
    if IS_WIN:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except Exception:
            pass
        try:
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return
    try:
        pgid = os.getpgid(proc.pid)
    except Exception:
        pgid = None

    def send(sig):
        try:
            if pgid is not None:
                os.killpg(pgid, sig)
            elif sig == signal.SIGTERM:
                proc.terminate()
            else:
                proc.kill()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    send(signal.SIGTERM)
    if grace and grace > 0:
        try:
            proc.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            pass
    send(signal.SIGKILL)
    try:
        proc.wait(timeout=2)
    except Exception:
        pass

_JOBS = OrderedDict()
JOBS_LOCK = threading.RLock()
_JOB_SEQ = [0]

class _BackgroundJob:
    def __init__(self, jid, argv, cmd, cwd, proc, purpose=""):
        self.id = jid
        self.argv = list(argv)
        self.cmd = cmd
        self.cwd = cwd
        self.proc = proc
        self.purpose = purpose
        self.started = time.time()
        self.ended = None
        self.lines = []
        self.chars = 0
        self.lock = threading.RLock()
        self.done = threading.Event()
        self.thread = None

    def pump(self):
        try:
            for line in iter(self.proc.stdout.readline, ""):
                with self.lock:
                    self.lines.append(line)
                    self.chars += len(line)
                    while self.chars > JOB_OUTPUT_KEEP and len(self.lines) > 1:
                        self.chars -= len(self.lines.pop(0))
        except Exception:
            pass
        finally:
            try:
                self.proc.wait(timeout=2)
            except Exception:
                pass
            try:
                self.proc.stdout.close()
            except Exception:
                pass
            self.ended = time.time()
            self.done.set()

    def status(self):
        rc = self.proc.poll()
        return rc

    def tail(self, n):
        with self.lock:
            text = "".join(self.lines)
        return text[-n:] if len(text) > n else text

    def summary(self):
        rc = self.status()
        state = "running" if rc is None else f"exited({rc})"
        end = self.ended or time.time()
        one = " ".join(str(self.cmd).split())
        if len(one) > 120:
            one = one[:117] + "..."
        return f"{self.id} {state} pid={self.proc.pid} {end - self.started:.1f}s  {one}"

def _job_start(argv, cwd, env, cmd, purpose=""):
    with JOBS_LOCK:
        finished = [k for k, j in _JOBS.items() if j.status() is not None]
        while len(_JOBS) >= JOB_KEEP and finished:
            _JOBS.pop(finished.pop(0), None)
    popen_kw = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                    bufsize=1)
    if not IS_WIN:
        popen_kw["start_new_session"] = True
    proc = subprocess.Popen(argv, **popen_kw)
    with JOBS_LOCK:
        _JOB_SEQ[0] += 1
        jid = f"bg-{_JOB_SEQ[0]}"
        job = _BackgroundJob(jid, argv, cmd, cwd, proc, purpose)
        _JOBS[jid] = job
    job.thread = threading.Thread(target=job.pump, name=jid, daemon=True)
    job.thread.start()
    return job

def _find_job(job_id):
    key = str(job_id or "").strip().lower()
    if key.isdigit():
        key = "bg-" + key
    with JOBS_LOCK:
        return _JOBS.get(key)

def _job_output(job_id, wait=0, tail=4000):
    job = _find_job(job_id)
    if job is None:
        return _err(f"ERROR: unknown job {job_id} [use job_list]")
    try:
        wait = max(0.0, min(float(wait or 0), float(JOB_WAIT_MAX)))
    except (TypeError, ValueError):
        wait = 0.0
    if wait:
        job.done.wait(wait)
    try:
        tail = max(200, min(int(tail or 4000), 8000))
    except (TypeError, ValueError):
        tail = 4000
    rc = job.status()
    state = "running" if rc is None else f"exited({rc})"
    head = f"[{job.id}] {state} | pid={job.proc.pid} | cwd={job.cwd}"
    out = _strip_ansi(job.tail(tail)).rstrip()
    if not out:
        out = "(no output yet)" if rc is None else "(no output)"
    text = _clip(head + "\n" + out, tail + len(head) + 8)
    if rc is None or rc == 0:
        return _ok(text)
    return _err(text)

def _job_list():
    with JOBS_LOCK:
        jobs = list(_JOBS.values())
    if not jobs:
        return "(no background jobs)"
    return _clip("\n".join(job.summary() for job in jobs), 3000)

def _job_kill(job_id):
    job = _find_job(job_id)
    if job is None:
        return f"ERROR: unknown job {job_id} [use job_list]"
    rc = job.status()
    if rc is not None:
        return f"job {job.id} already exited with code {rc}"
    _kill_process_tree(job.proc, grace=1.5)
    try:
        job.done.wait(2.0)
    except Exception:
        pass
    rc = job.status()
    return f"killed {job.id} [exit={rc}]"

def _shutdown_jobs():
    with JOBS_LOCK:
        jobs = list(_JOBS.values())
    for job in jobs:
        try:
            if job.status() is None:
                _kill_process_tree(job.proc, grace=0.3)
        except Exception:
            pass

atexit.register(_shutdown_jobs)

def _shell(cmd, cwd=None, purpose="", background=False):
    bad = _check_danger(cmd)
    if bad:
        if _can_prompt():
            if not _confirm_shell(cmd, purpose, bad):
                return f"denied [{bad}]"
        elif _approval_hook() is not None:
            try:
                allowed = bool(_approval_hook()("dangerous_shell", {
                    "cmd": cmd, "purpose": purpose, "reason": bad, "cwd": cwd or BASE}))
            except Exception:
                allowed = False
            if not allowed:
                return f"denied [{bad}]"
        else:
            return f"BLOCKED: dangerous command in non-interactive mode [{bad}]; retry from terminal for interactive confirm"
    env = _child_env()
    argv = _shell_cmdline(cmd)
    cwd_arg = _resolve(cwd) if cwd else BASE
    if not os.path.isdir(cwd_arg):
        return f"ERROR: cwd not found: {cwd_arg}"
    if background:
        try:
            job = _job_start(argv, cwd_arg, env, cmd, purpose)
        except FileNotFoundError:
            return f"ERROR: shell interpreter unavailable: {argv[0]}"
        except PermissionError:
            return f"ERROR: cwd permission denied: {cwd_arg}"
        except Exception as e:
            return f"ERROR: {type(e).__name__}: {e}"
        return _ok(f"started {job.id} [pid={job.proc.pid}] in {cwd_arg}\n"
                   f"Use job_output(job_id=\"{job.id}\", wait=..., tail=...) to read, "
                   f"job_kill to stop, job_list to see all.")
    proc = None
    try:
        if IS_WIN:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    stdin=subprocess.DEVNULL, cwd=cwd_arg, env=env)
        else:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    stdin=subprocess.DEVNULL, cwd=cwd_arg, env=env, start_new_session=True)
        # 分段等待: communicate 一次阻塞 SHELL_TIMEOUT(120s) 期间按停止键不生效,
        # 所以切成 0.15s 一段, 每段检查一次 _stopped(), 命中就杀掉整棵进程树
        out_s, err_s, started = "", "", time.monotonic()
        while True:
            try:
                out_s, err_s = proc.communicate(timeout=0.15)
                break
            except subprocess.TimeoutExpired:
                if _stopped():
                    _kill_process_tree(proc, grace=0.3)
                    try:
                        out_s, err_s = proc.communicate(timeout=3)
                    except Exception:
                        pass
                    return _err("stopped")
                if time.monotonic() - started >= SHELL_TIMEOUT:
                    _kill_process_tree(proc, grace=0.3)
                    try:
                        out_s, err_s = proc.communicate(timeout=3)
                    except Exception:
                        pass
                    return _err(f"timeout[{SHELL_TIMEOUT}s]")
    except KeyboardInterrupt:
        _kill_process_tree(proc, grace=0.2)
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
    # 仅用审批钩子而没有工具守卫时（例如嵌入式调用），删除也先问一句。
    if _approval_hook() is not None and _guard_hook() is None and not _can_prompt():
        try:
            allowed = bool(_approval_hook()("delete", {"path": p, "recursive": bool(recursive)}))
        except Exception:
            allowed = False
        if not allowed:
            return "cancelled"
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
    ta = _read_document(pa)[0].splitlines(keepends=True)
    tb = _read_document(pb)[0].splitlines(keepends=True)
    d = "".join(difflib.unified_diff(ta, tb, fromfile=str(pa), tofile=str(pb)))
    return color_diff(_clip(d, 4000)) if d else "(no diff)"

def _as_bool(v):
    """把模型/网关偶尔传来的字符串布尔值正确解释，避免 bool("false") 变成 True。"""
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(v)

def _scope_or_default(v, allow=("project", "user")):
    s = str(v or "").strip().lower()
    return s if s in allow else allow[0]

def _do_inner(name, a):
    if name == "read": return _read(a["path"], a.get("offset"), a.get("limit"), _as_bool(a.get("force")))
    if name == "write": return _write(a["path"], a.get("content", ""), "w")
    if name == "append": return _write(a["path"], a.get("content", ""), "a")
    if name == "patch": return _patch(a["path"], a["old"], a["new"])
    if name == "edit": return _edit(a["path"], a["old"], a["new"], int(a.get("count") or 0))
    if name == "edit_lines": return _edit_lines(a["path"], a["start"], a["end"], a["new"])
    if name == "apply_patch": return _apply_patch(a["path"], a["diff"])
    if name == "list": return _list(a.get("path", "."), _as_bool(a.get("recursive")))
    if name == "tree": return _tree(a.get("path", "."), int(a.get("depth", 3)))
    if name == "glob": return _glob(a["pattern"], a.get("root", "."))
    if name == "grep": return _grep(a["pattern"], a.get("path", "."), a.get("glob", "*"))
    if name == "shell" and ENABLE_SHELL:
        return _shell(a["cmd"], a.get("cwd"), a.get("purpose", ""), _as_bool(a.get("background")))
    if name == "job_output" and ENABLE_SHELL:
        return _job_output(a.get("job_id"), a.get("wait", 0), a.get("tail", 4000))
    if name == "job_list" and ENABLE_SHELL:
        return _job_list()
    if name == "job_kill" and ENABLE_SHELL:
        return _job_kill(a.get("job_id"))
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
    if name == "delete": return _delete(a["path"], _as_bool(a.get("recursive")))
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
    if name == "skill":
        return _load_skill(a.get("name"))
    if name == "subagent":
        return _run_subagent(a.get("task", ""), a.get("max_rounds"))
    return f"ERROR: unknown tool {name}"

def do(name, a):
    """统一出口: 异常与字符串结果都归一成 Result, 并剥掉 ANSI 供模型消费"""
    try:
        guard = _guard_hook()
        if guard is not None:
            try:
                verdict = guard(name, a)
            except Exception as e:
                return _err(f"ERROR: permission check failed: {type(e).__name__}: {e}")
            if verdict:
                return _err(str(verdict))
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

# ---------- Project instructions & skills ----------
def _split_frontmatter(text):
    """解析 SKILL.md 的简单 YAML front matter，返回 (元数据, 正文)。"""
    text = str(text or "").lstrip("\ufeff").replace("\r\n", "\n")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return {}, text
    meta = {}
    for line in lines[1:end]:
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line.strip())
        if m:
            meta[m.group(1).lower()] = m.group(2).strip().strip("\"'")
    return meta, "".join(lines[end + 1:]).lstrip("\n")

def _skill_roots():
    return [("user", os.path.join(USER_HOME, "skills")),
            ("project", os.path.join(AGENT_DIR, "skills"))]

def _discover_skills():
    """发现 <root>/<name>/SKILL.md；同名时项目技能覆盖用户技能。"""
    found = OrderedDict()
    for scope, root in _skill_roots():
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for dirname in names:
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", dirname):
                continue
            path = os.path.join(root, dirname, "SKILL.md")
            if not os.path.isfile(path):
                continue
            try:
                if os.path.getsize(path) > 512 * 1024:
                    continue
                text = _read_document(path)[0]
            except Exception:
                continue
            meta, body = _split_frontmatter(text)
            name = str(meta.get("name") or dirname).strip()[:80] or dirname
            desc = str(meta.get("description") or "").strip()
            if not desc:
                for line in body.splitlines():
                    if line.strip() and not line.lstrip().startswith("#"):
                        desc = line.strip()
                        break
            found[name.lower()] = {
                "name": name, "description": _clip(desc or "(no description)", 240),
                "path": path, "scope": scope,
            }
    return list(found.values())

def _load_skill(name):
    key = str(name or "").strip().lower()
    if not key:
        return "ERROR: skill name is required"
    skill = next((s for s in _discover_skills() if s["name"].lower() == key), None)
    if skill is None:
        avail = ", ".join(s["name"] for s in _discover_skills()) or "(none)"
        return f"ERROR: skill {name!r} not found [available: {avail}]"
    try:
        text = _read_document(skill["path"])[0]
    except Exception as e:
        return f"ERROR: cannot read skill {skill['name']}: {type(e).__name__}: {e}"
    meta, body = _split_frontmatter(text)
    header = (f'<skill name="{skill["name"]}" scope="{skill["scope"]}">\n'
              f'Base directory for relative resources: {os.path.dirname(skill["path"])}\n\n')
    return _clip(header + body.rstrip() + "\n</skill>", MAX_SKILL_READ)

def _instruction_paths():
    """用户级 AGENTS.md + 从磁盘根到当前工作目录逐级找到的项目 AGENTS.md。"""
    user = os.path.join(USER_HOME, "AGENTS.md")
    chain = []
    if os.path.isfile(user):
        chain.append(("user", user))
    cur = os.path.abspath(BASE)
    project = []
    while True:
        candidate = os.path.join(cur, "AGENTS.md")
        if os.path.isfile(candidate):
            project.append(candidate)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    seen = {os.path.realpath(p) for _, p in chain}
    for p in reversed(project):
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            chain.append(("project", p))
    return chain

def _instructions_block():
    parts = []
    for scope, path in _instruction_paths():
        try:
            text = _read_document(path)[0].strip()
        except Exception:
            continue
        if text:
            parts.append(f"[{scope} instructions: {path}]\n{text}")
    return _clip("\n\n".join(parts), MAX_INSTRUCTIONS_CHARS) if parts else "(none)"

def _prompt_sig():
    parts = []
    for f in (USER_MEM_FILE, USER_SUM_FILE, MEM_FILE, SUMMARY_FILE):
        parts.append(str(_file_sig(f)))
    for _, p in _instruction_paths():
        parts.append(str(_file_sig(p)))
    for s in _discover_skills():
        parts.append(f"{s['scope']}:{s['name']}:{_file_sig(s['path'])}")
    return "|".join(parts)

def build_system_prompt():
    key = (PLAT, MODEL, BASE, IS_TERMUX, IS_WIN, _prompt_sig())
    if key in _SYSTEM_CACHE:
        return _SYSTEM_CACHE[key]
    env = f"{PLAT}{'/Termux' if IS_TERMUX else ''}"
    shell_note = "shell=powershell" if IS_WIN else "shell=sh"
    instructions = _instructions_block()
    skills = _discover_skills()
    skill_lines = "\n".join(
        f"- {sk['name']}: {sk['description']} [{sk['scope']}]" for sk in skills
    )
    skill_lines = _clip(skill_lines, 8000) if skill_lines else "(none)"
    usum = _summary_read("user")[:MAX_SUMMARY_IN_PROMPT] or "(none)"
    psum = _summary_read("project")[:MAX_SUMMARY_IN_PROMPT] or "(none)"
    def _entries_block(scope):
        st = _load_store(scope)
        rows = [f"#{e['id']} {e['key']} = {e['value']}" for e in st["entries"][-40:]]
        return _clip("\n".join(rows), MAX_SUMMARY_IN_PROMPT) if rows else "(none)"
    uent = _entries_block("user")
    pent = _entries_block("project")
    s = (
        "You are DeepSeek Agent, an autonomous coding agent working in the user's terminal.\n"
        f"env={env}; {shell_note}; path_separator={os.sep}; python={platform.python_version()}\n"
        "Host enforces UTF-8: never run reconfigure/chcp/PYTHONUTF8 self-fix.\n"
        "Working method:\n"
        "- Understand the relevant code before changing it; never invent file contents or test results.\n"
        "- Prefer minimal, targeted patch/edit changes over rewriting whole files. Preserve user work.\n"
        "- Verify changes with focused tests or checks. Report exactly what was verified and what was not.\n"
        "- Act autonomously when the request is clear. Ask only if a real ambiguity blocks progress.\n"
        "- Answer in the user's language, plainly and concisely. No canned opening/closing, praise padding or fake enthusiasm.\n"
        "- Do not run git push/remote/config unless the user asks. Do not expose credentials; credential files are denied by policy.\n"
        "- Use subagent for an independent read-only investigation that would flood your context; give it full context and do not duplicate its work.\n"
        "- Use shell background=true for servers, watchers and long-running jobs, then job_output/job_list; foreground shell has a timeout. Kill jobs when done.\n"
        "- When calling shell, fill purpose with one short sentence about the intent so a user can judge a risky command.\n"
        "- Use tasks for multi-step work and update them as you go. Save stable user preferences with scope=user, project facts with scope=project; keep summaries concise.\n"
        "- read is cached: an unchanged file returns [cache]. If that content is no longer in context, call read with force=true. Use offset/limit for large files.\n"
        "- Budget steps: grep to locate, then read only needed ranges. Put independent checks in one shell call when practical. Every call costs a round.\n"
        "- The CLI has no flags: everything on the command line is one task. If it looks like a flag, infer what the user wanted and answer in words.\n"
        "- Tools cannot change cwd; the user switches it by saying 切到 <目录>. Use the cwd argument for commands in another directory.\n"
        "- Background jobs exist only in this process and are stopped when the agent exits.\n"
        "Memory layout: project = <cwd>/.agent/ (memory.json, summary.md); user = program dir .agent_user/ (cross-project profile).\n"
        f"cwd: {BASE}\n"
        f"project_memory: {AGENT_DIR}\n"
        f"user_memory: {USER_HOME}\n"
        f"[project and user instructions from AGENTS.md]\n{instructions}\n"
        f"[available skills]\n{skill_lines}\n"
        "To use a skill, call skill(name=...) and follow its loaded instructions and bundled relative resources. "
        "The skill list only shows summaries; do not guess a skill's full procedure before loading it.\n"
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

def _normalize_history(data):
    """校验并修复历史，兼容旧版纯文本快照；丢掉悬空/不完整的工具调用。"""
    if not isinstance(data, list):
        return []
    out, i, n, seq = [], 0, len(data), 0
    seen_ids = set()
    while i < n:
        m = data[i]
        if not isinstance(m, dict):
            i += 1
            continue
        role = m.get("role")
        if role == "user":
            content = m.get("content")
            if isinstance(content, str) and content.strip():
                out.append({"role": "user", "content": content})
            i += 1
            continue
        if role != "assistant":
            i += 1
            continue
        content = m.get("content") if isinstance(m.get("content"), str) else ""
        tcs = m.get("tool_calls")
        if not isinstance(tcs, list) or not tcs:
            if content.strip():
                out.append({"role": "assistant", "content": content})
            i += 1
            continue
        norm = []
        for j, tc in enumerate(tcs):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            if not isinstance(fn, dict):
                continue
            name = str(fn.get("name") or "")
            if not name:
                continue
            raw_args = fn.get("arguments")
            if not isinstance(raw_args, str):
                raw_args = json.dumps(raw_args or {}, ensure_ascii=False)
            tid = str(tc.get("id") or "")
            if not tid or tid in seen_ids:
                tid = f"call_hist_{seq}_{j}"
            seen_ids.add(tid)
            norm.append({"id": tid, "type": "function",
                         "function": {"name": name, "arguments": raw_args}})
        seq += 1
        i += 1
        expected = [tc["id"] for tc in norm]
        found = {}
        while i < n and isinstance(data[i], dict) and data[i].get("role") == "tool":
            tid = str(data[i].get("tool_call_id") or "")
            val = data[i].get("content")
            if tid in expected and tid not in found:
                found[tid] = val if isinstance(val, str) else str(val or "")
            i += 1
        if norm and len(found) == len(expected):
            out.append({"role": "assistant", "content": content, "tool_calls": norm})
            for tc in norm:
                out.append({"role": "tool", "tool_call_id": tc["id"], "content": found[tc["id"]]})
        # 缺了任一 tool 结果的调用整组丢弃，避免下一轮 API 因配对不完整报错
    return out

def _prepare_stored_history(messages):
    """保存带工具轨迹的完整会话；限制轮数/体积，只从整轮边界截断。"""
    pruned = prune(messages)
    rest = pruned[1:] if pruned and pruned[0].get("role") == "system" else pruned
    rest = _normalize_history(rest)
    turns = []
    for m in rest:
        if m.get("role") == "user":
            turns.append([m])
        elif turns:
            turns[-1].append(m)
    selected, chars, count = [], 0, 0
    for turn in reversed(turns):
        compact = []
        for m in turn:
            cm = dict(m)
            cm.pop("reasoning_content", None)
            content = cm.get("content") or ""
            if cm.get("role") == "tool":
                cm["content"] = _clip(content, MAX_TOOL_OUTPUT)
            elif len(content) > 12000:
                cm["content"] = content[:12000] + "\n...[stored truncated]"
            compact.append(cm)
        cost = sum(_msg_chars([m]) + 32 for m in compact)
        if selected and (count + len(compact) > MAX_HISTORY_STORE_MSGS
                         or chars + cost > MAX_HISTORY_STORE_CHARS):
            break
        selected.append(compact)
        count += len(compact)
        chars += cost
    out = []
    for turn in reversed(selected):
        out.extend(turn)
    return out

def save_session(sid, messages):
    try:
        os.makedirs(SESS_DIR, exist_ok=True)
        stored = _prepare_stored_history(messages)
        if not _save_json(session_file(sid), stored):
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
        restored = _normalize_history(data) if isinstance(data, list) else []
        if restored:
            msgs = [{"role": "system", "content": build_system_prompt()}] + restored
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
        n += len(m.get("reasoning_content") or "")
        if m.get("tool_calls"):
            n += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    return n

def _fit_budget(msgs, budget=None):
    """硬预算兜底: 压旧工具结果 -> 整轮丢弃 -> 继续压缩大文本。

    只改浅拷贝出来的列表，不动会话原件；工具调用与其结果按整轮处理，不会拆散。
    """
    budget = budget or CTX_CHAR_BUDGET
    msgs = list(msgs)
    total = _msg_chars(msgs)
    if total <= budget:
        return msgs
    # 1) 从最旧的工具结果开始对半压缩
    for i, m in enumerate(msgs):
        if total <= budget:
            break
        if m.get("role") != "tool":
            continue
        c = m.get("content") or ""
        if len(c) <= 400:
            continue
        keep = max(400, len(c) // 2)
        total -= len(c) - (keep + 1)
        m = dict(m); m["content"] = c[:keep] + "…"
        msgs[i] = m
    if total <= budget:
        return msgs
    # 2) 仍超预算: 保留系统提示与最近的整轮，丢弃最旧整轮
    sysmsg = msgs[0] if msgs and msgs[0].get("role") == "system" else None
    rest = msgs[1:] if sysmsg is not None else msgs
    turns = []
    for m in rest:
        if m.get("role") == "user" or not turns:
            turns.append([m])
        else:
            turns[-1].append(m)
    while len(turns) > 1 and total > budget:
        dropped = turns.pop(0)
        total -= sum(_msg_chars([m]) + 8 for m in dropped)
    flat = [m for turn in turns for m in turn]
    msgs = ([sysmsg] if sysmsg is not None else []) + flat
    total = _msg_chars(msgs)
    # 3) 最近一轮自身仍过大: 反复对半压缩非系统大文本，最低保留 240 字符
    while total > budget:
        changed = False
        for i, m in enumerate(msgs):
            if m.get("role") == "system":
                continue
            c = m.get("content") or ""
            if len(c) <= 240:
                continue
            keep = max(240, len(c) // 2)
            m2 = dict(m)
            m2["content"] = c[:keep] + "…"
            msgs[i] = m2
            total -= len(c) - (keep + 1)
            changed = True
            if total <= budget:
                break
        if not changed:
            break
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
    p, c = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
    _usage["calls"] += 1
    _usage["prompt"] += p
    _usage["completion"] += c
    # 并发运行各线程各自统计
    u2 = _run_ctx().get("usage")
    if u2 is not None:
        u2["calls"] += 1
        u2["prompt"] += p
        u2["completion"] += c

def _cost(p, c):
    return p / 1e6 * PRICE_IN + c / 1e6 * PRICE_OUT

def _done_line(elapsed, p, c, ok=True):
    """完成行: 结果 / 用时 / 用量与花费 / 剩余额度, 用全角空格分栏"""
    shown = max(1.0, math.ceil(elapsed))      # 亚秒级任务别显示成 00:00:00
    bits = ["跑完了" if ok else "没跑成", "用时 " + _hms(shown)]
    if p or c:
        bits.append(f"{p} 输入 / {c} 输出")
        if c and elapsed > 0:
            bits.append(f"{c / elapsed:.1f} token/s")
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
def call_api_stream(messages, with_tools=True, tools=None):
    if tools is None:
        tools_to_send = TOOLS if with_tools else []
    else:
        tools_to_send = list(tools)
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
                delay = 1.5 * (attempt + 1)
                try:
                    ra = float(e.headers.get("Retry-After", ""))
                    delay = max(0.5, min(ra, 10.0))
                except Exception:
                    pass
                time.sleep(delay); continue
            break
        except Exception as e:
            last_err = str(e)
            if attempt < 2:
                time.sleep(1.0); continue
            break
    if resp is None:
        yield {"_error": last_err or "unknown error"}; return

    content_parts, reasoning_parts, tool_calls = [], [], {}
    finish_reason = ""
    got_data, non_data_lines = False, []
    try:
        _track_io(resp)
        for raw in resp:
            if _stopped():
                yield {"_error": "stopped"}; return
            line = raw.decode("utf-8", errors="replace").strip()
            if not line: continue
            if not line.startswith("data:"):
                if len(non_data_lines) < 2000: non_data_lines.append(line)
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
            choice = choices[0]
            if choice.get("finish_reason"):
                finish_reason = str(choice["finish_reason"])
            delta = choice.get("delta") or {}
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
        _untrack_io(resp)
        try: resp.close()
        except Exception: pass

    if not got_data and non_data_lines:
        text = "\n".join(non_data_lines)
        obj = None
        try:
            obj = json.loads(text)
        except Exception:
            pass
        if isinstance(obj, dict):
            err = obj.get("error")
            if err:
                msg = err.get("message") if isinstance(err, dict) else str(err)
                yield {"_error": f"backend error: {msg}"}; return
            # 兼容忽略 stream=true 的网关：返回一次性 JSON Chat Completion
            choices = obj.get("choices") or []
            if choices and isinstance(choices[0], dict):
                _accumulate_usage(obj.get("usage"))
                choice = choices[0]
                mm = choice.get("message") or choice.get("delta") or {}
                content = mm.get("content") or ""
                if content:
                    yield {"_token": content}
                msg = {"role": "assistant", "content": content}
                if mm.get("reasoning_content"):
                    msg["reasoning_content"] = mm["reasoning_content"]
                norm_tcs = []
                for idx, tc in enumerate(mm.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments")
                    if not isinstance(raw_args, str):
                        raw_args = json.dumps(raw_args or {}, ensure_ascii=False)
                    norm_tcs.append({"id": tc.get("id") or f"call_json_{idx}",
                                     "type": tc.get("type") or "function",
                                     "function": {"name": fn.get("name") or "", "arguments": raw_args}})
                if norm_tcs:
                    msg["tool_calls"] = norm_tcs
                yield {"_message": msg, "_finish_reason": choice.get("finish_reason") or ""}
                return
        yield {"_error": f"backend returned non-SSE: {text[:300]}"}; return

    msg = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        msg["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls:
        msg["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
    yield {"_message": msg, "_finish_reason": finish_reason}

def _tool_names(tools):
    return {(t.get("function") or {}).get("name") for t in (tools or [])
            if isinstance(t, dict)}

def run_task_events(messages, max_rounds=None, tools=None):
    """运行一个任务循环。tools=None 用全部工具；传入 schema 列表时只允许列表内工具。"""
    if max_rounds is None:
        max_rounds = MAX_ROUNDS
    try:
        max_rounds = int(max_rounds)
    except (TypeError, ValueError):
        max_rounds = 0
    _live_reset()
    allowed = None if tools is None else _tool_names(tools)
    repeat_counts = {}
    rounds_done = 0
    # max_rounds <= 0 表示不限制轮数: 一直跑到模型不再调用工具(或 STOP_FLAG 被置位)为止
    while max_rounds <= 0 or rounds_done < max_rounds:
        rounds_done += 1
        if _stopped():
            yield ("error", {"message": "stopped"}); return
        msg, had_error, finish_reason = None, False, ""
        for item in call_api_stream(messages, tools=tools):
            if _stopped():
                yield ("error", {"message": "stopped"}); return
            if "_token" in item:
                _live_add(item["_token"])
                yield ("token", {"text": item["_token"]})
            elif "_error" in item:
                had_error = True
                yield ("error", {"message": item["_error"]})
            elif "_message" in item:
                msg = item["_message"]
                finish_reason = item.get("_finish_reason") or ""
        if had_error: return
        if msg is None:
            yield ("error", {"message": "empty response"}); return
        if finish_reason == "length":
            yield ("error", {"message": (
                f"回复达到 {MAX_TOKENS} token 上限，内容被截断。"
                "请把任务拆小后重试。")}); return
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
            raw_args = fn.get("arguments")
            parse_err = ""
            args = {}
            try:
                if isinstance(raw_args, dict):
                    args = raw_args
                elif raw_args is None or not str(raw_args).strip():
                    args = {}
                else:
                    args = json.loads(raw_args)
                if not isinstance(args, dict):
                    parse_err = "tool arguments must be a JSON object"
                    args = {}
            except Exception as e:
                parse_err = f"invalid JSON arguments: {e}"
                args = {}
            if _stopped():
                yield ("error", {"message": "stopped"}); return
            yield ("tool_start", {"name": name, "args": args, "id": tc_id})
            _key = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
            repeat_n = repeat_counts.get(_key, 0) + 1
            repeat_counts[_key] = repeat_n
            if parse_err:
                res = _err(f"ERROR: {parse_err}; tool {name} was not executed. "
                           "Send a valid JSON object next time.")
            elif not name:
                res = _err("ERROR: tool call has an empty name")
            elif allowed is not None and name not in allowed:
                res = _err(f"ERROR: tool {name} is not available in this mode; "
                           f"allowed: {', '.join(sorted(n for n in allowed if n)) or '(none)'}")
            else:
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
    for item in call_api_stream(messages, tools=[]):
        if _stopped():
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

_SUBAGENT_READONLY = ("read", "list", "tree", "glob", "grep", "fetch", "file_diff", "now", "skill")

def _subagent_tools():
    return [t for t in TOOLS if (t.get("function") or {}).get("name") in _SUBAGENT_READONLY]

def _subagent_prompt():
    skills = "\n".join(f"- {s['name']}: {s['description']}" for s in _discover_skills()) or "(none)"
    return (
        "You are a read-only research subagent inside DeepSeek Agent.\n"
        "You cannot edit files, run shell commands, change memory/tasks, or ask the user questions.\n"
        "Investigate the task with the provided read-only tools. Read before concluding. "
        "Report findings concisely with concrete file:line references, quote only what is needed, "
        "and clearly separate verified facts from guesses. If something could not be determined, say so. "
        "Finish with a short actionable summary for the parent agent.\n"
        f"cwd: {BASE}\n"
        f"[project instructions]\n{_instructions_block()}\n"
        f"[available skills; load with skill(name=...)]\n{skills}\n"
    )

def _run_subagent(task, max_rounds=None):
    task = str(task or "").strip()
    if not task:
        return _err("ERROR: subagent task is required")
    if _stopped():
        return _err("stopped")
    try:
        limit = SUBAGENT_ROUNDS if max_rounds is None else int(max_rounds)
    except (TypeError, ValueError):
        limit = SUBAGENT_ROUNDS
    limit = max(1, min(limit, 64))
    messages = [{"role": "system", "content": _subagent_prompt()},
                {"role": "user", "content": task}]
    final = ""
    for ev, payload in run_task_events(messages, max_rounds=limit, tools=_subagent_tools()):
        if ev == "done":
            final = payload.get("content") or ""
        elif ev == "error":
            return _err(f"ERROR: subagent failed: {payload.get('message', 'unknown error')}")
    if not final.strip():
        return _err("ERROR: subagent returned no report")
    return _ok("[subagent report]\n" + _clip(final.strip(), 6000))

def run_task(messages, max_rounds=None):
    streamed = False
    md = _MDStream()
    for ev, payload in run_task_events(messages, max_rounds):
        if ev == "tool_start":
            if streamed:
                print(); streamed = False
            a = payload.get("args") or {}
            tag = a.get("path") or a.get("cmd") or a.get("pattern") or a.get("url") or ""
            _log("TOOL", _arrow() + _c(payload['name'], "w_white")
                 + (f"  {_c(str(tag)[:80], 'gray')}" if tag else ""))
        elif ev == "token":
            _STATUS["quiet"] = True
            if not streamed:
                with PRINT_LOCK:
                    sys.stdout.write(_ai_prefix_line())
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
        term_break()
        _log(level, msg)                 # 与全局日志同一套排版: 时间 | 标签 正文

    def t_token(t):
        _STATUS["quiet"] = True
        _STATUS["phase"] = "stream"
        # 只有真的吐出可见字符才打前缀: 模型决定直接调工具时首包常常是空白,
        # 以前那样会留下一行 "[DeepSeek]" 然后干等, 看着像它不说话了
        if t.strip() and not st["ai_prefix"]:
            _status_clear()                         # 先把秒表那行抹掉
            with PRINT_LOCK:
                sys.stdout.write("\n" + _ai_prefix_line())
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
                    log("TOOL", _arrow() + _c(payload['name'], "w_white")
                        + (f"  {_c(str(tag)[:80], 'gray')}" if tag else ""))
                elif ev == "tool_done":
                    res = str(payload.get("result", ""))
                    first = res.split("\n", 1)[0][:120]
                    if payload.get("ok"):
                        mark = _c("[OK]", "green", "bold")
                    else:
                        mark = _c("[ERR]", "bred", "bold")
                    log("TOOL", f"  {mark} {_c(payload['name'], 'w_white')}  "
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
            _bell()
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
_WEB_LIVE = {"server": None, "announce": None}   # 后台 Web 工作台: 服务器与地址播报

def _start_web_background(argv=()):
    """默认启动路径: 后台线程起 Web 工作台, 返回 server; 没有 web.py 或起不来时返回 None。
    地址记进 WEB_UI_URL, 横幅和提示符会显示。"""
    global WEB_UI_URL
    if not _web_available():
        return None
    try:
        import web as agent_web
    except Exception as e:
        _log("WARN", f"Web 界面模块加载失败，仅使用终端交互: {type(e).__name__}: {e}")
        return None
    started = agent_web.start_background(list(argv), quiet=True)
    if not started:
        _log("WARN", "Web 工作台没起来，仅使用终端交互")
        return None
    server, url = started
    WEB_UI_URL = url
    _WEB_LIVE["server"] = server
    _WEB_LIVE["announce"] = lambda: agent_web.announce(url, server.app.local_only,
                                                       busy=getattr(server.app, "port_bumped", None))
    return server

def _stop_web_background():
    """退出时收尾: 停轮询 + 释放端口"""
    server = _WEB_LIVE.get("server")
    if server is None:
        return
    try:
        server.stop()
    except Exception:
        pass
    _WEB_LIVE["server"] = None
    _WEB_LIVE["announce"] = None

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

def _welcome_cards():
    """首屏建议: 彩色终端排成带序号的卡片; 纯文本模式退回一行紧凑提示"""
    if PLAIN_UI or NO_COLOR:
        _log("Info".upper(), "试试: " + " | ".join(f"{i}. {label}" for i, (label, _) in enumerate(WELCOME_SUGGESTIONS, 1)))
        _log("INFO", "直接描述任务，或输入对应数字")
        return
    rule = _c("─" * min(_term_width(), 66), "w_brand_deep")
    print(rule)
    for i, (label, _prompt) in enumerate(WELCOME_SUGGESTIONS, 1):
        print(" " + _c(f"{i}", "w_brand", "bold") + "  " + _c(label, "w_white"))
    print(rule)
    _log("INFO", "输入编号选一条，也可以直接描述任务")

def _prompt_head():
    """输入框上方那行: 左 目录, 右 模型 | 工作台地址, 中间用横线拉满。放不下就只留左边"""
    left = _c("╭─ ", "w_brand_deep") + _c(_short_dir(BASE), "w_gray")
    meta = [MODEL] if MODEL else []
    if WEB_UI_URL:
        meta.append("Web " + WEB_UI_URL)
    if not meta:
        return left
    right = _c(" | ".join(meta), "gray") + _c(" ─╮", "w_brand_deep")
    gap = _term_width() - _disp_width(_strip_ansi(left)) - _disp_width(_strip_ansi(right))
    if gap < 2:
        return left
    return left + _c(" " + "─" * (gap - 2) + " ", "w_brand_deep") + right

def interactive():
    global MODEL
    disable_flow_control()
    _banner()
    if _WEB_LIVE["announce"]:
        _WEB_LIVE["announce"]()
    _welcome_cards()
    th = threading.Thread(target=_balance_async, daemon=True)
    th.start()
    th.join(1.5)   # 等一小会儿: 余额在提示符前打完, 不跟输入抢同一行
    if IS_TERMUX:
        _log("INFO", "Termux 准备: 缺 Python 时先 pkg install python; 访问共享存储前先 termux-setup-storage")
    while True:
        try:
            _balance_flush()      # 后台余额在这里落笔, 输入期间不写 stdout
            _status_clear()
            if PLAIN_UI:
                print(_c("agent ", "w_brand_deep", "bold") + _c("[" + _short_dir(BASE) + "]", "w_gray"))
                prompt_text = _c("> ", "w_pale", "bold")
            else:
                print(_prompt_head())
                prompt_text = _c("╰─", "w_brand_deep") + _c("❯ ", "w_pale", "bold")
            user = input(_rl_prompt(prompt_text))
        except EOFError:
            print(); break
        except KeyboardInterrupt:
            print()
            return 130
        if "\x13" in user:
            STOP_FLAG.set()
            user = user.replace("\x13", "")
            _log("INFO", "现在没有在跑的任务")
        user = user.strip()
        if not user:
            continue
        user = _welcome_expand(user)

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
                apply_config()
                _log("OK", f"工作目录已切换到 {BASE} [项目记忆: {AGENT_DIR}]")
            else:
                _log("ERROR", f"目录不存在: {cand}")
            continue
        if action == "undo":
            _log("OK", _undo()); continue
        if action == "import":
            scope, mode, path = _import_args(arg)
            if not path:
                _log("ERROR", "用法: /import <文件> [project|user|all] [merge|replace]")
                continue
            stats, err = memory_import_file(path, scope, mode)
            _log("OK" if stats else "ERROR", memory_import_summary(stats) if stats else err)
            continue
        if action == "export":
            scope, fmt = _export_args(arg)
            ok, info = memory_export_write(scope, fmt)
            _log("OK" if ok else "ERROR", f"记忆已导出 [{scope}/{fmt}] {info}" if ok else info)
            continue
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
            fp = _resolve(arg)
            if _deny_secret(fp):
                _log("ERROR", "拒绝读取凭据文件")
                continue
            try:
                print(_render_md_py(_read_document(fp)[0]))
            except Exception as e:
                _log("ERROR", f"读取失败: {e}")
            continue

        # 都不是 → 交给模型
        res = handle_message(user)
        if res == "busy":
            _log("WARN", "上一轮还在跑，等它结束或按 Ctrl+C 叫停")
    return 0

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
    """返回进程退出码: 0 成功 / 1 失败或未执行 / 130 用户中断

    启动形态:
      无参数          → 终端交互 + Web 工作台一起起来（有 web.py 时）
      --cli           → 只开终端
      --port 等 Web 选项 → 只开 Web 工作台
      一段文本        → 当成任务跑完就退出
    """
    global NEED_PAUSE, API_KEY
    raw_args = sys.argv[1:]
    cli_mode = bool(raw_args) and raw_args[0] == "--cli"
    if cli_mode:
        raw_args = raw_args[1:]
    if not cli_mode and raw_args and raw_args[0].startswith("-"):
        # 这些选项只对 Web 工作台有意义, 交给 web.py 独占跑
        if _web_available():
            try:
                import web as agent_web
            except Exception as e:
                _log("WARN", f"Web 界面模块加载失败，改用终端交互: {type(e).__name__}: {e}")
            else:
                return agent_web.main(raw_args)
        _log("WARN", "未找到 web.py，--port 之类的 Web 选项已忽略，进入终端交互")
        raw_args = []
    # 命令后面写什么都原样当任务交给模型, 由它判断你想干什么
    task = " ".join(raw_args).strip()
    os.makedirs(AGENT_DIR, exist_ok=True)
    write_pid()
    apply_config()
    _install_sigint()

    API_KEY = load_api_key()
    if not API_KEY:
        _log("ERROR", "未提供 API Key")
        _log("INFO", "设置 DEEPSEEK_API_KEY，或在脚本目录创建 key.txt [POSIX 权限 600]")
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
        try:
            out = run_task(messages)
        finally:
            ticker.stop()
        p, c = _usage["prompt"] - u0[0], _usage["completion"] - u0[1]
        _bell()
        if not out:
            _log("ERROR", _done_line(time.time() - t0, p, c, ok=False))
            return 1
        _log("OK", _done_line(time.time() - t0, p, c))
        return 0
    if not cli_mode:
        _start_web_background([])     # 起不来就只留终端, 不打断交互
    NEED_PAUSE = True
    try:
        return interactive()
    finally:
        _stop_web_background()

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
        pause_ok = False
        try:
            pause_ok = sys.stdin is not None and sys.stdin.isatty()
        except Exception:
            pause_ok = False
        if (NEED_PAUSE and IS_WIN and pause_ok
                and os.environ.get("AGENT_NO_PAUSE", "0") != "1"):
            try:
                input("\n按回车退出...")
            except Exception:
                pass
    sys.exit(code)
