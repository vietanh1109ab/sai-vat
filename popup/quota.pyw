"""Quota các nick: cửa sổ nhỏ xem quota còn lại của các nick ChatGPT (codex) và Antigravity (agy).

  python quota.pyw          mở cửa sổ
  python quota.pyw --once   in mỗi nick / mỗi giới hạn một dòng rồi thoát

Chỉ dùng thư viện chuẩn. Không mở file đăng nhập, không gọi lệnh đăng xuất, không tự gửi yêu cầu mạng.
"""
import ctypes, glob, json, math, os, queue, re, shutil, subprocess, sys, tempfile, threading, time
from collections import namedtuple
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
import tkinter as tk
import tkinter.font as tkfont

HERE = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_FILE = os.path.join(HERE, "accounts.json")
SETTINGS_FILE = os.path.join(HERE, "settings.json")
TITLE = "Quota các nick"
MUTEX_NAME = "Local\\SaiVatQuota"
REFRESH_MS = 10 * 60 * 1000
LOGIN_TIMEOUT = 10 * 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TASKKILL = os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe") if os.name == "nt" else "taskkill"

# colours / fonts
BG, CARD, BORDER = "#0e0e10", "#0e0e10", "#1f1f23"
TEXT, MUTED = "#f4f4f5", "#8e8e96"
NORMAL, AMBER, RED, GREY, TRACK = "#f4f4f5", "#f5b84b", "#ff5a52", "#55555d", "#2a2a2f"
F_ROW = ("Segoe UI", 9)
F_SMALL = ("Segoe UI", 8)
F_NAME = ("Segoe UI Semibold", 10)
F_BIG = ("Segoe UI Semibold", 13)
F_ICON = ("Segoe MDL2 Assets", 10)
ICON_FILE = os.path.join(HERE, "quota.ico")

Run = namedtuple("Run", "code out timed_out failed")      # failed = could not start
Limit = namedtuple("Limit", "label left reset")             # left = % remaining, reset = epoch s or None


@dataclass
class Result:
    state: str                     # "ok" | "out" (logged out) | "unknown" (could not read)
    email: str = ""
    limits: list = field(default_factory=list)
    reason: str = ""
    at: float = field(default_factory=time.time)


# ---------- child processes ----------

def kill_tree(p):
    """Kill a child and everything it started."""
    if p is None or p.poll() is not None:
        return
    try:
        subprocess.run([TASKKILL, "/F", "/T", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass


def run_cmd(cmd, env=None, timeout=40):
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", env=env, creationflags=NO_WINDOW)
    except OSError as e:
        return Run(-1, str(e), False, True)
    try:
        out, _ = p.communicate(timeout=timeout)
        return Run(p.returncode, out or "", False, False)
    except subprocess.TimeoutExpired:
        kill_tree(p)
        try:
            p.communicate(timeout=5)
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
        return Run(-1, "", True, False)


def gpt_env(home):
    env = os.environ.copy()
    env["CODEX_HOME"] = home
    return env


def agy_env(home):
    env = os.environ.copy()
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "1"
    if home:
        env["USERPROFILE"] = home.replace("/", "\\")
        env["HOME"] = home
        env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
    return env


def account_env(acc):
    return gpt_env(acc["home"]) if acc["type"] == "gpt" else agy_env(acc["home"])


# ---------- finding the CLIs (real environment, never changed) ----------

def find_agy():
    return shutil.which("agy")


def find_codex():
    """Newest codex on the machine."""
    home, local = os.path.expanduser("~"), os.environ.get("LOCALAPPDATA", "")
    found = glob.glob(os.path.join(home, ".vscode", "extensions", "openai.chatgpt-*", "bin", "*", "codex.exe"))
    if local:
        found += glob.glob(os.path.join(local, "OpenAI", "Codex", "bin", "**", "codex.exe"), recursive=True)
    if shutil.which("codex"):
        found.append(shutil.which("codex"))
    best, best_v = None, ()
    for path in dict.fromkeys(found):
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", run_cmd([path, "--version"], None, 20).out)
        v = tuple(map(int, m.groups())) if m else ()
        if v > best_v:
            best, best_v = path, v
    return best


def find_tools():
    return {"codex": find_codex(), "agy": find_agy()}


def codex_rpc(codex, env, methods, timeout=30):
    """Ask codex's own app-server (no model tokens). -> {method: reply message}, None if it could not start."""
    try:
        p = subprocess.Popen([codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                             env=env, creationflags=NO_WINDOW)
    except OSError:
        return None
    killer = threading.Timer(timeout, kill_tree, args=(p,))
    killer.daemon = True
    killer.start()
    replies = {}

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()
    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "sai-vat", "version": "1.0"}}})
        for line in p.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict) or "method" in msg:      # notifications / server requests
                continue
            mid = msg.get("id")
            if mid == 1:
                if "error" in msg:
                    break
                send({"method": "initialized"})
                for n, m in enumerate(methods, 2):
                    send({"id": n, "method": m, "params": {"refreshToken": False} if m == "account/read" else {}})
            elif isinstance(mid, int) and 2 <= mid < 2 + len(methods):
                replies[methods[mid - 2]] = msg
                if len(replies) == len(methods):
                    break
    except (OSError, ValueError):
        pass
    finally:
        killer.cancel()
        kill_tree(p)
    return replies


# ---------- parsing ----------

NET_RE = re.compile(
    r"timed? ?out|timeout|network|connection (refused|reset|closed|error|failed|aborted)|could not connect|"
    r"failed to connect|unable to connect|error sending request|dns|getaddrinfo|name resolution|unreachable|"
    r"offline|econn\w*|etimedout|enotfound|socket|tls|ssl|certificate|proxy|service unavailable|bad gateway|"
    r"\b(429|500|502|503|504)\b", re.I)
