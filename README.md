# stale-file-janitor

**Give this repo's URL to Claude Code and say: set this up for me.**

Temp folders, caches and agent leftovers delete themselves after N days unused, and using them again restarts
the clock. One small Python file (standard library only), a daily schedule on Windows, macOS or Linux, and a Claude
Code skill so your sessions mark the temporary folders they create instead of leaving them behind.

Why: Claude Code sessions, renders, test runs and agent worktrees leave gigabytes of intermediates in places nobody
cleans. Disks fill "by themselves". A plain "delete everything older than 30 days" script is dangerous (it deletes
what you still use, or what a running program holds open), so this one is built around safety first.

## What it does

- **Cleans on a rule list you control** (`janitor.json`): the children of your temp folder, Claude Code scratchpads,
  Claude Code agent worktrees (`<repo>/.claude/worktrees`, removed with `git worktree remove`, branches stay),
  folders **you or a session marked** as temporary, and the `uv` / `npm` cache cleanup commands when those tools are
  idle.
- **"Used" means written or created, not read.** Virus scanners, indexers and backup tools open every file now and
  then, so last-access times are refreshed by software and would never expire. A folder that is only read but still
  needed gets `touch`ed (restarts its clock).
- **Never deletes what is in use.** Every item is renamed before it is deleted. On Windows the rename fails while a
  process has a file open inside the item (as nearly all programs do), so it is kept. On Linux and macOS (where a rename always works) an extra
  check looks for processes working in or holding files in the item, and a folder holding a live socket or pipe
  (tmux, ssh-agent) counts as in use.
- **Never follows links.** Symlinks, junctions and other reparse points are removed as links, never entered, so
  their targets are untouched.
- **Protected paths are refused, even when marked**: your home folder, Desktop, Documents, Downloads, system folders,
  and every pattern in your `protect` list. A folder that contains a protected folder is never deleted as a whole.
- **Caps and dry runs**: one run deletes at most `max_delete_gb_per_run` (default 50 GB); `--dry-run` shows what
  would go if it ran right now and changes nothing. Deletion is permanent: there is no Recycle Bin or trash.
- **Marking** for sessions: `mark` / `touch` / `unmark`, plus the `janitor-marking` skill that tells Claude to do it.

## Example

```
$ python janitor.py run --dry-run
2026-12-01 10:00:01  === run (dry run)  janitor 1.0.0  windows
2026-12-01 10:00:01  [temp] would delete    1.9 GB  idle  41.2 d  C:\Users\you\AppData\Local\Temp\render-test-4
2026-12-01 10:00:02  [agent-worktrees] would delete  388.0 MB  idle  35.0 d  C:\code\app\.claude\worktrees\fix-login
2026-12-01 10:00:02  [uv-cache-prune] would run: uv cache prune
2026-12-01 10:00:02  === done: would free 2.3 GB  {"temp": {"n": 1, "size": "1.9 GB"}, ...}

$ python janitor.py mark ~/renders/intermediates --days 14 --note "frame dump for the demo video"
marked: /home/you/renders/intermediates is deleted after 14 days without a write
```

## Requirements

- Python 3.9 or newer (`python --version`, or `python3 --version` on macOS/Linux; use that same interpreter for every
  command). No packages to install. The daily schedule remembers the interpreter that ran `install-schedule`, so use
  a stable one (the system Python), not a virtual environment you may delete.
- `git` on the PATH only for the agent-worktree rule (skipped without it).
- Windows 10/11, macOS or Linux. The schedule needs no administrator rights and no sudo.

## What you will be asked

No keys or accounts. Claude asks you, in one message:

1. **Which folders to clean.** The temp folder is on by default. Do you want agent worktrees cleaned, and in which
   code folders? Any caches (`uv`, `npm`)? Any extra folder of your own (for example a render or downloads scratch
   folder)?
2. **How many days** a folder may sit unused before it goes (default 30).
3. **Which folders must never be touched**, on top of the built-in protections.
4. Whether to install the **`janitor-marking` skill** (so Claude marks its temporary folders) and add a short note
   to your global `CLAUDE.md`.
5. Whether to **run it daily**, and at what time (default 03:30), after you have seen a dry-run list.

## Manual setup (if you are not using Claude Code to install)

