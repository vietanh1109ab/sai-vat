"""Run agy or codex workers for Claude Code, ChatGPT/Codex or Antigravity.

  delegate.py run --level easy|normal|hard|design|review --dir D [--write] [--verify CMD] < brief
        checks quota, picks the worker and model, runs it, runs the checks, shows the diff if short
  delegate.py run --continue RUN_ID < feedback      same worker, same conversation, same options
  delegate.py check | models | undo RUN_ID

Exit 0 done, 1 worker or check failed, 3 nobody available.
Logs, diff and snapshots go under delegate-runs in the main agent's home.
"""
import argparse, difflib, fnmatch, glob, hashlib, json, os, re, shutil, subprocess, sys, threading, time
from pathlib import Path


def resolved_path(path):
    path = Path(path).resolve()
    # Windows preserves the extended-length prefix even for the same directory.
    if os.name == "nt" and str(path).startswith("\\\\?\\"):
        name = str(path)[4:]
        path = Path("\\\\" + name[4:] if name.upper().startswith("UNC\\") else name)
    return path


def detect_install(path=__file__):
    base = resolved_path(path).parents[3]
    if base.name.lower() == ".codex":
        return "codex", base
    if base.name == "config" and base.parent.name == ".gemini":
        return "agy", base
    if base.name == ".claude":
        return ("codex" if os.getenv("CODEX_THREAD_ID") else "claude"), base
    return ("codex" if os.getenv("CODEX_THREAD_ID") else "claude"), Path.home() / ".sai-vat"


MAIN, INSTALL_HOME = detect_install()
CODEX_LOCKED = INSTALL_HOME.name.lower() == ".codex"
RUNS = str(INSTALL_HOME / "delegate-runs")
KEEP_DAYS = 14
SKIP_DIRS = {".git", "node_modules", ".next", ".nuxt", "dist", ".venv", "venv",
             "__pycache__", ".cache", ".turbo", ".vercel", "target", ".gradle", "coverage"}
GITIGNORE_DIRS = ("build", "out")
ENV_SAFE = {".env.example", ".env.sample", ".env.template"}
MAX_COPY = 5_000_000          # bigger files are tracked but not copied
MAX_FILES = 20_000
# level -> (agent, model, effort, least % of quota that must be left), best first
LEVELS = {
    "easy": [("agy", "gemini-4-hydrogen-medium", None, 5), ("gpt", "gpt-6-luna", "medium", 25)],
    "normal": [("agy", "gemini-4-neon-medium", None, 10), ("gpt", "gpt-6.2-sol", "medium", 25),
               ("agy", "gemini-helium-high", None, 10), ("agy", "gemini-4-hydrogen-high", None, 10)],
    "hard": [("gpt", "gpt-6.3-astra", "high", 10), ("agy", "gemini-4-carbon-high", None, 10),
             ("agy", "gemini-4-neon-xhigh", None, 10)],
    "design": [("gpt", "gpt-6.3-astra", "high", 10)],
    "review": [("agy", "claude-opus-5-5-high", None, 10), ("gpt", "gpt-6.3-astra", "high", 10),
               ("agy", "gemini-4-carbon-high", None, 10), ("agy", "gemini-helium-xhigh", None, 10)],
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MIN_CODEX_VERSION = "0.180.0"
CODEX_UPDATE_CMD = "npm install -g @openai/codex@latest"


def sai_vat_dir():
    return Path.home() / ".sai-vat"


def parse_version(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(map(int, m.groups())) if m else ()


def codex_too_old(ver):
    v = parse_version(ver)
    return bool(v) and v < parse_version(MIN_CODEX_VERSION)


def codex_old_warning(ver):
    return f"WARNING: codex {ver} is older than {MIN_CODEX_VERSION}; update with: {CODEX_UPDATE_CMD}"


def min_quota(level, agent):
    if level == "easy":
        return 5 if agent == "agy" else 25
    if level == "normal":
        return 10 if agent == "agy" else 25
    return 10


def home_label(path):
    return Path(path).name or str(path)


def model_label(model, codex_home=None):
    return f"{model} ({home_label(codex_home)})" if codex_home else model


def format_allowed(entries):
    return ", ".join(f"{ag}/{m}" + (f" (effort={ef})" if ef is not None else "") for ag, m, ef in entries)


def load_config():
    cfg_path = sai_vat_dir() / "config.json"
    if not os.path.lexists(cfg_path):
        return None
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        sys.exit(f"ERROR: invalid or unreadable config {cfg_path}: {e}")
    if not isinstance(data, dict) or set(data) - {"levels", "codex_homes"}:
        sys.exit(f"ERROR: invalid config {cfg_path}: expected object with 'levels' (and optional 'codex_homes')")
    raw_levels = data.get("levels")
    if not isinstance(raw_levels, dict) or not raw_levels:
        sys.exit(f"ERROR: invalid config {cfg_path}: 'levels' must be a non-empty object")
    levels, allowed = {}, []
    for lvl, items in raw_levels.items():
        if lvl not in LEVELS or not isinstance(items, list):
            sys.exit(f"ERROR: invalid config {cfg_path}: bad level '{lvl}'")
        parsed = []
        for entry in items:
            if not isinstance(entry, list) or len(entry) != 3:
                sys.exit(f"ERROR: invalid config {cfg_path}: level '{lvl}' entries must be [agent, model, effort]")
            ag, m, ef = entry
            if (ag not in ("agy", "gpt") or not isinstance(m, str) or not m.strip()
                    or (ef is not None and (not isinstance(ef, str) or not ef.strip()))):
                sys.exit(f"ERROR: invalid config {cfg_path}: invalid entry in level '{lvl}'")
            parsed.append((ag, m, ef, min_quota(lvl, ag)))
            if (ag, m, ef) not in allowed:
                allowed.append((ag, m, ef))
        levels[lvl] = parsed
    if not allowed:
        sys.exit(f"ERROR: invalid config {cfg_path}: no allowed models defined")
    codex_homes = None
    if "codex_homes" in data:
        raw_homes = data["codex_homes"]
        if (not isinstance(raw_homes, list) or not raw_homes
                or any(not isinstance(h, str) or not h.strip() for h in raw_homes)):
            sys.exit(f"ERROR: invalid config {cfg_path}: 'codex_homes' must be a non-empty list of paths")
        codex_homes = [os.path.abspath(os.path.expanduser(h)) for h in raw_homes]
    return {"levels": levels, "allowed": allowed, "allowed_set": set(allowed), "codex_homes": codex_homes}


def validate_allowed(cfg, agent, model, effort):
    if not cfg:
        return
    if (agent, model, effort) not in cfg["allowed_set"]:
        ef_s = f" (effort={effort})" if effort is not None else ""
        sys.exit(f"ERROR: {agent}/{model}{ef_s} is not allowed by ~/.sai-vat/config.json. "
                 f"Allowed: {format_allowed(cfg['allowed'])}")


def codex_env(codex_home):
    if not codex_home:
        return None
    env = os.environ.copy()
    env["CODEX_HOME"] = codex_home
    return env


def sh(cmd, timeout=40, env=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


# ---------- finding the CLIs ----------

def leave_caller_dir():
    # Both shutil.which and CreateProcess can search cwd on Windows.
    caller = resolved_path(Path.cwd())
    safe = resolved_path(sys.executable).parent
    os.chdir(safe if safe != caller else resolved_path(__file__).parent)
    os.environ["PATH"] = os.pathsep.join(
        p for p in os.get_exec_path() if os.path.isabs(p) and resolved_path(p) != caller)


def find_agy():
    return shutil.which("agy")


def resolve_codex_exe(cli):
    """On Windows, prefer the native codex.exe shipped inside the same npm package as the PATH shim."""
    if os.name != "nt" or not cli:
        return cli
    p = Path(cli)
    if p.suffix.lower() == ".exe":
        return cli
    arch = (os.environ.get("PROCESSOR_ARCHITECTURE") or "").lower()
    want_arm = "arm" in arch or "aarch64" in arch
    found = []
    for base in dict.fromkeys((p.parent, resolved_path(p).parent)):
        root = base / "node_modules" / "@openai"
        if root.is_dir():
            for exe in glob.glob(str(root / "codex*" / "**" / "codex.exe"), recursive=True):
                if os.path.isfile(exe):
                    found.append(exe)
    if not found:
        return cli
    def score(exe):
        low = exe.lower()
        is_arm = "arm64" in low or "aarch64" in low
        is_x64 = "x86_64" in low or "x64" in low or "amd64" in low
        arch_match = is_arm if want_arm else is_x64
        return (not arch_match, len(Path(exe).parts), low)
    found.sort(key=score)
    return found[0]


def find_codex():
    """Standalone Codex CLI from PATH only; on Windows prefer native codex.exe in the npm package."""
    cli = shutil.which("codex")
    if not cli:
        return None, ""
    path = resolve_codex_exe(cli)
    v = parse_version(sh([path, "--version"])[1])
    return path, ".".join(map(str, v))


def codex_rpc(codex, method, params=None, timeout=25, env=None):
    """Ask codex's own app-server. Costs no model tokens."""
    try:
        p = subprocess.Popen([codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                             creationflags=NO_WINDOW, env=env)
    except OSError:
        return None
    killer = threading.Timer(timeout, p.kill)
    killer.start()
    try:
        def send(o):
            p.stdin.write(json.dumps(o) + "\n")
            p.stdin.flush()
        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "delegate", "version": "1.0"}}})
        for line in p.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == 1:
                send({"method": "initialized"})
                send({"id": 2, "method": method, "params": params or {}})
            elif msg.get("id") == 2:
                return msg.get("result")
    except OSError:
        return None
    finally:
        killer.cancel()
        p.kill()
    return None