AUTH_RE = re.compile(
    r"not (signed|logged) in|logged out|signed out|unauthori[sz]ed|unauthenticated|not authenticated|\b401\b|"
    r"token (has )?expired|expired token|refresh token|session expired|please (log|sign) ?in|"
    r"re-?authenticate|login required|sign-in required", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL_RE = re.compile(r"https?://[^\s\"'<>\x1b]+")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def parse_time(v):
    """epoch seconds / milliseconds / ISO text -> epoch seconds, or None."""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, str):
        v = v.strip()
        if not v:
            return None
        if re.fullmatch(r"\d+(\.\d+)?", v):
            v = float(v)
        else:
            try:
                d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                return None
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d.timestamp()
    if isinstance(v, (int, float)):
        if v > 1e11:
            return v / 1000.0
        if v > 1e8:
            return float(v)
    return None


def login_state(r):
    """Result of a `login status` command -> "ok" | "out" | "unknown". A timeout is never "out"."""
    if r.timed_out or r.failed:
        return "unknown"
    if r.code == 0:
        return "ok"
    return "unknown" if NET_RE.search(r.out or "") else "out"


def failure_state(text):
    """A later call failed although login status said ok."""
    text = text or ""
    return "out" if AUTH_RE.search(text) and not NET_RE.search(text) else "unknown"


def reason_of(r):
    if r.timed_out:
        return "hết giờ chờ"
    if r.failed:
        return "không chạy được lệnh"
    if NET_RE.search(r.out or ""):
        return "lỗi mạng"
    return "không có số liệu"


def find_email(text):
    m = EMAIL_RE.search(text or "")
    return m.group() if m else ""


def parse_agy_usage(text):
    """`agy usage` -> [Limit], Gemini first, 5 hours before weekly."""
    found = []
    for line in (text or "").splitlines():
        cells = [c.strip() for c in ANSI_RE.sub("", line).split("\t")]
        if len(cells) < 3 or "remaining" not in " ".join(cells).lower():
            continue
        pi = next((k for k, c in enumerate(cells) if re.fullmatch(r"[\d.]+\s*%", c)), None)
        if pi is None or pi < 2:
            continue
        pct = float(cells[pi].rstrip("%").strip())
        reset = next((t for t in (parse_time(c) for c in cells[pi + 1:]) if t), None)
        model, window = cells[0].lower(), cells[1].lower()
        if model.startswith("gemini"):
            group, go = "Gemini", 0
        elif "claude" in model or "gpt" in model:
            group, go = "Claude/GPT", 1
        else:
            group, go = cells[0], 2
        if "five" in window or "5" in window or "hour" in window:
            win, wo = "5 giờ", 0
        elif "week" in window:
            win, wo = "tuần", 1
        else:
            win, wo = cells[1].replace(" Limit Remaining", ""), 2
        found.append(((go, wo, len(found)), Limit(f"{group} {win}", max(0.0, min(100.0, pct)), reset)))
    return [lim for _, lim in sorted(found, key=lambda x: x[0])]


def window_label(mins, key):
    if mins:
        if abs(mins - 300) <= 30:
            return "5 giờ"
        if abs(mins - 10080) <= 720:
            return "Tuần"
        if mins % 1440 == 0:
            return f"{mins // 1440} ngày"
        return f"{mins / 60:g} giờ"
    return "5 giờ" if key == "primary" else "Tuần"


def _first(d, *keys):
    for k in keys:
        if d.get(k) is not None:
            return d[k]
    return None


def parse_codex_limits(result, now=None):
    """Result of account/rateLimits/read -> [Limit]."""
    if not isinstance(result, dict):
        return []
    rl = result.get("rateLimits", result) if isinstance(result.get("rateLimits", result), dict) else {}
    now = time.time() if now is None else now
    out = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        used = _first(w, "usedPercent", "used_percent")
        if not isinstance(used, (int, float)) or isinstance(used, bool):
            continue
        reset = parse_time(_first(w, "resetsAt", "resets_at", "resetAt", "reset_at"))
        if reset is None:
            secs = _first(w, "resetsInSeconds", "resets_in_seconds")
            if isinstance(secs, (int, float)) and not isinstance(secs, bool):
                reset = now + secs
        mins = _first(w, "windowDurationMins", "window_minutes", "windowMinutes")
        mins = mins if isinstance(mins, (int, float)) and not isinstance(mins, bool) else None
        out.append(Limit(window_label(mins, key), max(0.0, min(100.0, 100.0 - used)), reset))
    return out


def parse_codex_email(result):
    """Result of account/read -> email or ""."""
    def walk(o, depth=0):
        if depth > 4:
            return ""
        if isinstance(o, dict):
            e = o.get("email")
            if isinstance(e, str) and EMAIL_RE.fullmatch(e.strip()):
                return e.strip()
            for v in o.values():
                r = walk(v, depth + 1)
                if r:
                    return r
        return ""
    return walk(result)


# ---------- checking one account ----------

def check_gpt(acc, codex, run=run_cmd, rpc=codex_rpc, *, include_email=True):
    if not codex:
        return Result("unknown", reason="không tìm thấy codex")
    env = gpt_env(acc["home"])
    r = run([codex, "login", "status"], env, 30)
    state = login_state(r)
    if state != "ok":
        return Result(state, reason="" if state == "out" else reason_of(r))
    methods = ["account/rateLimits/read"]
    if include_email:
        methods.append("account/read")
    replies = rpc(codex, env, methods, 30)
    if not replies:
        return Result("unknown", reason="hết giờ chờ")
    acc_reply = replies.get("account/read") or {}
    email = parse_codex_email(acc_reply.get("result"))
    rl = replies.get("account/rateLimits/read")
    if rl is None:
        return Result("unknown", email, reason="hết giờ chờ")
    if "error" in rl:
        text = json.dumps(rl.get("error"), ensure_ascii=False)
        state = failure_state(text)
        return Result(state, email, reason="" if state == "out" else
                      ("lỗi mạng" if NET_RE.search(text) else "không có số liệu"))
    limits = parse_codex_limits(rl.get("result"))
    if not limits:
        return Result("unknown", email, reason="không có số liệu")
    return Result("ok", email, limits)