```bash
python --version                         # 3.9+
python -m unittest                       # the test suite; or: python -m pytest -q
python janitor.py init                   # writes ~/.stale-file-janitor/janitor.json from janitor.example.json
# edit that file (see "Configuration" below), then ALWAYS look first:
python janitor.py run --dry-run
python janitor.py run                    # for real, once you are happy with the list
python janitor.py install-schedule --dry-run   # preview the daily schedule
python janitor.py install-schedule             # register it (current user, no admin)
python janitor.py install-skill                # Claude Code skill into ~/.claude/skills
python janitor.py snippet                      # text to paste into your global CLAUDE.md
```

Remove the schedule with `python janitor.py uninstall-schedule`. The schedule points at this folder's `janitor.py`
by absolute path: keep the folder where it is (or run `install-schedule` again after moving it).

## Configuration

`janitor.example.json` is the starting point (`python janitor.py init` copies it). JSON has no comments, so every key
is explained here. Paths accept `{{HOME}}`, `{{TEMP}}` (the system temp folder), `~` and environment variables
(`$VAR` or `%VAR%`), and `*` wildcards in `roots` and `protect`.

Top level:

| Key | Default | Meaning |
|---|---|---|
| `max_delete_gb_per_run` | `50` | A run stops (and logs it) when it has deleted this much. The rest waits for the next run. |
| `default_days` | `30` | Idle days used by rules that do not set their own `days`. |
| `min_days` | `1` | Floor for every rule and every marker, so a marker with `--days 0` cannot delete fresh work. |
| `protect` | see example | Path patterns that are never deleted, never marked, and never used as a root. A pattern protects the matching folder **and everything inside it**; a folder that contains one is kept whole. Matching is case-insensitive on Windows. |
| `rules` | see below | The list of rules, run in order. |

Every rule has `name` (unique), `type`, optional `days`, optional `enabled` (`false` turns it off) and optional `os`
(a list of `"windows"`, `"macos"`, `"linux"`; the rule is skipped on the others).

| Rule `type` | Keys | What it does |
|---|---|---|
| `children` | `roots` (list of folders or wildcards), `exclude` (name patterns to skip, e.g. `".*"`), `min_mb` (ignore items smaller than this) | Every direct child of each root is one item. It is deleted when nothing inside was written for `days`. Roots that are your home or a personal/system folder are refused. Sockets, pipes and (on Linux/macOS) items owned by other users are skipped. |
| `worktrees` | `search` (folders to look in), `max_depth` (default 5), `days`, `orphan_days` (default 7) | Finds `<repo>/.claude/worktrees/*`. A clean, registered worktree idle `days` is removed with `git worktree remove` (its branch and commits stay). A folder git no longer knows is removed after `orphan_days`. A worktree with uncommitted changes is never touched. |
| `markers` | `search` (optional folders to scan for marker files), `discover_every_days` (default 7) | Folders marked with `janitor.py mark`. Normally found through the list in the state folder; `search` also finds markers the list lost. |
| `command` | `cmd` (list), `unless_running` (process names, skip if any is running), `unless_in_use` (a path; skip if any process command line contains it) | Runs a tool's own cleanup (`uv cache prune`, `npm cache verify`) only when that tool is idle. Skipped when the tool is not installed. |

