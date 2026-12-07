"""Daily schedule for janitor.py on Windows (Task Scheduler), macOS (launchd) and Linux (systemd user
timer or cron). Everything runs as the current user: no administrator rights, no sudo.

Used through `python janitor.py install-schedule [--dry-run]` and `uninstall-schedule`.
With --dry-run nothing is registered: the files and commands it WOULD use are printed.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

KIT_DIR = Path(__file__).resolve().parent
TASK_NAME = "StaleFileJanitor"
LABEL = "dev.stale-file-janitor"
UNIT = "stale-file-janitor"
CRON_TAG = "# stale-file-janitor"


def parse_time(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text.strip())
    if not m:
        sys.exit(f"--time must look like 03:30 (24 hour clock), got {text!r}")
    return int(m.group(1)), int(m.group(2))


def janitor_args(o: dict) -> list[str]:
    """The arguments after the python executable: script, optional --config/--state-dir, then run."""
    args = [o["script"], "--config", o["config"]]
    if o.get("state_dir"):
        args += ["--state-dir", o["state_dir"]]
    return args + ["run"]


def home() -> Path:
    return Path(os.path.expanduser("~"))


def show(title: str, body: str) -> None:
    print(f"--- {title}\n{body.rstrip()}")


def execute(cmd: list[str], dry: bool, ignore_failure: bool = False, stdin: str | None = None) -> None:
    shown = " ".join(shlex.quote(c) if os.name != "nt" else subprocess.list2cmdline([c]) for c in cmd)
    if dry:
        print(f"would run: {shown}")
        return
    print(f"running: {shown}")
    res = subprocess.run(cmd, input=stdin, text=True, capture_output=True)
    if res.returncode != 0 and not ignore_failure:
        sys.exit(f"command failed ({res.returncode}): {shown}\n{res.stderr.strip() or res.stdout.strip()}")


def write(path: Path, text: str, dry: bool) -> None:
    show(f"file {path}", text)
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- Windows

def windows_python(python: str) -> str:
    """pythonw.exe runs without a console window flashing up every night."""
    p = Path(python)
    w = p.with_name("pythonw.exe")
    return str(w) if w.exists() else python


def windows_plan(o: dict, uninstall: bool) -> list[str]:
    ps1 = KIT_DIR / "scripts" / "register-task.ps1"
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), "-TaskName", TASK_NAME]
    if uninstall:
        return cmd + ["-Uninstall"]
    hh, mm = parse_time(o["time"])
    arguments = subprocess.list2cmdline(janitor_args(o))
    return cmd + ["-Execute", windows_python(o["python"]), "-Arguments", arguments,
                  "-WorkingDirectory", str(KIT_DIR), "-Time", f"{hh:02d}:{mm:02d}"]


# --------------------------------------------------------------------------- macOS

def plist_path() -> Path:
    return home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def plist_text(o: dict) -> str:
    hh, mm = parse_time(o["time"])
    items = "\n".join(f"    <string>{escape(a)}</string>" for a in [o["python"], *janitor_args(o)])
    log = escape(str(home() / ".stale-file-janitor" / "launchd.log"))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{items}
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>{hh}</integer>
    <key>Minute</key>
    <integer>{mm}</integer>
  </dict>
  <key>Nice</key>
  <integer>10</integer>
  <key>LowPriorityIO</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{log}</string>
  <key>StandardErrorPath</key>
  <string>{log}</string>
</dict>
</plist>
"""


def uid() -> str:
    return str(os.getuid()) if hasattr(os, "getuid") else "501"


# --------------------------------------------------------------------------- Linux

def systemd_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config") / "systemd" / "user"


def systemd_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def service_text(o: dict) -> str:
    cmd = " ".join(systemd_quote(a) for a in [o["python"], *janitor_args(o)])
    return f"""[Unit]
Description=stale-file-janitor: delete temporary files unused for N days

[Service]
Type=oneshot
ExecStart={cmd}
Nice=10
IOSchedulingClass=idle
"""


