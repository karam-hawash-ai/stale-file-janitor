"""Shared test helpers: build temp trees and backdate them so they look unused for N days."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

import janitor  # noqa: E402

DAY = 86400
IS_WIN = os.name == "nt"


def _set_windows_times(path, ts):
    """Windows keeps a creation time that os.utime cannot change: set it (and the others) directly."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    k.SetFileTime.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.FILETIME),
                              ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    # FILE_WRITE_ATTRIBUTES, share all, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    h = k.CreateFileW(str(path), 0x100, 7, None, 3, 0x02000000 | 0x00200000, None)
    if h in (None, 0, 2 ** 64 - 1, 2 ** 32 - 1):
        raise OSError(f"cannot open {path} to set its times")
    try:
        ft = int((ts + 11644473600) * 10_000_000)
        t = wintypes.FILETIME(ft & 0xFFFFFFFF, ft >> 32)
        if not k.SetFileTime(h, ctypes.byref(t), ctypes.byref(t), ctypes.byref(t)):
            raise OSError(f"SetFileTime failed for {path}")
    finally:
        k.CloseHandle(h)


def backdate(path, days):
    """Make `path` (a file, or a whole folder tree, links not followed) look untouched for `days` days."""
    ts = time.time() - days * DAY
    path = str(path)
    entries = []
    if os.path.isfile(path):
        entries.append(path)
    for d, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [x for x in dirs if not janitor.link_path(os.path.join(d, x))]
        entries += [os.path.join(d, f) for f in files if not janitor.link_path(os.path.join(d, f))]
        entries.append(d)
    entries.sort(key=len, reverse=True)             # files and deep folders first, the root last
    for p in entries:
        os.utime(p, (ts, ts))
        if IS_WIN:
            _set_windows_times(p, ts)


def make_dir(path, files=None, size=100):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    for name in files or ["data.bin"]:
        f = path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * size)
    return path


def make_link(link, target):
    """A directory link that needs no admin rights: a junction on Windows, a symlink elsewhere.
    Returns False when the platform refuses."""
    link, target = str(link), str(target)
    if IS_WIN:
        res = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True)
        return res.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


class Sandbox(unittest.TestCase):
    """A throwaway tree. NOTHING outside self.root is ever touched by the tests."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="janitor-test-")).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "state"
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        self._env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "JANITOR_CONFIG", "JANITOR_STATE_DIR")}
        os.environ["HOME"] = os.environ["USERPROFILE"] = str(self.home)
        os.environ.pop("JANITOR_CONFIG", None)
        os.environ.pop("JANITOR_STATE_DIR", None)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.rmtree(self.root)

    @staticmethod
    def rmtree(path):
        try:
            janitor.rmtree_safe(str(path))
        except OSError:
            shutil.rmtree(path, ignore_errors=True)

    def cfg(self, rules, **extra):
        cfg = {"max_delete_gb_per_run": 1, "default_days": 30, "min_days": 1, "protect": [], "rules": rules}
        cfg.update(extra)
        return cfg

    def run_janitor(self, cfg, dry=False, only=None, later_days=0):
        path = self.root / "janitor.json"
        import json
        path.write_text(json.dumps(cfg), encoding="utf-8")
        j = janitor.Janitor(janitor.load_config(path), self.state, dry=dry,
                            now=time.time() + later_days * DAY, quiet=True)
        j.run(only)
        return j