def check_agy(acc, agy, run=run_cmd, *, include_email=True):
    if not agy:
        return Result("unknown", reason="không tìm thấy agy")
    env = agy_env(acc["home"])
    r = run([agy, "login", "--status"], env, 40)
    state = login_state(r)
    if state != "ok":
        return Result(state, reason="" if state == "out" else reason_of(r))
    email = find_email(r.out) if include_email else ""
    u = run([agy, "usage"], env, 60)
    limits = [] if (u.timed_out or u.failed) else parse_agy_usage(u.out)
    if limits:
        return Result("ok", email, limits)
    state = "unknown" if (u.timed_out or u.failed) else failure_state(u.out)
    return Result(state, email, reason="" if state == "out" else reason_of(u))


def check_account(acc, tools, *, include_email=True):
    try:
        if acc["type"] == "gpt":
            return check_gpt(acc, tools.get("codex"), include_email=include_email)
        return check_agy(acc, tools.get("agy"), include_email=include_email)
    except Exception:          # never let one account break the loop
        return Result("unknown", reason="lỗi không rõ")


# ---------- display helpers ----------

def bar_color(left):
    if left > 40:
        return NORMAL
    if left >= 15:
        return AMBER
    return RED


def fmt_clock(ts, now=None):
    t = datetime.fromtimestamp(ts)
    n = datetime.fromtimestamp(time.time() if now is None else now)
    s = t.strftime("%H:%M")
    return s if t.date() == n.date() else s + t.strftime(" %d/%m")


def limit_text(lim, now=None):
    s = f"còn {int(round(lim.left))}%"
    if lim.reset:
        s += f" · có lại {fmt_clock(lim.reset, now)}"
    return s


POOL_RE = re.compile(r"\s*(5 giờ|tuần)$", re.I)


def pools(limits):
    """Group limits that share one quota: [(pool name, [limits])], e.g. Gemini 5 giờ + Gemini tuần."""
    out = {}
    for lim in limits:
        out.setdefault(POOL_RE.sub("", lim.label), []).append(lim)
    return list(out.items())


def tightest(limits):
    """The limit that really decides how much is left; on a tie the one that comes back last."""
    return min(limits, key=lambda l: (round(l.left), -(l.reset or 0)))


def short_label(lim):
    m = POOL_RE.search(lim.label)
    return m.group(1).capitalize() if m else lim.label


def find_duplicates(accounts, emails):
    """{index: name of the earlier account of the same type with the same email}"""
    seen, dup = {}, {}
    for i, a in enumerate(accounts):
        e = (emails.get(i) or "").strip().lower()
        if not e:
            continue
        key = (a["type"], e)
        if key in seen:
            dup[i] = accounts[seen[key]]["name"]
        else:
            seen[key] = i
    return dup


def better_url(old, new):
    """Prefer the real sign-in page over a localhost callback address."""
    def local(u):
        return bool(re.match(r"https?://(localhost|127\.0\.0\.1)[:/]", u or ""))
    new = (new or "").rstrip(".,;)]")
    if not new:
        return old
    if not old or (local(old) and not local(new)):
        return new
    return old


def once_lines(acc, res, dup=None, now=None):
    tail = f" | Trùng nick với {dup}" if dup else ""
    name = acc["name"]
    if res.state == "ok":
        return [f"{name} | {lim.label} | còn {int(round(lim.left))}%"
                + (f" | có lại {fmt_clock(lim.reset, now)}" if lim.reset else "") + tail for lim in res.limits]
    if res.state == "out":
        return [f"{name} | Bị đăng xuất{tail}"]
    return [f"{name} | Chưa đọc được, thử lại sau" + (f" ({res.reason})" if res.reason else "") + tail]


# ---------- files ----------

def detect_accounts():
    accounts = []
    if os.path.isdir(os.path.expanduser("~/.codex")):
        accounts.append({"type": "gpt", "name": "ChatGPT", "home": "~/.codex"})
    if find_agy():
        accounts.append({"type": "agy", "name": "Antigravity", "home": ""})
    return accounts