def timer_text(o: dict) -> str:
    hh, mm = parse_time(o["time"])
    return f"""[Unit]
Description=Run stale-file-janitor daily

[Timer]
OnCalendar=*-*-* {hh:02d}:{mm:02d}:00
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
"""


def cron_line(o: dict) -> str:
    hh, mm = parse_time(o["time"])
    cmd = " ".join(shlex.quote(a) for a in [o["python"], *janitor_args(o)])
    return f"{mm} {hh} * * * nice -n 10 {cmd} {CRON_TAG}"


def linux_backend(o: dict) -> str:
    want = o.get("backend", "auto")
    if want != "auto":
        return want
    if shutil.which("systemctl"):
        try:
            if subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True).returncode == 0:
                return "systemd"
        except OSError:
            pass
    return "cron"


def current_crontab() -> str:
    try:
        res = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
        return res.stdout if res.returncode == 0 else ""
    except OSError:
        return ""


# --------------------------------------------------------------------------- entry points

def install(o: dict) -> None:
    dry, plat = o["dry_run"], o["platform"]
    print(f"{'DRY RUN: nothing is registered. ' if dry else ''}Schedule for {plat}, daily at {o['time']}, "
          f"current user only.")
    if plat == "windows":
        execute(windows_plan(o, False), dry)
    elif plat == "macos":
        path = plist_path()
        write(path, plist_text(o), dry)
        execute(["launchctl", "bootout", f"gui/{uid()}/{LABEL}"], dry, ignore_failure=True)
        execute(["launchctl", "bootstrap", f"gui/{uid()}", str(path)], dry)
    else:
        backend = linux_backend(o) if not dry or o.get("backend", "auto") != "auto" else "systemd"
        if dry and o.get("backend", "auto") == "auto":
            print("(auto picks systemd when `systemctl --user` works here, otherwise cron; "
                  "preview the other with --backend cron)")
        if backend == "systemd":
            d = systemd_dir()
            write(d / f"{UNIT}.service", service_text(o), dry)
            write(d / f"{UNIT}.timer", timer_text(o), dry)
            execute(["systemctl", "--user", "daemon-reload"], dry)
            execute(["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"], dry)
        else:
            lines = [l for l in current_crontab().splitlines() if CRON_TAG not in l]
            lines.append(cron_line(o))
            text = "\n".join(lines) + "\n"
            show("crontab (new content)", text)
            execute(["crontab", "-"], dry, stdin=text)
    print("done." if not dry else "dry run finished; nothing was changed.")


def uninstall(o: dict) -> None:
    dry, plat = o["dry_run"], o["platform"]
    print(f"{'DRY RUN: nothing is removed. ' if dry else ''}Removing the {plat} schedule.")
    if plat == "windows":
        execute(windows_plan(o, True), dry)
    elif plat == "macos":
        execute(["launchctl", "bootout", f"gui/{uid()}/{LABEL}"], dry, ignore_failure=True)
        print(f"{'would delete' if dry else 'deleting'}: {plist_path()}")
        if not dry:
            plist_path().unlink(missing_ok=True)
    else:
        backend = linux_backend(o) if not dry or o.get("backend", "auto") != "auto" else "systemd"
        if backend == "systemd":
            execute(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"], dry, ignore_failure=True)
            for name in (f"{UNIT}.service", f"{UNIT}.timer"):
                print(f"{'would delete' if dry else 'deleting'}: {systemd_dir() / name}")
                if not dry:
                    (systemd_dir() / name).unlink(missing_ok=True)
            execute(["systemctl", "--user", "daemon-reload"], dry, ignore_failure=True)
        else:
            lines = [l for l in current_crontab().splitlines() if CRON_TAG not in l]
            text = "\n".join(lines) + "\n" if lines else ""
            show("crontab (new content)", text or "(empty)")
            execute(["crontab", "-"] if text else ["crontab", "-r"], dry, ignore_failure=True, stdin=text)
    print("done." if not dry else "dry run finished; nothing was changed.")