The shipped rules: `temp` (children of the system temp folder, skipping hidden names and Claude's own folder),
`claude-scratch` (stale session folders inside Claude Code's scratchpad folder, if your platform has one there),
`agent-worktrees`, `marked`, `windows-crash-dumps` (Windows only, shipped disabled), `uv-cache-prune`, `npm-cache-verify`.

How age is measured: the newest write or creation time of anything inside an item (folders named `node_modules`,
`.git`, `__pycache__`, `.next` and `.turbo` are ignored for age, so their churn does not keep an item alive). On Windows
and macOS a freshly copied or extracted file counts as new even if its modified date is old; on Linux only the modified
time counts, so an archive extracted with old dates looks old. A folder the janitor cannot read completely is kept.

Built-in protections (cannot be switched off): your home folder, `Desktop`, `Documents`, `Downloads`, `Pictures`,
`Music`, `Movies`, `Videos`, `Public`, `.ssh`, `.gnupg`, `.aws`, `.kube`, every parent of those, drive roots and anything
less than two levels below a drive root, and the system folders (Windows: the Windows, Program Files and ProgramData
folders; macOS/Linux: `/bin /boot /dev /etc /lib* /proc /sbin /sys /usr /System /Library /Applications` and the
top-level `/var /home /Users /opt /root`). The default `protect` list also keeps any folder that contains a `.git`
folder (a clone), model caches and folders named `models`; remove an entry from your own `protect` list if you want
those cleaned. A worktree's `.git` is a file, not a folder, so agent worktrees are not blocked by that pattern.

Agent worktrees: a clean worktree is removed with `git worktree remove`, which also deletes ignored files inside it
(for example a `.env`). Worktrees whose HEAD holds commits that no branch or tag contains are kept. Folders git does not
list as a worktree ("orphans") are deleted after `orphan_days`, so set it high or disable the rule if you move repos
around. A repo git cannot read is skipped.

Where things live: the config and the janitor's own state (list of marked folders, monthly logs, `last_run.json`)
default to `~/.stale-file-janitor/`. Override with `--config`, `--state-dir`, or the environment variables in
`.env.example`.

## Marking folders from Claude Code sessions

```
python janitor.py install-skill      # copies skills/janitor-marking to ~/.claude/skills with this kit's path filled in
python janitor.py snippet            # prints this text for your global CLAUDE.md:
```

```markdown
## Temporary files clean themselves after N days unused

Anything temporary or rebuildable (render intermediates, extracted archives, downloaded sources I will not need
again, test output, scratch copies, agent worktrees) deletes itself after 30 days without use, and using it again
restarts the 30 days. Finished work (deliverables, source code, raw footage, documents, models) is never temporary.

* The daily job is the stale-file-janitor (`python "<path to janitor.py>"`). Its rules live in `<path to janitor.json>`.
* Every session marks the temporary folders it creates outside its scratchpad:
  `python "<path to janitor.py>" mark <dir> --days 30 --note "<what it is>"`. If one is needed again later and was only
  read, `python "<path to janitor.py>" touch <dir>` restarts its clock.
* Clean up as you finish: delete what you made and know is no longer needed. When unsure, mark it instead of keeping
  it forever. Never delete another session's files, and never run the janitor for real by hand without a dry run first.
```

`snippet` prints the same text with the real paths filled in. Claude adds it to your `~/.claude/CLAUDE.md` only if
you agree.

## What it will not do

- It does not know what is valuable. It deletes whatever matches a rule and has been idle. Put anything precious in
  `protect`, keep rules narrow, and read the dry-run list before the first real run.
- On Linux and macOS, "in use" detection is best effort (open files and working folders; a process that merely plans
  to use a folder later is not seen). The "written in the last N days" rule is the real protection there.
- It does not touch the cloud, the network or any account.

## Troubleshooting

- **`config not found`**: run `python janitor.py init`.
- **A rule says `root refused`**: the root is your home, a personal folder, a system folder or inside a protected
  pattern. Point it at the real temp folder instead.
- **Something I want gone is never deleted**: look at the log for `kept`, `SKIP` or `in use` lines
  (`~/.stale-file-janitor/logs/janitor-YYYY-MM.log`). Common reasons: a fresh file somewhere inside (one new file
  keeps the whole item), a program holds a file open, or a protect pattern matches.
- **`.janitor-del-*` leftovers**: an earlier run was interrupted after renaming; the next run finishes the delete.
- **`another janitor run is in progress`**: a lock file in the state folder (older than 3 hours is ignored).
- **Scheduled task did not run (Windows)**: it runs only while you are logged in, and "run as soon as possible after
  a missed start" is on. Open Task Scheduler, find `StaleFileJanitor`, check Last Run Result.
- **Linux systemd timers and logging out**: a user timer runs only while you are logged in unless you enable lingering
  (`loginctl enable-linger $USER`). `Persistent=true` runs a missed day at the next login or boot. A sleeping laptop
  runs it when it wakes (Task Scheduler `StartWhenAvailable`, launchd and systemd all catch up).
- **`systemctl --user` unavailable**: use `python janitor.py install-schedule --backend cron`.
- **macOS asks for permission** to access some folder: grant the python executable access in System Settings,
  Privacy and Security, or leave that folder out of the rules.

## License

MIT, see `LICENSE`.