def load_config(path=ACCOUNTS_FILE):
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {"attach": "both", "accounts": detect_accounts()}
        with open(path, "x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
    attach = "both"
    if isinstance(data, dict):
        attach = data.get("attach", "both")
        data = data.get("accounts")
    if attach not in ("both", "claude", "chatgpt", "agy"):
        raise ValueError("attach cần là both, claude, chatgpt hoặc agy")
    if not isinstance(data, list):
        raise ValueError("accounts phải là một danh sách")
    out = []
    for a in data:
        if not isinstance(a, dict) or a.get("type") not in ("gpt", "agy") or not a.get("name"):
            raise ValueError("Mỗi tài khoản cần name và type (gpt hoặc agy)")
        home = a.get("home") or ("~/.codex" if a["type"] == "gpt" else "")
        if not isinstance(home, str):
            raise ValueError("home cần là đường dẫn")
        out.append({"name": str(a["name"]), "type": a["type"],
                    "home": os.path.normpath(os.path.expanduser(home)) if home else ""})
    return attach, out


def load_accounts(path=ACCOUNTS_FILE):
    return load_config(path)[1]


def _write_json_atomic(path, data, *, indent=None, trailing_newline=False):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            if trailing_newline:
                f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _norm_home(acc):
    home = acc.get("home") or ("~/.codex" if acc.get("type") == "gpt" else "")
    return os.path.normcase(os.path.normpath(os.path.expanduser(home))) if home else ""


def account_key(acc):
    return f"{acc['type']}:{_norm_home(acc)}"


def known_email(settings, acc):
    emails = settings.get("emails") if isinstance(settings, dict) else None
    if not isinstance(emails, dict):
        return ""
    val = emails.get(account_key(acc))
    return val.strip() if isinstance(val, str) else ""


def remember_email(settings, acc, email, path=SETTINGS_FILE):
    email = (email or "").strip()
    if not email or not isinstance(settings, dict):
        return False
    emails = settings.get("emails")
    if not isinstance(emails, dict):
        emails = {}
        settings["emails"] = emails
    key = account_key(acc)
    if emails.get(key) == email:
        return False
    emails[key] = email
    if path is not None:
        save_settings(settings, path)
    return True


def _same_account(raw, acc):
    return (isinstance(raw, dict)
            and raw.get("type") == acc.get("type")
            and str(raw.get("name", "")) == str(acc.get("name", ""))
            and _norm_home(raw) == _norm_home(acc))


def remove_account_from_config(acc, path=ACCOUNTS_FILE, index=None):
    """Remove one entry from accounts.json safely; keep other keys and never touch login folders."""
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    items = data.get("accounts") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("accounts phải là một danh sách")
    pos = None
    if index is not None and 0 <= index < len(items) and _same_account(items[index], acc):
        pos = index
    else:
        pos = next((k for k, item in enumerate(items) if _same_account(item, acc)), None)
    if pos is None:
        matches = [k for k, item in enumerate(items)
                   if isinstance(item, dict) and item.get("type") == acc.get("type")
                   and _norm_home(item) == _norm_home(acc)]
        if len(matches) == 1:
            pos = matches[0]
    if pos is None:
        return False
    del items[pos]
    _write_json_atomic(path, data, indent=2, trailing_newline=True)
    return True


def load_settings(path=SETTINGS_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d, path=SETTINGS_FILE):
    try:
        _write_json_atomic(path, d)
    except OSError:
        pass


# ---------- Windows bits ----------

_MUTEX = None


def single_instance():
    """True if we are the first copy; otherwise bring up the first window and return False."""
    global _MUTEX
    if os.name != "nt":
        return True
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        _MUTEX = k32.CreateMutexW(None, False, MUTEX_NAME)
        if not _MUTEX or ctypes.get_last_error() != 183:     # ERROR_ALREADY_EXISTS
            return True
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.FindWindowW.restype = wintypes.HWND
        u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        hwnd = u32.FindWindowW("TkTopLevel", TITLE) or u32.FindWindowW(None, TITLE)
        if hwnd:
            u32.ShowWindow(hwnd, 9 if u32.IsIconic(hwnd) else 5)
            u32.SetForegroundWindow(hwnd)
        return False
    except Exception:
        return True


def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]


def flash_window(hwnd):
    try:
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 3 | 12, 6, 0)   # FLASHW_ALL | FLASHW_TIMERNOFG
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
    except Exception:
        pass


def on_screen(x, y):
    try:
        m = ctypes.windll.user32.GetSystemMetrics
        vx, vy, vw, vh = m(76), m(77), m(78), m(79)
        return vx - 50 <= x <= vx + vw - 100 and vy - 10 <= y <= vy + vh - 60
    except Exception:
        return False


# ---------- drawing (smooth rings without any extra library) ----------

def _rgb(c):
    return tuple(int(c[k:k + 2], 16) for k in (1, 3, 5))


def _seg(x, y, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / ((dx * dx + dy * dy) or 1)))
    return math.hypot(x - ax - t * dx, y - ay - t * dy)


def _glyph(kind, x, y, r):
    """Coverage 0..1 of the centre icon at (x, y), r = its radius."""
    if kind == "spark":                       # Gemini
        hit = 0
        for i in range(4):
            for j in range(4):
                u, v = abs(x + (i - 1.5) / 4), abs(y + (j - 1.5) / 4)
                hit += math.sqrt(u) + math.sqrt(v) <= math.sqrt(r * 1.15)
        return hit / 16
    if kind == "burst":                       # Claude/GPT inside Antigravity
        d = min(_seg(x, y, -r * math.cos(a), -r * math.sin(a), r * math.cos(a), r * math.sin(a))
                for a in (math.pi * k / 4 for k in range(4))) - r * 0.11
    else:                                     # ChatGPT: rounded diamond
        u, v = abs(x + y) / math.sqrt(2), abs(x - y) / math.sqrt(2)
        half, rad = r * 0.72, r * 0.2
        qx, qy = u - half + rad, v - half + rad
        d = math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - rad
    return max(0.0, min(1.0, 0.5 - d))


def ring_ppm(size, left, color, kind, icon, bg=BG, dashed=False):
    """PPM image: a ring filled clockwise from the top to left %, with an icon in the middle."""
    c, w = size / 2, size * 0.085
    rad = c - w / 2 - 0.5
    frac = max(0.0, min(1.0, left / 100))
    end = 2 * math.pi * frac
    tip = (rad * math.sin(end), -rad * math.cos(end))
    cb, ct, cc, ci = _rgb(bg), _rgb(GREY if dashed else TRACK), _rgb(color), _rgb(icon)
    out = bytearray()
    for py in range(size):
        for px in range(size):
            x, y = px + 0.5 - c, py + 0.5 - c
            band = abs(math.hypot(x, y) - rad) - w / 2
            ang = math.atan2(x, -y) % (2 * math.pi)
            track = max(0.0, min(1.0, 0.5 - band))
            if dashed and (ang * 14 / (2 * math.pi)) % 1 > 0.5:
                track = 0.0
            arc = 0.0
            if frac > 0 and not dashed:
                d = band if ang <= end else min(math.hypot(x, y + rad), math.hypot(x - tip[0], y - tip[1])) - w / 2
                arc = max(0.0, min(1.0, 0.5 - d))
            g = _glyph(kind, x, y, size * 0.17) if abs(x) < c / 2 and abs(y) < c / 2 else 0.0
            for k in range(3):
                v = cb[k] + (ct[k] - cb[k]) * track
                v += (cc[k] - v) * arc
                v += (ci[k] - v) * g
                out.append(int(v + 0.5))
    return b"P6 %d %d 255\n" % (size, size) + bytes(out)


