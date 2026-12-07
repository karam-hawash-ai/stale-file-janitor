#!/usr/bin/env python3
"""stale-file-janitor: delete temporary files and caches that have not been used for N days.

    python janitor.py init                              # create your config from the example
    python janitor.py run [--dry-run] [--only RULE]     # what the daily schedule runs
    python janitor.py mark   <dir> [--days 30] [--note "what this is"]   # this folder is temporary
    python janitor.py touch  <dir>                      # still needed: restart its clock
    python janitor.py unmark <dir>                      # keep it for good
    python janitor.py status                            # last run + marked folders
    python janitor.py install-skill                     # give Claude Code the janitor-marking skill
    python janitor.py snippet                           # text for your global CLAUDE.md
    python janitor.py install-schedule [--dry-run]      # run `run` daily (Windows / macOS / Linux)
    python janitor.py uninstall-schedule [--dry-run]

"Used" means something inside was WRITTEN or CREATED. Merely reading does not count: virus scanners,
indexers and backup tools open every file now and then, so last-access times are refreshed by software
and would never expire. A folder that is only read but still needed gets `touch`ed (or is a cache
that simply rebuilds).

Safety design
  * Every item is renamed before it is deleted. On Windows the rename fails while any process has a
    file open inside the item (or sits in it), so nothing in use is deleted. On Linux and macOS a
    rename always works, so an extra check (/proc, or `lsof`) looks for open files and working folders.
  * Symlinks, junctions and other reparse points are never followed, and never deleted through.
  * Protected paths are refused even when marked: your home folder, Desktop/Documents/Downloads,
    system folders, and every pattern in the config's "protect" list (a pattern protects the matching
    folder and everything inside it, and a folder that contains a protected folder is never deleted).
  * One run deletes at most `max_delete_gb_per_run`, then stops and logs.
  * `--dry-run` shows exactly what would go and changes nothing.
Python 3.9+, standard library only.
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

__version__ = "1.0.0"

KIT_DIR = Path(__file__).resolve().parent
IS_WIN = os.name == "nt"
OS_NAME = "windows" if IS_WIN else ("macos" if sys.platform == "darwin" else "linux")
MARKER = ".janitor-temp"
TRASH_PREFIX = ".janitor-del-"
DAY = 86400
GB = 1 << 30
NO_WINDOW = 0x08000000 if IS_WIN else 0
LOCK_STALE_SECONDS = 3 * 3600
SKIP_FOR_AGE = {"node_modules", ".git", "__pycache__", ".next", ".turbo"}
SKIP_FOR_SEARCH = SKIP_FOR_AGE | {".venv", "venv", "site-packages", "worktrees", "Library", "AppData",
                                  "$RECYCLE.BIN", "System Volume Information"}


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


class ConfigError(Exception):
    """The config file is missing or wrong. The message says what to fix."""


# --------------------------------------------------------------------------- paths and state

def expand(p: str) -> str:
    """Expand {{HOME}}, {{TEMP}}, ~ and environment variables ($VAR, %VAR%) in a config path."""
    p = p.replace("{{HOME}}", os.path.expanduser("~")).replace("{{TEMP}}", tempfile.gettempdir())
    if "{{" in p:
        raise ConfigError(f"unknown placeholder in {p!r} (only {{{{HOME}}}} and {{{{TEMP}}}} exist)")
    return os.path.normpath(os.path.expandvars(os.path.expanduser(p)))


def state_dir(override: str | None = None) -> Path:
    raw = override or os.environ.get("JANITOR_STATE_DIR")
    return Path(expand(raw)) if raw else Path(os.path.expanduser("~")) / ".stale-file-janitor"


def config_path(override: str | None = None, state: Path | None = None) -> Path:
    raw = override or os.environ.get("JANITOR_CONFIG")
    return Path(expand(raw)) if raw else (state or state_dir()) / "janitor.json"


def norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def is_link_stat(st: os.stat_result) -> bool:
    """Symlink, junction or any other reparse point (cloud placeholders included)."""
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def link_path(path: str) -> bool:
    try:
        return is_link_stat(os.stat(path, follow_symlinks=False))
    except OSError:
        return True


def stamp(st: os.stat_result) -> float:
    """Newest write or creation time of one entry. Windows and macOS know a creation time (a copied
    file keeps its old modified time but counts as new); Linux uses the modified time only, because
    its change time moves on every rename and chmod."""
    created = getattr(st, "st_birthtime", None)
    if created is None and IS_WIN:
        created = st.st_ctime
    return max(st.st_mtime, created) if created else st.st_mtime


def last_used(path: str, now: float, skip: set[str] = SKIP_FOR_AGE) -> tuple[float, int]:
    """(newest write/creation time of anything inside `path`, total size in bytes). Never follows
    links. A folder that cannot be read completely counts as used right now, so it is kept."""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return now, 0
    newest = stamp(st)
    if not stat.S_ISDIR(st.st_mode) or is_link_stat(st):
        return newest, st.st_size
    size, stack = 0, [_long(path)]
    base = _long(path)
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            return now, size
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    return now, size
                if is_link_stat(s):
                    continue
                if stat.S_ISDIR(s.st_mode):
                    # Skip the folder if it, or any folder above it, is churn (node_modules/pkg too).
                    if not any(part in skip for part in os.path.relpath(e.path, base).split(os.sep)):
                        newest = max(newest, stamp(s))
                    stack.append(e.path)            # always counted in the size
                    continue
                if stat.S_ISSOCK(s.st_mode) or stat.S_ISFIFO(s.st_mode):
                    return now, size                # a live socket or pipe (tmux, ssh-agent): in use
                size += s.st_size
                rel = os.path.relpath(e.path, base).split(os.sep)[:-1]
                if not any(part in skip for part in rel):
                    newest = max(newest, stamp(s))
    return newest, size


def walk_dirs(root: str, skip: set[str] | frozenset = frozenset(), max_depth: int | None = None):
    """Yield `root` and every real subfolder (links are never entered)."""
    stack = [(root, 0)]
    while stack:
        d, depth = stack.pop()
        yield d
        if max_depth is not None and depth + 1 > max_depth:
            continue
        try:
            entries = list(os.scandir(_long(d)))
        except OSError:
            continue
        for e in entries:
            try:
                s = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(s.st_mode) and not is_link_stat(s) and e.name not in skip \
                    and not e.name.startswith(TRASH_PREFIX):
                stack.append((os.path.join(d, e.name), depth + 1))


def _long(path: str) -> str:
    """Windows: allow paths longer than 260 characters."""
    if IS_WIN and not path.startswith("\\\\?\\"):
        return "\\\\?\\" + os.path.abspath(path)
    return path


def _unlink(path: str, st: os.stat_result) -> None:
    if IS_WIN and is_link_stat(st) and getattr(st, "st_file_attributes", 0) & 0x10:
        os.rmdir(path)                              # junction / directory symlink: the link only
        return
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.unlink(path)


def rmtree_safe(path: str) -> None:
    """Delete a file, link or whole folder. Links are removed, never entered."""
    path = _long(path)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or is_link_stat(st):
        _unlink(path, st)
        return
    dirs, stack = [], [path]
    while stack:
        d = stack.pop()
        dirs.append(d)
        with os.scandir(d) as it:
            for e in it:
                s = e.stat(follow_symlinks=False)
                if stat.S_ISDIR(s.st_mode) and not is_link_stat(s):
                    stack.append(e.path)
                else:
                    _unlink(e.path, s)
    for d in reversed(dirs):                        # children are always listed after their parent
        try:
            os.rmdir(d)
        except PermissionError:
            os.chmod(d, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            os.rmdir(d)


# --------------------------------------------------------------------------- processes

def running_processes() -> list[tuple[str, str]] | None:
    """[(name, command line)] in lower case, or None when the list cannot be read."""
    try:
        if IS_WIN:
            ps = "Get-CimInstance Win32_Process | ForEach-Object { $_.Name + [char]9 + $_.CommandLine }"
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                                 text=True, timeout=60, creationflags=NO_WINDOW)
            rows = [l.split("\t", 1) for l in out.stdout.splitlines() if l.strip()]
            return [(r[0].lower(), (r[1] if len(r) > 1 else "").lower()) for r in rows] \
                if out.returncode == 0 else None
        out = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            return None
        res = []
        for line in out.stdout.splitlines():
            line = line.strip()
            if line:
                res.append((os.path.basename(line.split()[0]).lower(), line.lower()))
        return res
    except (OSError, subprocess.SubprocessError):
        return None


def posix_in_use(path: str) -> bool:
    """Best effort on Linux/macOS (where a rename never fails): is a process working inside `path`
    or holding a file in it open? Unknown counts as in use."""
    real = os.path.realpath(path)
    prefix = real + os.sep
    if sys.platform.startswith("linux") and os.path.isdir("/proc"):
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            targets = []
            try:
                targets.append(os.readlink(f"/proc/{pid}/cwd"))
                for fd in os.listdir(f"/proc/{pid}/fd"):
                    try:
                        targets.append(os.readlink(f"/proc/{pid}/fd/{fd}"))
                    except OSError:
                        pass
            except OSError:
                pass                                # another user's process, or already gone
            if any(t == real or t.startswith(prefix) for t in targets):
                return True
        return False
    lsof = shutil.which("lsof")
    if not lsof:
        return False
    try:
        args = [lsof, "-t", "+D", real] if os.path.isdir(real) else [lsof, "-t", "--", real]
        out = subprocess.run(args, capture_output=True, text=True, timeout=30)
        return bool(out.stdout.strip())
    except subprocess.TimeoutExpired:
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- config

RULE_TYPES = ("children", "worktrees", "markers", "command")


def load_config_text(text: str, path: str = "config") -> dict:
    try:
        raw = json.loads(text)
    except ValueError as e:
        raise ConfigError(f"{path} is not valid JSON: {e}")
    return validate_config(raw, path)


def load_config(path: Path) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path}\nCreate it with: python janitor.py init")
    return load_config_text(text, str(path))


def validate_config(raw, path: str) -> dict:
    cfg = {"max_delete_gb_per_run": 50, "default_days": 30, "min_days": 1, "protect": [], "rules": []}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: the top level must be a JSON object")
    cfg.update({k: v for k, v in raw.items() if not k.startswith("_")})
    for key in ("max_delete_gb_per_run", "default_days", "min_days"):
        if not isinstance(cfg[key], (int, float)) or isinstance(cfg[key], bool) or cfg[key] <= 0:
            raise ConfigError(f"{path}: {key} must be a positive number")
    if not isinstance(cfg["protect"], list) or not all(isinstance(x, str) for x in cfg["protect"]):
        raise ConfigError(f"{path}: protect must be a list of path patterns")
    if not isinstance(cfg["rules"], list):
        raise ConfigError(f"{path}: rules must be a list")
    names = set()
    for r in cfg["rules"]:
        if not isinstance(r, dict) or "name" not in r or "type" not in r:
            raise ConfigError(f"{path}: every rule needs a name and a type")
        if r["name"] in names:
            raise ConfigError(f"{path}: duplicate rule name {r['name']!r}")
        names.add(r["name"])
        if r["type"] not in RULE_TYPES:
            raise ConfigError(f"{path}: rule {r['name']!r} has unknown type {r['type']!r} "
                              f"(use one of {', '.join(RULE_TYPES)})")
        for key in ("roots", "search"):
            if key in r and not (isinstance(r[key], list) and all(isinstance(x, str) for x in r[key])):
                raise ConfigError(f"{path}: rule {r['name']!r}: {key} must be a list of strings")
        if r["type"] == "children" and not r.get("roots"):
            raise ConfigError(f"{path}: rule {r['name']!r} (children) needs roots")
        if r["type"] == "command" and not (isinstance(r.get("cmd"), list) and r["cmd"]):
            raise ConfigError(f"{path}: rule {r['name']!r} (command) needs cmd as a list")
        if "days" in r and (not isinstance(r["days"], (int, float)) or r["days"] <= 0):
            raise ConfigError(f"{path}: rule {r['name']!r}: days must be a positive number")
    return cfg


# --------------------------------------------------------------------------- the janitor

class Janitor:
    def __init__(self, cfg: dict, state: Path, dry: bool = False, now: float | None = None,
                 quiet: bool = False):
        self.cfg, self.state, self.dry = cfg, Path(state), dry
        self.now = time.time() if now is None else now
        self.quiet = quiet
        self.deleted_bytes = 0
        self.errors = 0
        self.summary: dict[str, dict] = {}
        self.registry = self.state / "marked.txt"
        self.logs = self.state / "logs"
        self.patterns = [os.path.normcase(expand(p)) for p in cfg["protect"]]
        home = norm(expand("{{HOME}}"))
        user_dirs = [os.path.join(home, d) for d in ("Desktop", "Documents", "Downloads", "Pictures",
                                                      "Music", "Movies", "Videos", "Public", ".ssh",
                                                      ".gnupg", ".aws", ".kube")]
        self.never = {home, *map(norm, user_dirs)}          # themselves and every parent of them
        self.inside: list[str] = []                         # themselves and everything inside
        if IS_WIN:
            self.never.add(os.path.dirname(home))
            for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
                if os.environ.get(var):
                    self.inside.append(norm(os.environ[var]))
        else:
            self.never |= {norm(p) for p in ("/", "/var", "/home", "/Users", "/opt", "/root", "/private",
                                             "/private/var")}
            self.inside = [norm(p) for p in ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64",
                                             "/proc", "/sbin", "/sys", "/usr", "/System", "/Library",
                                             "/Applications", "/private/etc")]

    # ---- logging
    def log(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
        try:
            self.logs.mkdir(parents=True, exist_ok=True)
            with open(self.logs / f"janitor-{time.strftime('%Y-%m')}.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
        if not self.quiet:
            print(line)

    def rec(self, rule: str) -> dict:
        return self.summary.setdefault(rule, {"deleted": 0, "gb": 0.0, "skipped_in_use": 0})

    def days_for(self, r: dict, override: float | None = None) -> float:
        d = r.get("days", self.cfg["default_days"]) if override is None else override
        return max(d, self.cfg["min_days"])

    # ---- protection
    def _pattern_hit(self, p: str) -> str | None:
        for pat in self.patterns:
            if fnmatch.fnmatch(p, pat):
                return pat
        return None

    def _never(self, p: str) -> str | None:
        """Why folder `p` (normalised) must never be deleted or used as a root, else None."""
        for e in self.never:
            if p == e or e.startswith(p.rstrip(os.sep) + os.sep):
                return "your home or a personal/system folder"
        for s in self.inside:
            if p == s or p.startswith(s + os.sep):
                return "a system folder"
        q = p
        while True:                                          # a pattern protects everything inside too
            hit = self._pattern_hit(q)
            if hit:
                return f"protected by the config ({hit})"
            parent = os.path.dirname(q)
            if parent == q:
                return None
            q = parent

    def protected(self, path: str) -> str | None:
        p = norm(path)
        if len(Path(p).parts) < 3:
            return "too close to a drive root"
        return self._never(p)

    def guard_root(self, root: str) -> str | None:
        return self._never(norm(root))

    def contains_protected(self, path: str) -> str | None:
        """A folder holding a protected folder deeper down is never deleted as a whole."""
        for d in walk_dirs(path):
            p = norm(d)
            if p == norm(path):
                continue
            hit = self._pattern_hit(p)
            if hit or p in self.never:
                return f"contains a protected folder ({d})"
        return None

    # ---- deleting
    def finish_trash(self, path: str, rule: str) -> None:
        """Finish a delete that an earlier run started (renamed, then interrupted)."""
        if self.dry:
            self.log(f"[{rule}] would finish an interrupted delete: {path}")
            return
        try:
            rmtree_safe(path)
            self.log(f"[{rule}] finished an interrupted delete: {path}")
        except OSError as e:
            self.log(f"[{rule}] could not finish {path}: {e}")

    def remove(self, path: str, rule: str, idle: float, size: int) -> bool:
        """Delete one item safely. True when it is gone (or would be, on a dry run)."""
        why = self.protected(path) or self.contains_protected(path)
        if why:
            self.log(f"[{rule}] SKIP {path}: {why}")
            return False
        if not IS_WIN:
            try:
                if os.lstat(path).st_uid != os.getuid():
                    self.log(f"[{rule}] SKIP {path}: not owned by you")
                    return False
            except OSError:
                return False
        cap = self.cfg["max_delete_gb_per_run"] * GB
        if self.deleted_bytes + size > cap:
            self.log(f"[{rule}] STOP per-run cap of {self.cfg['max_delete_gb_per_run']} GB reached; "
                     f"{path} waits for the next run")
            return False
        rec = self.rec(rule)
        if self.dry:
            self.log(f"[{rule}] would delete {human(size):>9}  idle {idle:5.1f} d  {path}")
            rec["deleted"] += 1
            rec["gb"] += size / GB
            self.deleted_bytes += size
            return True
        if not IS_WIN and posix_in_use(path):
            rec["skipped_in_use"] += 1
            self.log(f"[{rule}] in use, kept: {path}")
            return False
        parent, base = os.path.split(os.path.abspath(path))
        trash = os.path.join(parent, f"{TRASH_PREFIX}{int(self.now)}-{base[:60]}")
        n = 0
        while os.path.lexists(trash):
            n += 1
            trash = os.path.join(parent, f"{TRASH_PREFIX}{int(self.now)}-{n}-{base[:60]}")
        try:
            os.rename(path, trash)                  # fails while something holds it open: in use
        except OSError as e:
            rec["skipped_in_use"] += 1
            self.log(f"[{rule}] in use, kept: {path} ({e.strerror or e})")
            return False
        try:
            rmtree_safe(trash)
        except OSError as e:
            self.log(f"[{rule}] partly removed (left {trash}; finished by the next run): {e}")
        self.deleted_bytes += size
        rec["deleted"] += 1
        rec["gb"] += size / GB
        self.log(f"[{rule}] deleted {human(size):>9}  idle {idle:5.1f} d  {path}")
        return not os.path.lexists(trash)

    # ---- rules
    def rule_children(self, r: dict) -> None:
        """Every direct child of each root is one item; it goes when nothing inside was used for N days."""
        days = self.days_for(r)
        for pattern in r["roots"]:
            for root in sorted(glob.glob(expand(pattern))):
                why = self.guard_root(root)
                if why:
                    self.log(f"[{r['name']}] root refused: {root} is {why}")
                    continue
                try:
                    kids = list(os.scandir(root))
                except OSError:
                    continue
                for e in kids:
                    if e.name.startswith(TRASH_PREFIX):
                        self.finish_trash(e.path, r["name"])
                        continue
                    if any(fnmatch.fnmatch(e.name, x) for x in r.get("exclude", [])):
                        continue
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or is_link_stat(st)):
                        continue                    # sockets, pipes, devices are never ours to delete
                    newest, size = last_used(e.path, self.now)
                    idle = (self.now - newest) / DAY
                    if idle >= days and size >= r.get("min_mb", 0) * (1 << 20):
                        self.remove(e.path, r["name"], idle, size)

    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], capture_output=True, text=True, creationflags=NO_WINDOW)

    def find_dirs(self, roots: list[str], name: str, max_depth: int) -> list[str]:
        found: list[str] = []
        for root in roots:
            for d in walk_dirs(expand(root), SKIP_FOR_SEARCH | {name}, max_depth):
                cand = os.path.join(d, name)
                if os.path.isdir(cand) and not link_path(cand) and cand not in found:
                    found.append(cand)
        return found

    def rule_worktrees(self, r: dict) -> None:
        """Claude Code agent worktrees (<repo>/.claude/worktrees/*). A clean registered worktree idle
        N days goes through `git worktree remove` (its branch and commits stay in the repo). A folder
        git no longer knows (an orphan) goes after `orphan_days`. A worktree with uncommitted changes
        is never touched."""
        if not shutil.which("git"):
            self.log(f"[{r['name']}] skipped: git not found")
            return
        days = self.days_for(r)
        samepath = lambda p: os.path.normcase(os.path.realpath(p))      # noqa: E731
        for claude_dir in self.find_dirs(r.get("search", []), ".claude", r.get("max_depth", 5)):
            wt_root = os.path.join(claude_dir, "worktrees")
            if not os.path.isdir(wt_root) or link_path(wt_root):
                continue
            repo = os.path.dirname(claude_dir)
            listed = self.git("-C", repo, "worktree", "list", "--porcelain")
            if listed.returncode != 0:
                self.log(f"[{r['name']}] skipped {repo}: git cannot read it ({listed.stderr.strip()[:120]})")
                continue
            out = listed.stdout
            registered = {samepath(l[9:].strip()) for l in out.splitlines() if l.startswith("worktree ")}
            for e in list(os.scandir(wt_root)):
                if e.name.startswith(TRASH_PREFIX):
                    self.finish_trash(e.path, r["name"])
                    continue
                if not e.is_dir(follow_symlinks=False) or link_path(e.path):
                    continue
                newest, size = last_used(e.path, self.now)
                idle = (self.now - newest) / DAY
                if samepath(e.path) not in registered:
                    if idle >= self.days_for(r, r.get("orphan_days", 7)):
                        self.remove(e.path, r["name"] + ":orphan", idle, size)
                    continue
                if idle < days:
                    continue
                if self.git("-C", e.path, "status", "--porcelain").stdout.strip():
                    self.log(f"[{r['name']}] kept {e.path}: uncommitted changes (idle {idle:.0f} d)")
                    continue
                head = self.git("-C", e.path, "rev-parse", "--verify", "-q", "HEAD")
                if head.returncode == 0 and not self.git("-C", e.path, "for-each-ref", "--contains", "HEAD", "refs/heads",
                                                                          "refs/remotes", "refs/tags").stdout.strip():
                    self.log(f"[{r['name']}] kept {e.path}: commits that no branch or tag contains (detached HEAD)")
                    continue
                if self.dry:
                    self.remove(e.path, r["name"], idle, size)
                    continue
                if self.deleted_bytes + size > self.cfg["max_delete_gb_per_run"] * GB:
                    self.log(f"[{r['name']}] STOP per-run cap reached; {e.path} waits")
                    continue
                res = self.git("-C", repo, "worktree", "remove", e.path)
                if res.returncode == 0:
                    self.deleted_bytes += size
                    rec = self.rec(r["name"])
                    rec["deleted"] += 1
                    rec["gb"] += size / GB
                    self.log(f"[{r['name']}] git worktree remove {human(size):>9}  idle {idle:5.1f} d  {e.path}")
                else:
                    self.log(f"[{r['name']}] kept {e.path}: {res.stderr.strip()[:200]}")
            self.git("-C", repo, "worktree", "prune")

    def read_marker(self, d: str) -> dict:
        try:
            data = json.loads(Path(d, MARKER).read_text(encoding="utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def rule_markers(self, r: dict) -> None:
        """Folders a session or you marked as temporary (`janitor.py mark`)."""
        paths: set[str] = set()
        if self.registry.exists():
            paths |= {l.strip() for l in self.registry.read_text(encoding="utf-8").splitlines() if l.strip()}
        stampfile = self.state / "last_discovery"
        search = r.get("search", [])
        if search and (not stampfile.exists() or
                       (self.now - stampfile.stat().st_mtime) / DAY >= r.get("discover_every_days", 7)):
            for root in search:
                for d in walk_dirs(expand(root), SKIP_FOR_SEARCH):
                    if os.path.isfile(os.path.join(d, MARKER)):
                        paths.add(d)
            if not self.dry:
                self.state.mkdir(parents=True, exist_ok=True)
                stampfile.touch()
        keep: set[str] = set()
        for d in sorted(paths):
            if not os.path.isfile(os.path.join(d, MARKER)) or link_path(os.path.join(d, MARKER)):
                continue                            # marker gone: no longer marked, drop it from the list
            days = self.days_for(r, self.read_marker(d).get("days", r.get("days", self.cfg["default_days"])))
            newest, size = last_used(d, self.now)
            idle = (self.now - newest) / DAY
            if idle >= days:
                if not self.remove(d, r["name"], idle, size):
                    keep.add(d)
            else:
                keep.add(d)
        if not self.dry:
            self.state.mkdir(parents=True, exist_ok=True)
            self.registry.write_text("".join(p + "\n" for p in sorted(keep)), encoding="utf-8")

    def rule_command(self, r: dict) -> None:
        """A tool's own cleanup command (uv cache prune, npm cache verify), run only when that tool
        is not running right now."""
        names = [n.lower() for n in r.get("unless_running", [])]
        paths = r.get("unless_in_use", [])
        paths = [paths] if isinstance(paths, str) else paths
        if names or paths:
            procs = running_processes()
            if procs is None:
                self.log(f"[{r['name']}] skipped: cannot read the process list")
                return
            busy = [n for n, c in procs if n in names or any(expand(p).lower() in c for p in paths)]
            if busy:
                self.log(f"[{r['name']}] skipped: in use right now ({busy[0]})")
                return
        exe = shutil.which(r["cmd"][0])
        if not exe:
            self.log(f"[{r['name']}] skipped: {r['cmd'][0]} not found")
            return
        if self.dry:
            self.log(f"[{r['name']}] would run: {' '.join(r['cmd'])}")
            return
        try:
            res = subprocess.run([exe, *r["cmd"][1:]], capture_output=True, text=True,
                                 creationflags=NO_WINDOW, timeout=1800)
        except subprocess.TimeoutExpired:
            self.log(f"[{r['name']}] gave up after 30 minutes")
            return
        self.log(f"[{r['name']}] ran {' '.join(r['cmd'])}: exit {res.returncode} {res.stdout.strip()[-200:]}")

    def run(self, only: str | None = None) -> int:
        self.log(f"=== run{' (dry run)' if self.dry else ''}  janitor {__version__}  {OS_NAME}")
        handlers = {"children": self.rule_children, "worktrees": self.rule_worktrees,
                    "markers": self.rule_markers, "command": self.rule_command}
        for r in self.cfg["rules"]:
            if only and r["name"] != only:
                continue
            if not r.get("enabled", True):
                continue
            if r.get("os") and OS_NAME not in [x.lower() for x in r["os"]]:
                continue
            try:
                handlers[r["type"]](r)
            except Exception as e:  # noqa: BLE001 - one broken rule must not stop the others
                self.errors += 1
                self.log(f"[{r['name']}] ERROR {type(e).__name__}: {e}")
        total = sum(v["gb"] for v in self.summary.values())
        self.log(f"=== done: {'would free' if self.dry else 'freed'} {human(total * GB)}  " +
                 json.dumps({k: {"n": v["deleted"], "size": human(v["gb"] * GB)} for k, v in self.summary.items()}))
        if not self.dry:
            self.state.mkdir(parents=True, exist_ok=True)
            (self.state / "last_run.json").write_text(json.dumps(
                {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "freed_gb": round(total, 4),
                 "errors": self.errors,
                 "rules": {k: {**v, "gb": round(v["gb"], 4)} for k, v in self.summary.items()}}, indent=2), encoding="utf-8")
        return 1 if self.errors else 0


# --------------------------------------------------------------------------- commands

class Lock:
    """One run at a time (a manual run while the schedule fires)."""

    def __init__(self, state: Path):
        self.path = state / "run.lock"

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE_SECONDS:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                sys.exit("another janitor run is in progress (lock: %s)" % self.path)
        sys.exit("could not take the run lock: %s" % self.path)

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except OSError:
            pass


def lower_priority() -> None:
    try:
        if IS_WIN:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        else:
            os.nice(10)
    except Exception:  # noqa: BLE001 - priority is a nicety
        pass


def get_cfg(args, required: bool = True) -> tuple[dict, Path, Path]:
    """(config, state dir, config path). With required=False a missing config file gives the built-in
    defaults (the built-in protections still apply), so `mark` and `touch` work before `init`."""
    st = state_dir(getattr(args, "state_dir", None))
    cp = config_path(getattr(args, "config", None), st)
    if not required and not cp.exists():
        return load_config_text("{}"), st, cp
    return load_config(cp), st, cp


def cmd_init(args) -> None:
    st = state_dir(getattr(args, "state_dir", None))
    cp = config_path(getattr(args, "config", None), st)
    if cp.exists() and not args.force:
        sys.exit(f"{cp} already exists (use --force to overwrite)")
    cp.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(KIT_DIR / "janitor.example.json", cp)
    print(f"created {cp}\nEdit it, then check it with: python janitor.py run --dry-run")


def cmd_run(args) -> int:
    cfg, st, _cp = get_cfg(args)
    lower_priority()
    now = time.time() + args.pretend_days_later * DAY
    with Lock(st):
        return Janitor(cfg, st, dry=args.dry_run, now=now).run(args.only)


def cmd_mark(args) -> None:
    cfg, st, _cp = get_cfg(args, required=False)
    if args.days < 1:
        sys.exit("--days must be at least 1")
    d = os.path.abspath(expand(args.dir))
    j = Janitor(cfg, st, quiet=True)
    why = j.protected(d) or (j.contains_protected(d) if os.path.isdir(d) else None)
    if why:
        sys.exit(f"refused: {d} is {why}")
    if os.path.lexists(d) and link_path(d):
        sys.exit(f"refused: {d} is a link")
    os.makedirs(d, exist_ok=True)
    Path(d, MARKER).write_text(json.dumps({"days": args.days, "note": args.note,
                                           "marked": time.strftime("%Y-%m-%d %H:%M")}), encoding="utf-8")
    st.mkdir(parents=True, exist_ok=True)
    lines = set(j.registry.read_text(encoding="utf-8").splitlines()) if j.registry.exists() else set()
    lines.add(d)
    j.registry.write_text("".join(l + "\n" for l in sorted(x for x in lines if x)), encoding="utf-8")
    print(f"marked: {d} is deleted after {args.days} days without a write")


def cmd_touch(args) -> None:
    d = os.path.abspath(expand(args.dir))
    if not os.path.isdir(d):
        sys.exit(f"not a folder: {d}")
    m = Path(d, MARKER)
    days = None
    if m.is_file():
        try:
            data = json.loads(m.read_text(encoding="utf-8") or "{}")
            data["touched"] = time.strftime("%Y-%m-%d %H:%M")
            days = data.get("days")
            m.write_text(json.dumps(data), encoding="utf-8")
        except (OSError, ValueError):
            m.write_text(m.read_text(encoding="utf-8"), encoding="utf-8")
    os.utime(d, None)
    print(f"touched: {d} (its clock restarts now" + (f", deleted after {days} idle days)" if days else ")"))


def cmd_unmark(args) -> None:
    cfg, st, _cp = get_cfg(args, required=False)
    d = os.path.abspath(expand(args.dir))
    m = Path(d, MARKER)
    if m.is_file():
        m.unlink()
    j = Janitor(cfg, st, quiet=True)
    if j.registry.exists():
        keep = [l for l in j.registry.read_text(encoding="utf-8").splitlines() if l and norm(l) != norm(d)]
        j.registry.write_text("".join(l + "\n" for l in keep), encoding="utf-8")
    print(f"unmarked: {d} stays for good")


def cmd_status(args) -> None:
    st = state_dir(getattr(args, "state_dir", None))
    cp = config_path(getattr(args, "config", None), st)
    if not cp.exists():
        print(f"config: {cp} MISSING: run python janitor.py init")
    else:
        try:
            print(f"config: {cp} (valid, {len(load_config(cp)['rules'])} rules)")
        except ConfigError as e:
            sys.exit(f"config problem: {e}")
    p = st / "last_run.json"
    print(p.read_text(encoding="utf-8") if p.exists() else "no real run yet")
    reg = st / "marked.txt"
    if reg.exists():
        print(f"marked folders: {len([l for l in reg.read_text(encoding='utf-8').splitlines() if l.strip()])}")


def fill(text: str, args) -> str:
    st = state_dir(getattr(args, "state_dir", None))
    cp = config_path(getattr(args, "config", None), st)
    days = 30
    if cp.exists():
        try:
            days = int(load_config(cp)["default_days"])
        except (ConfigError, ValueError):
            pass
    return (text.replace("{{JANITOR_PY}}", str(Path(__file__).resolve()))
            .replace("{{CONFIG_PATH}}", str(cp)).replace("{{DAYS}}", str(days)))


def cmd_install_skill(args) -> None:
    src = KIT_DIR / "skills" / "janitor-marking" / "SKILL.md"
    dest = Path(expand(args.dest)) if args.dest else Path(os.path.expanduser("~")) / ".claude" / "skills"
    target = dest / "janitor-marking" / "SKILL.md"
    text = fill(src.read_text(encoding="utf-8"), args)
    if args.dry_run:
        print(f"would write {target} ({len(text)} bytes, with this kit's janitor.py path filled in)")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(f"installed the janitor-marking skill: {target}")


def cmd_snippet(args) -> None:
    print(fill((KIT_DIR / "skills" / "janitor-marking" / "claude-md-snippet.md").read_text(encoding="utf-8"), args))


def cmd_schedule(args) -> None:
    sys.path.insert(0, str(KIT_DIR))
    import janitor_schedule as schedule              # next to this file
    st = state_dir(getattr(args, "state_dir", None))
    cp = config_path(getattr(args, "config", None), st)
    opts = {"python": sys.executable, "script": str(Path(__file__).resolve()), "config": str(cp),
            "state_dir": getattr(args, "state_dir", None) or os.environ.get("JANITOR_STATE_DIR"),
            "time": args.time, "dry_run": args.dry_run, "platform": args.platform or OS_NAME,
            "backend": args.backend}
    if args.platform and not args.dry_run:
        sys.exit("--platform is only for previewing with --dry-run")
    if args.cmd == "install-schedule":
        if not args.dry_run:
            load_config(cp)                          # never schedule a config that does not load
        schedule.install(opts)
    else:
        schedule.uninstall(opts)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help="config file (default: $JANITOR_CONFIG or "
                        "<state dir>/janitor.json)")
    common.add_argument("--state-dir", default=argparse.SUPPRESS, help="where the janitor keeps its list of "
                        "marked folders, logs and last run (default: $JANITOR_STATE_DIR or ~/.stale-file-janitor)")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 parents=[common])
    ap.add_argument("--version", action="version", version=f"stale-file-janitor {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init", parents=[common], help="create the config from janitor.example.json")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)
    s = sub.add_parser("run", parents=[common], help="delete what is stale (use --dry-run first)")
    s.add_argument("--dry-run", action="store_true", help="list what would be deleted, change nothing")
    s.add_argument("--only", help="run only the rule with this name")
    s.add_argument("--pretend-days-later", type=float, default=0, help="testing: judge ages as if N days later")
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("mark", parents=[common], help="mark a folder as temporary")
    s.add_argument("dir")
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_mark)
    s = sub.add_parser("touch", parents=[common], help="a folder is still needed: restart its clock")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_touch)
    s = sub.add_parser("unmark", parents=[common], help="stop treating a folder as temporary")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_unmark)
    s = sub.add_parser("status", parents=[common], help="config, last real run, marked folders")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("install-skill", parents=[common], help="copy the janitor-marking skill to ~/.claude/skills")
    s.add_argument("--dest", help="skills folder (default ~/.claude/skills)")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_install_skill)
    s = sub.add_parser("snippet", parents=[common], help="print the text to paste into your global CLAUDE.md")
    s.set_defaults(fn=cmd_snippet)
    for name, text in (("install-schedule", "run the janitor every day"),
                       ("uninstall-schedule", "remove the daily schedule")):
        s = sub.add_parser(name, parents=[common], help=text)
        s.add_argument("--time", default="03:30", help="local time of day, HH:MM (default 03:30)")
        s.add_argument("--dry-run", action="store_true", help="print what would be registered, register nothing")
        s.add_argument("--platform", choices=("windows", "macos", "linux"),
                       help="with --dry-run: preview another OS's schedule")
        s.add_argument("--backend", choices=("auto", "systemd", "cron"), default="auto",
                       help="Linux only: systemd user timer or cron (default auto)")
        s.set_defaults(fn=cmd_schedule)
    return ap


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        code = args.fn(args)
    except ConfigError as e:
        sys.exit(f"config problem: {e}")
    sys.exit(code or 0)


if __name__ == "__main__":
    sys.path.insert(0, str(KIT_DIR))
    main()