# ---------- check / models ----------

def gpt_home_quota(codex, codex_home=None):
    label = f"gpt ({home_label(codex_home)})" if codex_home else "gpt"
    env = codex_env(codex_home)
    if sh([codex, "login", "status"], env=env)[0] != 0:
        return False, [f"{label}: NO - login check failed (not logged in, or blocked by a sandbox)"]
    res = (codex_rpc(codex, "account/rateLimits/read", env=env) or {}).get("rateLimits") or {}
    wins = [res[k] for k in ("primary", "secondary") if isinstance(res.get(k), dict) and "usedPercent" in res[k]]
    if wins:
        pct = min(100 - w["usedPercent"] for w in wins)
        hlines = [f"{label} {(w.get('windowDurationMins') or 0) / 60:g}h: {100 - w['usedPercent']:g}% left" for w in wins]
        return pct, hlines
    return None, [f"{label}: limit unknown"]


def quota(codex_homes=None):
    """-> ({"agy": % left for Gemini, "agy-claude": ..., "gpt": % left or [(home, % left)]} usable only, lines)"""
    left, lines = {}, []
    agy = find_agy()
    code, out = sh([agy, "usage"]) if agy else (1, "not installed")
    rows = [re.split(r"\t+", l) for l in out.splitlines() if "Remaining" in l]
    if code or not rows:
        lines.append("agy: NO - " + (out.splitlines() or ["no answer"])[-1][:200])
    for r in rows:
        key = "agy" if r[0].startswith("Gemini") else "agy-claude"
        m = re.match(r"[\d.]+", r[2])
        pct = float(m.group()) if m else 0
        left[key] = min(left.get(key, 100), pct)
        lines.append(f"{key} {r[1].replace(' Limit Remaining', '')}: {pct:g}% left")
    codex, ver = find_codex()
    if codex and codex_too_old(ver):
        lines.append(codex_old_warning(ver))
    if not codex:
        lines.append("gpt: NO - codex not installed")
    elif codex_homes:
        usable = []
        for h in codex_homes:
            pct, hlines = gpt_home_quota(codex, h)
            lines.extend(hlines)
            if pct is not False and (pct is None or pct > 0):
                usable.append((h, pct))
        if usable:
            left["gpt"] = usable
    else:
        pct, hlines = gpt_home_quota(codex, None)
        lines.extend(hlines)
        if pct is not False and (pct is None or pct > 0):
            left["gpt"] = pct
    usable_left = {}
    for k, v in left.items():
        if isinstance(v, list):
            if v:
                usable_left[k] = v
        elif v is None or v > 0:
            usable_left[k] = v
    return usable_left, lines