def dark_title_bar(root):
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        for attr, val in ((20, 1), (35, 0x100E0E)):      # dark mode, caption colour (BGR)
            v = ctypes.c_int(val)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(v), 4)
    except Exception:
        pass


# ---------- window ----------

class Login:
    def __init__(self, idx, proc, token=None):
        self.idx, self.proc, self.token, self.url = idx, proc, token, None
        self.cancelled = self.timed_out = False
        self.timer = None


class App:
    include_email = True

    def __init__(self, root, accounts, settings, *, accounts_path=ACCOUNTS_FILE, settings_path=SETTINGS_FILE):
        self.root, self.accounts, self.settings = root, accounts, settings
        self.accounts_path, self.settings_path = accounts_path, settings_path
        self.out, self.jobs = queue.Queue(), queue.Queue()
        self.results, self.good, self.notes, self.was_in, self.dups, self._emails = {}, {}, {}, {}, {}, {}
        self.busy, self.pending = set(), set()
        self._seq = 0
        self._tokens = [self._new_token() for _ in accounts]
        self.confirm_remove, self.confirm_error = None, ""
        self.login, self.tools, self.updated, self._pos_job = None, None, None, None
        self.s = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self.topmost = tk.BooleanVar(value=bool(settings.get("topmost")))
        self._build()
        x, y = settings.get("x"), settings.get("y")
        if isinstance(x, int) and isinstance(y, int) and on_screen(x, y):
            root.geometry(f"+{x}+{y}")
        root.attributes("-topmost", self.topmost.get())
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Configure>", self._moved)
        threading.Thread(target=self._worker, daemon=True).start()
        self.refresh_all()
        root.after(REFRESH_MS, self._auto)
        root.after(150, self._poll)

    def _new_token(self):
        self._seq = getattr(self, "_seq", 0) + 1
        return self._seq

    def _ensure_tokens(self):
        tokens = getattr(self, "_tokens", None)
        if tokens is None or len(tokens) != len(self.accounts):
            self._tokens = [self._new_token() for _ in self.accounts]
        return self._tokens

    def _token_at(self, i):
        return self._ensure_tokens()[i]

    def _index_of(self, token):
        try:
            return self._ensure_tokens().index(token)
        except ValueError:
            return None

    def account_email(self, i):
        acc = self.accounts[i]
        res, good = self.results.get(i), self.good.get(i)
        return ((res and res.email) or known_email(self.settings, acc) or (good and good.email) or "").strip()

    def px(self, v):
        return int(round(v * self.s))

    def _build(self):
        r = self.root
        r.title(TITLE)
        r.configure(bg=BG)
        r.resizable(False, False)
        try:
            r.iconbitmap(ICON_FILE)
        except tk.TclError:
            pass
        dark_title_bar(r)
        self.rings, self.hover = {}, None
        pad = self.px(14)
        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", padx=pad, pady=(self.px(6), self.px(4)))
        status = "Đang đọc…" if self.accounts else "Chưa có tài khoản. Xem accounts.json"
        self.lbl_time = tk.Label(head, text=status, font=F_SMALL, bg=BG, fg=MUTED)
        self.lbl_time.pack(side="left")
        self.btn_pin = self._icon(head, "\ue718", self._flip_top)
        self.btn_pin.pack(side="right")
        self._icon(head, "\ue72c", self.refresh_all).pack(side="right", padx=(0, self.px(6)))
        self._paint_pin()
        tk.Frame(r, bg=BG, width=self.px(310), height=1).pack()
        self.body = tk.Frame(r, bg=BG)
        self.body.pack(fill="x")
        self._rebuild_cards()
        tk.Frame(r, bg=BG, height=self.px(4)).pack()
        self.render_all()

    def _rebuild_cards(self):
        for w in self.body.winfo_children():
            w.destroy()
        self.cards = []
        pad = self.px(14)
        for i in range(len(self.accounts)):
            tk.Frame(self.body, bg=BORDER, height=1).pack(fill="x", padx=pad)
            c = tk.Frame(self.body, bg=CARD)
            c.pack(fill="x", padx=pad, pady=self.px(4))
            c.bind("<Enter>", lambda e, i=i: self._hover(i))
            c.bind("<Leave>", lambda e, i=i: self._unhover(i))
            self.cards.append(c)

    def _icon(self, parent, glyph, cmd):
        return tk.Button(parent, text=glyph, command=cmd, font=F_ICON, bg=BG, fg=MUTED, activebackground=BG,
                         activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0, cursor="hand2",
                         padx=self.px(4), pady=self.px(2))

    def _flip_top(self):
        self.topmost.set(not self.topmost.get())
        self._toggle_top()
        self._paint_pin()

    def _paint_pin(self):
        on = self.topmost.get()
        self.btn_pin.config(text="\ue840" if on else "\ue718", fg=TEXT if on else MUTED)

    def _hover(self, i):          # the header shows whose account this is
        self.hover = i
        self._header()

    def _unhover(self, i):
        if i >= len(self.cards):
            self.hover = None
            self._header()
            return
        w = self.root.winfo_containing(*self.root.winfo_pointerxy())
        if self.hover == i and not (w and str(w).startswith(str(self.cards[i]))):
            self.hover = None
            self._header()

    def _button(self, parent, text, cmd, primary=True, state="normal", danger=False):
        if danger:
            bg, fg, abg = RED, TEXT, "#e04c45"
        elif primary:
            bg, fg, abg = TEXT, BG, "#d4d4d8"
        else:
            bg, fg, abg = "#26262b", TEXT, "#35353b"
        return tk.Button(parent, text=text, command=cmd, font=F_SMALL, bg=bg, fg=fg, activebackground=abg,
                         activeforeground=fg, relief="flat", bd=0, padx=self.px(9), pady=self.px(2),
                         cursor="hand2", state=state, disabledforeground="#77777f")

    def ask_remove(self, i):
        if 0 <= i < len(self.accounts):
            self.confirm_remove = self._token_at(i)
            self.confirm_error = ""
            self.render_all()

    def cancel_remove(self):
        if self.confirm_remove is not None or self.confirm_error:
            self.confirm_remove = None
            self.confirm_error = ""
            self.render_all()

    def remove_account(self, idx):
        if not (0 <= idx < len(self.accounts)):
            return False
        tokens = self._ensure_tokens()
        acc, token = self.accounts[idx], tokens[idx]
        try:
            remove_account_from_config(acc, getattr(self, "accounts_path", ACCOUNTS_FILE), index=idx)
        except (OSError, ValueError):
            self.confirm_remove = token
            self.confirm_error = "Không lưu được accounts.json."
            self.render_all()
            return False
        if self.login and (self.login.token == token or (self.login.token is None and self.login.idx == idx)):
            lg = self.login
            self.login = None
            lg.cancelled = True
            if lg.timer:
                lg.timer.cancel()
            threading.Thread(target=kill_tree, args=(lg.proc,), daemon=True).start()
        del self.accounts[idx]
        del tokens[idx]
        shift_map = lambda d: {(k - 1 if k > idx else k): v for k, v in d.items() if k != idx}
        shift_set = lambda s: {(k - 1 if k > idx else k) for k in s if k != idx}
        self.results = shift_map(self.results)
        self.good = shift_map(self.good)
        self.notes = shift_map(self.notes)
        self.was_in = shift_map(self.was_in)
        self.dups = shift_map(self.dups)
        self._emails = shift_map(getattr(self, "_emails", {}))
        self.busy = shift_set(self.busy)
        self.pending = shift_set(self.pending)
        if self.login:
            self.login.idx = self._index_of(self.login.token) if self.login.token is not None else (
                self.login.idx - 1 if self.login.idx > idx else self.login.idx
            )
        if self.confirm_remove == token:
            self.confirm_remove = None
        self.confirm_error = ""
        if self.hover is not None:
            if self.hover == idx:
                self.hover = None
            elif self.hover > idx:
                self.hover -= 1
        if not self.pending and self.accounts and self.results and self.updated is None:
            self.updated = time.time()
        self._after_remove()
        return True

    def _after_remove(self):
        self._rebuild_cards()
        self.render_all()
        self._header()

    # ----- rendering -----

    def render_all(self):
        emails = {i: self.account_email(i) for i in range(len(self.accounts))}
        self.dups = find_duplicates(self.accounts, emails)
        self._emails = emails
        for i in range(len(self.accounts)):
            self.render(i)

    def _ring(self, left, color, kind, icon=TEXT, dashed=False):
        key = (round(left), color, kind, icon, dashed)
        if key not in self.rings:
            self.rings[key] = tk.PhotoImage(master=self.root, data=ring_ppm(self.px(36), *key[:4], dashed=dashed))
        return self.rings[key]

    def _row(self, card, ring, name, extra, sub, sub_fg=MUTED):
        """One line: ring, name and small text. Returns the frame for what goes on the right."""
        f = tk.Frame(card, bg=CARD)
        f.pack(fill="x", pady=self.px(5))
        tk.Label(f, image=ring, bg=CARD, bd=0).pack(side="left", padx=(0, self.px(12)))
        right = tk.Frame(f, bg=CARD)
        right.pack(side="right")
        mid = tk.Frame(f, bg=CARD)
        mid.pack(side="left", fill="x", expand=True)
        top = tk.Frame(mid, bg=CARD)
        top.pack(anchor="w")
        tk.Label(top, text=name, font=F_NAME, bg=CARD, fg=TEXT, bd=0, pady=0).pack(side="left")
        if extra:
            tk.Label(top, text=extra, font=F_ROW, bg=CARD, fg=MUTED, bd=0, pady=0).pack(side="left", padx=(self.px(5), 0))
        tk.Label(mid, text=sub, font=F_SMALL, bg=CARD, fg=sub_fg, bd=0, pady=0).pack(anchor="w")
        return right

    def _kind(self, acc, pool):
        return "diamond" if acc["type"] == "gpt" else ("burst" if "claude" in pool.lower() else "spark")

    def _quota_rows(self, card, acc, limits, live, note, note_fg):
        for pool, lims in pools(limits):
            lim = tightest(lims)
            color = bar_color(lim.left) if live else GREY
            sub = "  ·  ".join(f"{short_label(l)} {int(round(l.left))}%" for l in lims)
            right = self._row(card, self._ring(lim.left, color, self._kind(acc, pool), TEXT if live else GREY),
                              acc["name"], pool, note or sub, note_fg if note else MUTED)
            tk.Label(right, text=f"{int(round(lim.left))}%", font=F_BIG, bg=CARD, bd=0, pady=0,
                     fg=color if live else MUTED).pack(anchor="e")
            when = f"có lại {fmt_clock(lim.reset)}" if lim.reset and round(lim.left) < 100 else ""
            if when:
                tk.Label(right, text=when, font=F_SMALL, bg=CARD, fg=MUTED, bd=0, pady=0).pack(anchor="e")
            note = ""                         # say it once per account

    def render(self, i):
        card = self.cards[i]
        for w in card.winfo_children():
            w.destroy()
        acc, res, good = self.accounts[i], self.results.get(i), self.good.get(i)
        email = self.account_email(i)
        email_line = email or "Chưa rõ email"
        if self.confirm_remove is not None and self.confirm_remove == self._token_at(i):
            box = tk.Frame(card, bg=CARD)
            box.pack(fill="x", pady=self.px(4))
            tk.Label(box, text=f"Xóa {acc['name']} khỏi danh sách?", font=F_NAME, bg=CARD, fg=TEXT,
                     bd=0, pady=0).pack(anchor="w")
            tk.Label(box, text=f"{email_line} · Chỉ gỡ khỏi accounts.json, không đăng xuất.",
                     font=F_SMALL, bg=CARD, fg=MUTED, bd=0, pady=0).pack(anchor="w", pady=(self.px(2), 0))
            if self.confirm_error:
                tk.Label(box, text=self.confirm_error, font=F_SMALL, bg=CARD, fg=RED,
                         bd=0, pady=0).pack(anchor="w", pady=(self.px(2), 0))
            btns = tk.Frame(box, bg=CARD)
            btns.pack(anchor="e", pady=(self.px(6), 0))
            self._button(btns, "Xóa", lambda i=i: self.remove_account(i), danger=True).pack(side="left", padx=(0, self.px(6)))
            self._button(btns, "Hủy", self.cancel_remove, primary=False).pack(side="left")
            return
        meta = tk.Frame(card, bg=CARD)
        meta.pack(fill="x", pady=(self.px(2), 0))
        tk.Label(meta, text=email_line, font=F_SMALL, bg=CARD, fg=MUTED, bd=0, pady=0).pack(side="left")
        tk.Button(meta, text="Xóa", command=lambda i=i: self.ask_remove(i), font=F_SMALL, bg=CARD, fg=MUTED,
                  activebackground=CARD, activeforeground=RED, relief="flat", bd=0, highlightthickness=0,
                  cursor="hand2", padx=self.px(2), pady=0).pack(side="right")
        kind = self._kind(acc, "")
        lg = self.login if self.login and self.login.idx == i else None
        if lg:
            sub = f"Đăng nhập bằng {email}" if email else "Đang chờ đăng nhập…"
            right = self._row(card, self._ring(0, GREY, kind, dashed=True), acc["name"], "", sub)
            b = self._button(right, "Chép link", None, primary=False, state="normal" if lg.url else "disabled")
            b.configure(command=lambda b=b: self.copy_link(b))
            b.pack(side="left", padx=(0, self.px(5)))
            self._button(right, "Hủy", self.cancel_login, primary=False).pack(side="left")
        elif res is None:
            for pool in ([""] if acc["type"] == "gpt" else ["Gemini", "Claude/GPT"]):
                self._row(card, self._ring(0, GREY, self._kind(acc, pool), GREY), acc["name"], pool, "Đang đọc…")
        elif res.state == "ok":
            dup = self.dups.get(i)
            self._quota_rows(card, acc, res.limits, True, f"Trùng nick với {dup}" if dup else "", AMBER)
        elif res.state == "out":
            right = self._row(card, self._ring(0, GREY, kind, GREY, True), acc["name"], "",
                              self.notes.get(i) or "Bị đăng xuất", RED)
            self._button(right, "Đăng nhập", lambda i=i: self.start_login(i),
                         state="disabled" if self.login else "normal").pack()
        elif good:
            self._quota_rows(card, acc, good.limits, False, f"Chưa đọc được, số lúc {fmt_clock(good.at)}", MUTED)
        else:
            self._row(card, self._ring(0, GREY, kind, GREY), acc["name"], "", "Chưa đọc được, thử lại sau")

    # ----- background work -----

    def refresh_all(self):
        if not self.accounts:
            return
        self.jobs.put(("tools", {a["type"] for a in self.accounts}))
        for i in range(len(self.accounts)):
            self.refresh_one(i)
        self._header()

    def refresh_one(self, i):
        if i not in self.pending and 0 <= i < len(self.accounts):
            self.pending.add(i)
            self.jobs.put(("check", self._token_at(i), dict(self.accounts[i])))

    def _auto(self):
        self.refresh_all()
        self.root.after(REFRESH_MS, self._auto)

    def _worker(self):            # background thread: no tkinter here
        while True:
            job = self.jobs.get()
            if job[0] == "tools":
                types = job[1]
                need = (("codex",) if "gpt" in types else ()) + (("agy",) if "agy" in types else ())
                if not self.tools or any(not self.tools.get(k) for k in need):
                    try:
                        tools = dict(self.tools or {})
                        if "gpt" in types and not tools.get("codex"):
                            tools["codex"] = find_codex()
                        if "agy" in types and not tools.get("agy"):
                            tools["agy"] = find_agy()
                        self.tools = tools
                    except Exception:
                        self.tools = self.tools or {}
                continue
            _, token, acc = job
            self.out.put(("busy", token))
            res = check_account(acc, self.tools or {}, include_email=self.include_email)
            self.out.put(("result", token, res))

    def _poll(self):
        try:
            while True:
                msg = self.out.get_nowait()
                try:
                    self._handle(msg)
                except Exception:
                    pass
        except queue.Empty:
            pass
        self.root.after(150, self._poll)

    def _handle(self, msg):
        kind = msg[0]
        if kind == "busy":
            i = self._index_of(msg[1])
            if i is None:
                return
            self.busy.add(i)
            self.render(i)
        elif kind == "result":
            token, res = msg[1], msg[2]
            i = self._index_of(token)
            if i is None:
                return
            self.busy.discard(i)
            self.pending.discard(i)
            self.results[i] = res
            if res.email:
                remember_email(self.settings, self.accounts[i], res.email, getattr(self, "settings_path", SETTINGS_FILE))
            if res.state == "ok":
                self.good[i] = res
                self.notes.pop(i, None)
                self.was_in[i] = True
            elif res.state == "out":
                if self.was_in.get(i):
                    self._alert()
                self.was_in[i] = False
            if not self.pending:
                self.updated = time.time()
            self.render_all()
            self._header()
        elif kind == "url":
            lg = msg[1]
            if lg is self.login:
                i = self._index_of(lg.token) if lg.token is not None else lg.idx
                if i is None or not (0 <= i < len(self.accounts)):
                    return
                lg.idx = i
                old = lg.url
                lg.url = better_url(lg.url, msg[2])
                if lg.url != old:
                    self.render(i)
        elif kind == "login_done":
            self._login_done(msg[1], msg[2])

    def _header(self):
        email = self._emails.get(self.hover) if self.hover is not None else ""
        if email:
            self.lbl_time.config(text=email)
        elif not self.accounts:
            self.lbl_time.config(text="Chưa có tài khoản. Xem accounts.json")
        elif self.pending:
            self.lbl_time.config(text="Đang đọc…")
        elif self.updated:
            self.lbl_time.config(text=f"Cập nhật lúc {fmt_clock(self.updated)}")

    def _alert(self):
        r = self.root
        try:
            if r.state() in ("iconic", "withdrawn"):
                r.deiconify()
            r.lift()
            r.attributes("-topmost", True)
            r.after(500, lambda: r.attributes("-topmost", self.topmost.get()))
            flash_window(int(r.wm_frame(), 16))
        except Exception:
            pass

    # ----- login -----

    def start_login(self, i):
        if self.login or not (0 <= i < len(self.accounts)):
            return
        acc = self.accounts[i]
        exe = (self.tools or {}).get("codex" if acc["type"] == "gpt" else "agy")
        if not exe:
            self.notes[i] = "Không tìm thấy công cụ đăng nhập."
            self.render(i)
            return
        try:
            p = subprocess.Popen([exe, "login"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                 env=account_env(acc), creationflags=NO_WINDOW)
        except OSError:
            self.notes[i] = "Không mở được lệnh đăng nhập."
            self.render(i)
            return
        lg = Login(i, p, self._token_at(i))

        def on_timeout():
            lg.timed_out = True
            kill_tree(p)
        lg.timer = threading.Timer(LOGIN_TIMEOUT, on_timeout)
        lg.timer.daemon = True
        lg.timer.start()
        self.login = lg
        self.notes.pop(i, None)
        threading.Thread(target=self._login_thread, args=(lg,), daemon=True).start()
        self.render_all()

    def _login_thread(self, lg):  # background thread: reads output, keeps only the link
        try:
            for line in lg.proc.stdout:
                for u in URL_RE.findall(ANSI_RE.sub("", line)):
                    self.out.put(("url", lg, u))
        except (OSError, ValueError):
            pass
        try:
            code = lg.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            kill_tree(lg.proc)
            code = -1
        lg.timer.cancel()
        self.out.put(("login_done", lg, code))

    def _login_done(self, lg, code):
        if lg is not self.login:
            return
        self.login = None
        i = self._index_of(lg.token) if lg.token is not None else lg.idx
        if i is None or not (0 <= i < len(self.accounts)):
            self.render_all()
            return
        if lg.cancelled:
            pass
        elif lg.timed_out:
            self.notes[i] = "Quá 10 phút, chưa đăng nhập xong."
        elif code == 0:
            self.refresh_one(i)
            self._header()
        else:
            self.notes[i] = "Đăng nhập chưa thành công, hãy thử lại."
        self.render_all()

    def copy_link(self, button):
        if self.login and self.login.url:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.login.url.replace("prompt=consent&", "prompt=select_account%20consent&"))  # let the user pick the account
            button.config(text="Đã chép")
            self.root.after(1500, lambda: button.winfo_exists() and button.config(text="Chép link"))

    def cancel_login(self):
        lg = self.login
        if lg:
            lg.cancelled = True
            threading.Thread(target=kill_tree, args=(lg.proc,), daemon=True).start()

    # ----- settings -----

    def _toggle_top(self):
        self.root.attributes("-topmost", self.topmost.get())
        self.settings["topmost"] = self.topmost.get()
        save_settings(self.settings, getattr(self, "settings_path", SETTINGS_FILE))

    def _moved(self, event):
        if event.widget is self.root:
            if self._pos_job:
                self.root.after_cancel(self._pos_job)
            self._pos_job = self.root.after(1000, self._save_pos)

    def _save_pos(self):
        self._pos_job = None
        try:
            if self.root.state() != "normal":
                return
            m = re.match(r"^\d+x\d+\+(-?\d+)\+(-?\d+)$", self.root.geometry())
            if m:
                x, y = int(m.group(1)), int(m.group(2))
                if (x, y) != (self.settings.get("x"), self.settings.get("y")):
                    self.settings.update(x=x, y=y)
                    save_settings(self.settings, getattr(self, "settings_path", SETTINGS_FILE))
        except tk.TclError:
            pass

    def close(self):
        if self.login:
            kill_tree(self.login.proc)
        self._save_pos()
        self.settings["topmost"] = self.topmost.get()
        save_settings(self.settings, getattr(self, "settings_path", SETTINGS_FILE))
        self.root.destroy()


# ---------- entry points ----------

def run_once():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    try:
        accounts = load_accounts()
    except (OSError, ValueError) as e:
        print(f"Không đọc được accounts.json: {e}")
        return 2
    if not accounts:
        print("Chưa có tài khoản. Xem accounts.json")
        return 0
    tools = find_tools()
    emails = {}
    for i, acc in enumerate(accounts):
        res = check_account(acc, tools)
        if res.email:
            emails[i] = res.email
        dup = find_duplicates(accounts[:i + 1], emails).get(i)
        for line in once_lines(acc, res, dup):
            print(line, flush=True)
    return 0


def main():
    if "--once" in sys.argv[1:]:
        return run_once()
    if not single_instance():
        return 0
    set_dpi_aware()
    try:                          # own taskbar icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SaiVatQuota")
    except Exception:
        pass
    root = tk.Tk()
    try:
        accounts = load_accounts()
    except (OSError, ValueError) as e:
        from tkinter import messagebox
        root.withdraw()
        messagebox.showerror(TITLE, f"Không đọc được accounts.json:\n{e}")
        return 2
    App(root, accounts, load_settings())
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