def read_codex_model_slugs(home_dir):
    path = Path(home_dir) / "models_cache.json"
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    items = data.get("models", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    return [item["slug"].strip() for item in items
            if isinstance(item, dict) and isinstance(item.get("slug"), str) and item["slug"].strip()]


def available_models(codex_homes=None):
    agy_ids = []
    agy = find_agy()
    if agy:
        code, out = sh([agy, "models"])
        if code == 0 and out:
            tab_lines = [l for l in out.splitlines() if "\t" in l]
            if tab_lines:
                agy_ids = [l.split("\t")[0].strip() for l in tab_lines if l.split("\t")[0].strip()]
            else:
                agy_ids = [l.strip().split()[0] for l in out.splitlines() if l.strip()]
    homes = list(codex_homes) if codex_homes else [os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")]
    gpt_ids = []
    for h in homes:
        gpt_ids.extend(read_codex_model_slugs(h))
    return sorted(set(agy_ids)), sorted(set(gpt_ids))


def check_new_models(codex_homes=None, ack=False):
    agy_ids, gpt_ids = available_models(codex_homes)
    if agy_ids:
        print("agy models: " + ", ".join(agy_ids))
    if gpt_ids:
        print("gpt models: " + ", ".join(gpt_ids))
    known_path = sai_vat_dir() / "known-models.json"
    current = {"agy": agy_ids, "gpt": gpt_ids}
    if ack or not os.path.lexists(known_path):
        if ack or agy_ids or gpt_ids:
            os.makedirs(known_path.parent, exist_ok=True)
            with open(known_path, "w", encoding="utf-8") as fh:
                json.dump(current, fh, indent=2)
        return
    try:
        with open(known_path, encoding="utf-8") as fh:
            known = json.load(fh)
        known_agy = set(known.get("agy") or []) if isinstance(known, dict) else set()
        known_gpt = set(known.get("gpt") or []) if isinstance(known, dict) else set()
    except (OSError, ValueError):
        known_agy, known_gpt = set(), set()
    unknown = ([f"agy/{m}" for m in agy_ids if m not in known_agy]
               + [f"gpt/{m}" for m in gpt_ids if m not in known_gpt])
    if unknown:
        print(f"NEW MODELS: {', '.join(unknown)} - ask the user before using")


def sandbox_hint():
    if os.getenv("CODEX_THREAD_ID"):
        print(f'HINT: Probably blocked by the Codex sandbox. Run one plain command: python "{Path(__file__).resolve()}" ... '
              "with no variables, pipes, ; or & so the sai-vat rule matches. Do not read delegate.py to debug it.")


def check(ack=False):
    cfg = load_config()
    codex_homes = cfg["codex_homes"] if cfg else None
    left, lines = quota(codex_homes) if codex_homes else quota()
    print("\n".join(lines))
    check_new_models(codex_homes, ack=ack)
    if not left:
        print("NOBODY AVAILABLE: ask the user before doing the work yourself.")
        sandbox_hint()
    return 0 if left else 3


def candidates(level, main, cfg=None):
    if cfg is not None:
        return list(cfg["levels"].get(level, []))  # the owner's order wins over the host's
    choices = LEVELS[level]
    if main == "codex":
        # Design normally has only a GPT choice. Offer the hard-level Gemini models first.
        if level == "design":
            choices = choices + [c for c in LEVELS["hard"] if c[0] == "agy"]
        return sorted(choices, key=lambda c: c[0] != "agy")
    if main == "agy" and level != "easy":
        if level == "design":
            choices = choices + [c for c in LEVELS["hard"] if c[0] == "agy"]
        return sorted(choices, key=lambda c: c[0] != "gpt")
    return choices


def try_lock_gpt():
    """Machine-wide lock for gpt runs when codex_homes is configured. Returns open file handle or None if busy."""
    lock_dir_path = sai_vat_dir() / "locks"
    os.makedirs(lock_dir_path, exist_ok=True)
    fh = open(lock_dir_path / "gpt.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def unlock_file(fh):
    if not fh:
        return
    try:
        if os.name == "nt":
            import msvcrt
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        try:
            fh.close()
        except OSError:
            pass


def pick_gpt_home(codex_homes, gpt_left, need, tried_homes=()):
    """Choose first home with enough quota; -> (chosen_home, fallback_home, first_skipped_pair)."""
    home_map = dict(gpt_left) if isinstance(gpt_left, list) else None
    fallback, first_skipped = None, None
    for h in codex_homes:
        if h in tried_homes:
            continue
        if home_map is not None:
            if h not in home_map:
                first_skipped = first_skipped or (h, "unavailable")
                continue
            pct = home_map[h]
        else:
            pct = gpt_left
        if pct is None:
            fallback = fallback or h
            first_skipped = first_skipped or (h, "limit unknown")
        elif pct >= need:
            return h, fallback, first_skipped
        else:
            first_skipped = first_skipped or (h, "low quota")
    return None, fallback, first_skipped


def pick_candidate(level, skip=None, main=MAIN, agent=None, tried=(), cfg=None,
                   user_effort=None, tried_homes=(), gpt_lock=None, acquire_lock=True,
                   announce_switch=True):
    codex_homes = cfg["codex_homes"] if cfg else None
    offered = []  # what agy offers depends on the account signed in
    agy = find_agy()
    t = threading.Thread(target=lambda: offered.extend(sh([agy, "models"])[1].split()) if agy else None)
    t.start()
    left, lines = quota(codex_homes) if codex_homes else quota()
    t.join()
    fallback, first_skipped = None, None
    gpt_busy, tried_lock = False, False
    for cand_agent, model, effort, need in candidates(level, main, cfg):
        if cand_agent == skip or (agent and cand_agent != agent) or model in tried:
            continue
        if cfg and user_effort is not None and effort != user_effort:
            continue
        if cand_agent == "gpt" and codex_homes:
            if gpt_lock is None and acquire_lock:
                if not tried_lock:
                    tried_lock = True
                    gpt_lock = try_lock_gpt()
                    gpt_busy = gpt_lock is None
                if gpt_busy:
                    first_skipped = first_skipped or (model, "gpt busy")
                    continue
            if "gpt" not in left:
                first_skipped = first_skipped or (model, "unavailable")
                continue
            chosen_h, fb_h, h_skip = pick_gpt_home(codex_homes, left["gpt"], need, tried_homes)
            if h_skip:
                first_skipped = first_skipped or (model_label(model, h_skip[0]), h_skip[1])
            if chosen_h:
                to_label = model_label(model, chosen_h)
                if announce_switch and first_skipped and first_skipped[0] != to_label:
                    print(f"SWITCH: {first_skipped[0]} -> {to_label} ({first_skipped[1]})", flush=True)
                return cand_agent, model, effort, chosen_h, gpt_lock
            if fb_h:
                fallback = fallback or (cand_agent, model, effort, fb_h)
            continue
        key = "agy-claude" if cand_agent == "agy" and model.startswith("claude") else cand_agent
        if cand_agent != "gpt" and model not in offered:
            first_skipped = first_skipped or (model, "not offered")
            continue
        if key not in left:
            first_skipped = first_skipped or (model, "unavailable")
            continue
        if left[key] is None:
            fallback = fallback or (cand_agent, model, effort, None)
            first_skipped = first_skipped or (model, "limit unknown")
        elif left[key] >= need:
            if cand_agent != "gpt" and gpt_lock:
                unlock_file(gpt_lock)
                gpt_lock = None
            if announce_switch and first_skipped and first_skipped[0] != model:
                print(f"SWITCH: {first_skipped[0]} -> {model} ({first_skipped[1]})", flush=True)
            return cand_agent, model, effort, None, gpt_lock
        else:
            first_skipped = first_skipped or (model, "low quota")
    if fallback:
        cand_agent, model, effort, h = fallback
        if cand_agent != "gpt" and gpt_lock:
            unlock_file(gpt_lock)
            gpt_lock = None
        to_label = model_label(model, h)
        if announce_switch and first_skipped and first_skipped[0] != to_label:
            print(f"SWITCH: {first_skipped[0]} -> {to_label} ({first_skipped[1]})", flush=True)
        return cand_agent, model, effort, h, gpt_lock
    unlock_file(gpt_lock)
    if gpt_busy:
        lines = list(lines) + ["gpt: busy (another gpt run is active)"]
    print(f"NOBODY AVAILABLE for '{level}'. Ask the user before doing it yourself or using another level.\n"
          + "\n".join(lines))
    sandbox_hint()
    sys.exit(3)


def pick(level, skip=None, main=MAIN, agent=None, tried=()):
    cfg = load_config()
    cand_agent, model, effort, _, lock = pick_candidate(
        level, skip=skip, main=main, agent=agent, tried=tried, cfg=cfg, acquire_lock=False)
    unlock_file(lock)
    return cand_agent, model, effort


def models():
    cfg = load_config()
    agy = find_agy()
    if agy:
        ids = [l.split("\t")[0] for l in sh([agy, "models"])[1].splitlines() if "\t" in l]
        print("agy: " + " ".join(ids))
    codex, _ = find_codex()
    if codex:
        env = codex_env(cfg["codex_homes"][0]) if cfg and cfg["codex_homes"] else None
        for m in (codex_rpc(codex, "model/list", env=env) or {}).get("data", []):
            print(f"gpt: {m.get('id')} - {m.get('description')}")
    return 0


# ---------- knowing what a run changed ----------

def gitignore_names(folder):
    try:
        with open(os.path.join(folder, ".gitignore"), encoding="utf-8", errors="replace") as fh:
            entries = {l.strip() for l in fh if l.strip() and not l.lstrip().startswith("#")}
    except OSError:
        return set()
    return {n for n in GITIGNORE_DIRS if entries & {n, n + "/", "/" + n, "/" + n + "/"}}


def walk(root):
    n = 0
    root_ign = gitignore_names(root)
    for base, dirs, files in os.walk(root):
        skip = SKIP_DIRS | root_ign | (gitignore_names(base) if base != root else set())
        dirs[:] = [d for d in dirs if d not in skip]
        for f in files:
            p = os.path.join(base, f)
            n += 1
            if n > MAX_FILES:
                sys.exit(f"ERROR: more than {MAX_FILES} files in {root}; pass a narrower --dir")
            yield os.path.relpath(p, root), p


def is_secret(rel):
    name = os.path.basename(rel).lower()
    if name in ENV_SAFE:
        return False
    return (name.startswith(".env") or name.endswith((".pem", ".key", ".pfx"))
            or (name.startswith("credentials") and name.endswith(".json"))
            or name in {"auth.json", "token.json", "tokens.json"})


def is_build_config(rel):
    name = os.path.basename(rel).lower()
    return (name in {"package.json", "makefile", "pyproject.toml", "setup.py", ".npmrc",
                     "package-lock.json", "pnpm-lock.yaml", "npm-shrinkwrap.json", "bun.lockb", "go.sum"}
            or name.endswith((".lock", ".lockfile", "-lock.json", "-lock.yaml", "-lock.yml", ".lock.json"))
            or fnmatch.fnmatch(name, "*.config.*")
            or fnmatch.fnmatch(name, "tsconfig*.json"))


def fingerprint(root):
    out = {}
    for rel, p in walk(root):
        try:
            if os.path.getsize(p) > MAX_COPY:
                s = os.stat(p)
                out[rel] = f"stat:{s.st_size}:{s.st_mtime_ns}"
            else:
                with open(p, "rb") as fh:
                    out[rel] = hashlib.sha1(fh.read()).hexdigest()
        except OSError:
            pass
    return out


def snapshot(root, dest):
    before = fingerprint(root)
    for rel, h in before.items():
        if h.startswith("stat:"):
            continue
        to = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(to), exist_ok=True)
        try:
            shutil.copy2(os.path.join(root, rel), to)
        except OSError:
            pass
    return before


def secret_values(root, rels):
    """Values found in secret files, to keep them out of the run's logs (best effort)."""
    found = set()
    for rel in rels:
        for line in read_lines(os.path.join(root, rel)) or []:
            m = re.match(r"""\s*(?:export\s+)?["']?[\w.-]+["']?\s*[=:]\s*(.+)""", line)
            v = (m.group(1) if m else line).strip().rstrip(",").strip("\"'")
            if len(v) >= 8:
                found.add(v)
    return found


def redact(text, values):
    for v in sorted(values, key=len, reverse=True):
        text = text.replace(v, "[secret]").replace(json.dumps(v)[1:-1], "[secret]")
    return text


def cleanup_secrets(root, snap, before, after=None):
    if after is None:
        after = fingerprint(root)
    for rel in before:
        if is_secret(rel) and before.get(rel) == after.get(rel):
            p = os.path.join(snap, rel)
            try:
                os.remove(p)
            except OSError:
                continue
            d = os.path.dirname(p)
            while d != snap:
                try:
                    os.rmdir(d)
                except OSError:
                    break
                d = os.path.dirname(d)


def read_lines(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return []
    return None if b"\0" in data[:4000] else data.decode("utf-8", "replace").splitlines(True)


def file_diff(root, snap, rel):
    a, b = read_lines(os.path.join(snap, rel)), read_lines(os.path.join(root, rel))
    if a is None or b is None:
        return None
    return [l if l.endswith("\n") else l + "\n" for l in difflib.unified_diff(a, b, "a/" + rel, "b/" + rel)]


def compare(root, snap, before, after, patch_file):
    changes, patch = [], []
    for rel in sorted(set(before) | set(after)):
        if before.get(rel) == after.get(rel):
            continue
        kind = "new" if rel not in before else "DELETED" if rel not in after else "edit"
        note = ""
        if is_secret(rel):
            note = " (secret file, content not logged)"
        elif not (before.get(rel, "") + after.get(rel, "")).count("stat:"):
            d = file_diff(root, snap, rel)
            if d is not None:
                patch += d
                note = " +%d -%d" % (sum(l[0] == "+" for l in d[2:]), sum(l[0] == "-" for l in d[2:]))
        changes.append((kind, rel, note))
    with open(patch_file, "w", encoding="utf-8") as fh:
        fh.writelines(patch)
    return changes


# ---------- run ----------

def lock_dir(root):
    """One writer per folder. The OS drops the lock if this process dies."""
    os.makedirs(os.path.join(RUNS, "locks"), exist_ok=True)
    key = hashlib.sha1(os.path.normcase(root).encode()).hexdigest()[:16]
    fh = open(os.path.join(RUNS, "locks", key), "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(f"ERROR: another worker is already writing in {root}; wait for it to finish")
    return fh


def prune():
    for d in glob.glob(os.path.join(RUNS, "2*-*")):
        if os.path.isdir(d) and time.time() - os.path.getmtime(d) > KEEP_DAYS * 86400:
            shutil.rmtree(d, ignore_errors=True)


RULES_WRITE = """

---
House rules: you are a worker; do this task yourself and do not use sai-vat or delegate. Work only inside {dir}. Do only what the brief asks. Never open or print .env files, keys or
credentials. Do not deploy, publish, push, send anything, or delete files the brief does not name. If something
is unclear or blocks you, stop and say so instead of guessing. Finish with a short report of at most 6 lines:
which checks you ran and their real result, what is left or uncertain. No code, no list of edits."""
RULES_READ = """

---
House rules: you are a worker; do this task yourself and do not use sai-vat or delegate. This is read-only, do not create or change any file. Never open or print .env files, keys or
credentials. If you cannot find something, say so instead of guessing. Answer in at most 20 lines, conclusion
first, and cite file:line for every claim about the code."""


def command(a, prompt, root, rundir):
    if a.agent == "gpt":
        codex, ver = find_codex()
        if not codex:
            sys.exit("ERROR: codex not found")
        if codex_too_old(ver) and not getattr(a, "_warned_old_codex", False):
            a._warned_old_codex = True
            print(codex_old_warning(ver), flush=True)
        opts = ["--json", "--skip-git-repo-check", "-m", a.model, "-o", os.path.join(rundir, "result.md"),
                "-c", f'model_reasoning_effort="{a.effort or "medium"}"',
                "-c", f'sandbox_mode="{"workspace-write" if a.write else "read-only"}"',
                "-c", 'approval_policy="never"']
        for i in a.image:
            opts += ["-i", os.path.abspath(i)]
        return [codex, "exec"] + (["resume"] if a.session else []) + opts + ([a.session] if a.session else []) + ["-"], prompt
    agy = find_agy()
    if not agy:
        sys.exit("ERROR: agy not found")
    cmd = [agy, "--model", a.model, "--output-format", "json", "--add-dir", root,
           "--mode", "accept-edits" if a.write else "plan"]
    if a.allow:  # this run only; anything not listed stays denied
        cmd += ["--settings", json.dumps({"permissions": {"allow": [f"command({c})" for c in a.allow]}})]
    prompt += ("\nUse your file tools to read and search, not shell commands. Shell commands allowed here: "
               + (", ".join(a.allow) or "none") + ". Write plain path:line, no links. Run each one alone, exactly as written, with no cd or chaining.")
    if a.effort:
        cmd += ["--effort", a.effort]
    if a.session:
        cmd += ["--conversation", a.session]
    if a.image:
        prompt += "\n\nLook at these images first: " + ", ".join(os.path.abspath(i) for i in a.image)
    if len(prompt) > 20_000:  # Windows command-line limit
        full = os.path.join(rundir, "prompt.md")
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(prompt)
        cmd += ["--add-dir", rundir]
        prompt = f"Read {full} in full and carry it out."
    return cmd + ["-p", prompt], None


def parse(a, out, rundir):
    """-> (session id, final text, tokens, warnings)"""
    session, text, tokens, warn, tools = a.session, "", None, [], 0
    if a.agent == "gpt":
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            session = e.get("thread_id") or session
            tools += e.get("type") == "item.completed" and e["item"].get("type") not in (
                "agent_message", "reasoning", "error", "todo_list")
            if e.get("type") == "turn.completed":
                u = e.get("usage", {})
                tokens = u.get("input_tokens", 0) + u.get("output_tokens", 0)
            if e.get("type") in ("error", "turn.failed"):
                text = str(e.get("message") or e.get("error"))
        res = os.path.join(rundir, "result.md")
        if os.path.exists(res):
            with open(res, encoding="utf-8", errors="replace") as fh:
                text = fh.read().strip() or text
        if not tools:
            warn.append("it opened no file and ran no command, so this answer is NOT based on the code")
    else:
        try:
            e = json.loads(out[out.index("{"):])
            session = e.get("conversation_id") or session
            text = str(e.get("response") or e.get("result") or e.get("error") or "")
            tokens = (e.get("usage") or {}).get("total_tokens")
            denied = [d.get("display_name") or d.get("action") for d in e.get("denied_actions") or []]
            if denied:
                advice = "run the check yourself" if CODEX_LOCKED else "allow a shell command with --allow"
                warn.append(f"denied actions: {', '.join(map(str, denied))} ({advice})")
        except ValueError:
            text = out
        with open(os.path.join(rundir, "result.md"), "w", encoding="utf-8") as fh:
            fh.write(text)
    return session, text.strip(), tokens, warn


def is_json_error(agent, out):
    if agent == "agy":
        try:
            e = json.loads(out[out.index("{"):])
            return bool(e.get("error")) and not (e.get("response") or e.get("result"))
        except ValueError:
            return False
    had_err, completed = False, False
    for line in out.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        had_err = had_err or e.get("type") in ("error", "turn.failed")
        completed = completed or e.get("type") == "turn.completed"
    return had_err and not completed


def fallback_reason(a, code, timed_out, out, err, text, warn, changes):
    if timed_out or changes:
        return None
    failed = code != 0 or not text or is_json_error(a.agent, out)
    blob = f"{text}\n{out}\n{err}".lower()
    if failed and "hit your usage limit" in blob:
        return "usage limit"
    if failed and any(s in blob for s in ("invalid model selection", "not recognized", "model is not supported")):
        return "model rejected"
    if any(w.startswith("denied actions:") for w in warn) and (failed or a.write):
        return "tool permission denied"
    if not text:
        return "no output"
    return None


def run_folder(run_id):
    if not re.fullmatch(r"[\w.-]+", run_id) or ".." in run_id or run_id == ".":
        sys.exit("ERROR: invalid run id")
    return os.path.join(RUNS, run_id)


def work_dir(folder):
    root = resolved_path(folder)
    cfg_dir = resolved_path(sai_vat_dir())
    if root == cfg_dir or root.is_relative_to(cfg_dir) or cfg_dir.is_relative_to(root):
        sys.exit(f"ERROR: refuses protected --dir: {root}")
    if not CODEX_LOCKED:
        return os.path.abspath(folder)
    home = INSTALL_HOME.parent
    roaming = resolved_path(os.getenv("APPDATA") or home / "AppData" / "Roaming")
    # Programs and startup scripts live here; a worker writing them would run code later, outside any sandbox.
    appdata, documents = home / "AppData", home / "Documents"
    profiles = (documents / "WindowsPowerShell", documents / "PowerShell")
    if (any(p.is_relative_to(root) or root.is_relative_to(p) for p in profiles)
            or (root.is_relative_to(appdata) and not root.is_relative_to(appdata / "Local" / "Temp"))
            or root == root.parent or home.is_relative_to(root) or root.is_relative_to(roaming)
            or (root.is_relative_to(home) and root.relative_to(home).parts[0].startswith("."))):
        sys.exit(f"ERROR: Codex installation refuses protected --dir: {root}")
    return str(root)


def validate_run_options(a):
    if CODEX_LOCKED and (a.verify or a.allow):
        sys.exit("ERROR: Codex installation refuses --verify and --allow. Run the checks yourself afterwards.")
    return work_dir(a.dir) if a.dir else None


def run(a):
    if os.environ.get("SAI_VAT_WORKER"):
        sys.exit("ERROR: already inside a sai-vat worker (SAI_VAT_WORKER is set); do the task yourself instead of delegating")
    from_level, only_agent, user_effort = False, None, a.effort
    codex_home, gpt_lock = None, None
    root = validate_run_options(a)
    cfg = load_config()
    codex_homes = cfg["codex_homes"] if cfg else None
    try:
        if a.cont is not None:
            with open(os.path.join(run_folder(a.cont), "meta.json"), encoding="utf-8") as fh:
                m = json.load(fh)
            a.agent, a.model, a.effort, a.dir, a.write = m["agent"], m["model"], m["effort"], m["dir"], m["write"]
            a.session, a.allow, a.verify = m["session"], a.allow or m["allow"], a.verify or m["verify"]
            codex_home = m.get("codex_home") if a.agent == "gpt" else None
            root = validate_run_options(a)
            validate_allowed(cfg, a.agent, a.model, a.effort)
        if not root:
            sys.exit("ERROR: --dir is missing")
        if not os.path.isdir(root):
            sys.exit(f"ERROR: no such folder: {root}")
        if a.cont is not None:
            if a.agent == "gpt" and codex_homes:
                gpt_lock = try_lock_gpt()
                if gpt_lock is None:
                    print("NOBODY AVAILABLE: gpt is busy (another gpt run is active).")
                    sys.exit(3)
        elif a.model and not a.agent:
            sys.exit("ERROR: --model requires --agent")
        elif a.agent and a.model:
            if cfg and a.effort is None:
                a.effort = next((ef for ag, m, ef in cfg["allowed"] if (ag, m) == (a.agent, a.model)), None)
            validate_allowed(cfg, a.agent, a.model, a.effort)
            if a.agent == "gpt" and codex_homes:
                gpt_lock = try_lock_gpt()
                if gpt_lock is None:
                    print("NOBODY AVAILABLE: gpt is busy (another gpt run is active).")
                    sys.exit(3)
                left, lines = quota(codex_homes)
                if "gpt" not in left:
                    print("NOBODY AVAILABLE for gpt.\n" + "\n".join(lines))
                    sandbox_hint()
                    sys.exit(3)
                need = min((n for items in cfg["levels"].values() for ag, m, ef, n in items
                            if (ag, m, ef) == (a.agent, a.model, a.effort)), default=10)
                chosen_h, fb_h, h_skip = pick_gpt_home(codex_homes, left["gpt"], need)
                codex_home = chosen_h or fb_h
                if not codex_home:
                    print("NOBODY AVAILABLE for gpt.\n" + "\n".join(lines))
                    sandbox_hint()
                    sys.exit(3)
                if h_skip and h_skip[0] != codex_home:
                    print(f"SWITCH: {model_label(a.model, h_skip[0])} -> {model_label(a.model, codex_home)} ({h_skip[1]})",
                          flush=True)
        elif a.level:
            from_level, only_agent = True, a.agent
            if cfg and user_effort is not None:
                cands = [c for c in candidates(a.level, a.main, cfg)
                         if c[0] != a.skip and (not only_agent or c[0] == only_agent)]
                if cands and not any(c[2] == user_effort for c in cands):
                    sys.exit(f"ERROR: effort '{user_effort}' is not allowed by ~/.sai-vat/config.json. "
                             f"Allowed: {format_allowed(cfg['allowed'])}")
            a.agent, a.model, effort, codex_home, gpt_lock = pick_candidate(
                a.level, a.skip, a.main, agent=only_agent, cfg=cfg, user_effort=user_effort)
            a.effort = user_effort or effort
            validate_allowed(cfg, a.agent, a.model, a.effort)
        else:
            sys.exit("ERROR: give --level, or --agent with --model, or --continue")
        if a.brief:
            with open(a.brief, encoding="utf-8-sig") as fh:
                brief = fh.read().strip()
        else:
            brief = sys.stdin.read().strip()
        if not brief:
            sys.exit("ERROR: the brief is empty")
        prune()
        a.allow = list(dict.fromkeys(a.allow + (a.verify if a.write else [])))
        lock = lock_dir(root) if a.write else None
        tried, tried_homes, attempt = set(), set(), 0
        try:
            while True:
                attempt += 1
                before, after, snap = None, None, ""
                try:
                    base_id = time.strftime("%Y%m%d-%H%M%S") + f"-{a.agent}-{os.getpid()}"
                    run_id, n = base_id, 1
                    while os.path.exists(os.path.join(RUNS, run_id)):
                        n += 1
                        run_id = f"{base_id}-{n}"
                    rundir = os.path.join(RUNS, run_id)
                    snap = os.path.join(rundir, "before")
                    os.makedirs(snap)
                    with open(os.path.join(rundir, "brief.md"), "w", encoding="utf-8") as fh:
                        fh.write(brief)
                    before = snapshot(root, snap) if a.write else fingerprint(root)
                    secrets = sorted(r for r in before if is_secret(r))
                    if secrets and attempt == 1:
                        print(f"WARNING: secret files in {root} (worker can read them): {', '.join(secrets)}", flush=True)

                    values = secret_values(root, secrets)

                    prompt = brief + (RULES_WRITE if a.write else RULES_READ).format(dir=root)
                    cmd, stdin = command(a, prompt, root, rundir)
                    t0, timed_out = time.time(), False
                    worker_env = os.environ.copy()
                    worker_env["SAI_VAT_WORKER"] = "1"
                    if a.agent == "gpt" and codex_home:
                        worker_env["CODEX_HOME"] = codex_home
                    p = subprocess.Popen(cmd, cwd=root, env=worker_env,
                                         stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                         errors="replace", creationflags=NO_WINDOW)
                    try:
                        out, err = p.communicate(stdin, timeout=a.timeout * 60)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        if os.name == "nt":
                            sh(["taskkill", "/T", "/F", "/PID", str(p.pid)])
                        p.kill()
                        out, err = p.communicate()
                    values |= secret_values(root, [r for r, _ in walk(root) if is_secret(r)])
                    out, err = redact(out, values), redact(err, values)
                    with open(os.path.join(rundir, "log.txt"), "w", encoding="utf-8") as fh:
                        fh.write(out + "\n--- stderr ---\n" + err)

                    session, text, tokens, warn = parse(a, out, rundir)
                    text = redact(text, values)
                    result = os.path.join(rundir, "result.md")
                    if values and os.path.exists(result):
                        with open(result, encoding="utf-8", errors="replace") as fh:
                            clean = redact(fh.read(), values)
                        with open(result, "w", encoding="utf-8") as fh:
                            fh.write(clean)
                    after = fingerprint(root)
                    patch = os.path.join(rundir, "changes.patch")
                    changes = compare(root, snap, before, after, patch) if a.write else \
                        [("CHANGED IN READ-ONLY RUN", r, "") for r in sorted(set(before) | set(after)) if before.get(r) != after.get(r)]
                    build_changed = [r for _, r, _ in changes if is_build_config(r)]
                    if build_changed:
                        warn.append(f"build config changed: {', '.join(build_changed)}")
                    with open(os.path.join(rundir, "meta.json"), "w", encoding="utf-8") as fh:
                        json.dump({"dir": root, "write": a.write, "session": session, "agent": a.agent,
                                   "model": a.model, "effort": a.effort, "allow": a.allow, "verify": a.verify,
                                   "codex_home": codex_home if a.agent == "gpt" else None,
                                   "before": {r: before.get(r) for _, r, _ in changes},
                                   "after": {r: after.get(r) for _, r, _ in changes}}, fh)
                    raw_reason = fallback_reason(a, p.returncode, timed_out, out, err, text, warn, changes)
                    if a.agent == "gpt" and raw_reason == "model rejected":
                        print(f"WARNING: codex rejected model '{a.model}'; update codex with: {CODEX_UPDATE_CMD}",
                              flush=True)
                    reason = raw_reason if from_level else (
                        raw_reason if a.cont is None and a.agent == "gpt" and codex_homes and raw_reason == "usage limit"
                        else None)
                    if reason:
                        failed_label = model_label(a.model, codex_home if a.agent == "gpt" else None)
                        if reason == "usage limit" and a.agent == "gpt" and codex_homes and codex_home:
                            tried_homes.add(codex_home)
                        else:
                            tried.add(a.model)
                        if from_level:
                            try:
                                next_agent, next_model, next_effort, next_home, gpt_lock = pick_candidate(
                                    a.level, a.skip, a.main, agent=only_agent, tried=tried, cfg=cfg,
                                    user_effort=user_effort, tried_homes=tried_homes, gpt_lock=gpt_lock,
                                    announce_switch=False)
                            except SystemExit:  # say why the last one failed, not only that nobody is left
                                print(f"FAILED {run_id}: {failed_label}: {reason}")
                                raise
                            next_label = model_label(next_model, next_home if next_agent == "gpt" else None)
                            print(f"FALLBACK: {failed_label}: {reason} -> {next_label}", flush=True)
                            a.agent, a.model, a.effort = next_agent, next_model, user_effort or next_effort
                            codex_home = next_home
                            continue
                        else:
                            left, _ = quota(codex_homes)
                            chosen_h, fb_h, _ = pick_gpt_home(codex_homes, left.get("gpt", []), 10, tried_homes) if "gpt" in left else (None, None, None)
                            next_home = chosen_h or fb_h
                            if next_home:
                                print(f"FALLBACK: {failed_label}: {reason} -> {model_label(a.model, next_home)}",
                                      flush=True)
                                codex_home = next_home
                                continue

                    ok = p.returncode == 0 and bool(text) and not timed_out and not is_json_error(a.agent, out)
                    print(f"{'DONE' if ok else 'TIMED OUT' if timed_out else 'FAILED (exit %s)' % p.returncode}"
                          f" {run_id} | {a.model} {a.effort or ''} | {time.time() - t0:.0f}s")
                    for kind, rel, note in changes[:30]:
                        print(f"  {kind} {rel}{note}")
                    if len(changes) > 30:
                        print(f"  ... and {len(changes) - 30} more files")
                    if a.write and not changes:
                        print("WARNING: no file changed")
                    for w in warn:
                        print("WARNING: " + w)
                    for c in a.verify if ok else []:
                        try:
                            v = subprocess.run(c, shell=True, cwd=root, capture_output=True, text=True, encoding="utf-8",
                                               errors="replace", stdin=subprocess.DEVNULL, timeout=600, creationflags=NO_WINDOW)
                            code, tail = v.returncode, (v.stdout + v.stderr).strip()
                        except subprocess.TimeoutExpired:
                            code, tail = "timeout", ""
                        ok = ok and code == 0
                        print(f"CHECK {'PASS' if code == 0 else f'FAIL ({code})'}: {c}")
                        if code != 0:
                            print(redact(tail, values)[-1500:])
                    print("REPORT (a claim, not proof): " + text[:a.max_chars]
                          + (" [cut, rest in result.md]" if len(text) > a.max_chars else ""))
                    if not text and err.strip():
                        print("STDERR: " + err.strip()[-600:])
                    if a.write and changes:
                        with open(patch, encoding="utf-8") as fh:
                            diff = fh.read()
                        if diff.count("\n") <= a.diff:
                            print("DIFF:\n" + diff)
                        else:
                            print(f"DIFF: {diff.count(chr(10))} lines, in {patch}")
                            bdiff = "".join("".join(d) for r in build_changed
                                            if not is_secret(r) and not (before.get(r, "") + after.get(r, "")).count("stat:")
                                            for d in [file_diff(root, snap, r)] if d)
                            if bdiff:
                                print("BUILD CONFIG DIFF:\n" + bdiff)
                    return 0 if ok else 1
                finally:
                    if a.write and before is not None:
                        cleanup_secrets(root, snap, before, after)
        finally:
            if lock:
                unlock_file(lock)
    finally:
        unlock_file(gpt_lock)


def undo(a):
    rundir = run_folder(a.run_id)
    with open(os.path.join(rundir, "meta.json"), encoding="utf-8") as fh:
        meta = json.load(fh)
    root = work_dir(meta["dir"])
    if not meta["write"]:
        sys.exit("ERROR: that run was read-only, there is nothing to undo")
    now = fingerprint(root)
    for rel, was in meta["before"].items():
        cur, src = os.path.join(root, rel), os.path.join(rundir, "before", rel)
        if CODEX_LOCKED and not resolved_path(cur).is_relative_to(root):
            sys.exit(f"ERROR: undo path outside --dir: {rel}")
        if now.get(rel) != meta["after"][rel]:
            print(f"SKIPPED {rel}: changed again after this run")
        elif was is None:
            aside = os.path.join(rundir, "undone", rel)
            os.makedirs(os.path.dirname(aside), exist_ok=True)
            shutil.move(cur, aside)
            print(f"moved away {rel} -> {aside}")
        elif os.path.exists(src):
            os.makedirs(os.path.dirname(cur), exist_ok=True)
            shutil.copy2(src, cur)
            print(f"restored {rel}")
        else:
            print(f"SKIPPED {rel}: no copy was kept (too big)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--ack", action="store_true", help="record currently available models as known")
    sub.add_parser("models")
    r = sub.add_parser("run")
    r.add_argument("--main", choices=["claude", "codex", "agy"], default=MAIN, help="main agent for worker preference")
    r.add_argument("--level", choices=list(LEVELS))
    r.add_argument("--skip", choices=["agy", "gpt"], help="with --level: do not use this vendor")
    r.add_argument("--continue", dest="cont", metavar="RUN_ID")
    r.add_argument("--verify", action="append", default=[], metavar="CMD", help="run by this script afterwards")
    r.add_argument("--diff", type=int, default=80, help="show the diff if it has at most this many lines")
    r.add_argument("--agent", choices=["agy", "gpt"])
    r.add_argument("--model")
    r.add_argument("--effort")
    r.add_argument("--dir", type=os.path.abspath)
    r.add_argument("--brief", type=os.path.abspath, help="file; default is stdin")
    r.add_argument("--write", action="store_true")
    r.add_argument("--allow", action="append", default=[], metavar="CMD",
                   help="agy only: a shell command it may run, e.g. 'npm run build' (repeatable)")
    r.set_defaults(session=None)
    r.add_argument("--image", action="append", type=os.path.abspath, default=[])
    r.add_argument("--timeout", type=int, default=30, help="minutes")
    r.add_argument("--max-chars", type=int, default=1800)
    u = sub.add_parser("undo")
    u.add_argument("run_id")
    args = ap.parse_args(argv)
    leave_caller_dir()
    return (check(ack=args.ack) if args.cmd == "check"
            else models() if args.cmd == "models"
            else run(args) if args.cmd == "run" else undo(args))


if __name__ == "__main__":
    for s in (sys.stdin, sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
