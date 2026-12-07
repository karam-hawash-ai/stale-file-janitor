# Testing

Date: 2026-12-01. **Tested on Windows 11 only** (Python 3.11 and 3.14). macOS and Linux were **not run on a real
machine**: the code has per-OS branches for them (symlinks, creation times, `/proc` and `lsof` in-use checks, launchd,
systemd, cron), the schedule files for those systems are generated and checked as text, and the tests that need them are
written but were skipped here (marked below). Expect them to pass; treat the first run on those systems as a test.

## 1. Test suite

`python -m unittest` (no dependencies) and `python -m pytest -q` (pytest installed in a throwaway venv) both run the
same 63 tests.

| Run | Result |
|---|---|
| `python -m unittest`, Python 3.11, Windows | 63 tests, OK, 2 skipped (about 9 s) |
| `python -m pytest -q`, Python 3.11, Windows | 61 passed, 2 skipped |
| `python -m unittest`, Python 3.14, Windows | 63 tests, OK, 2 skipped |
| Syntax check against the Python 3.9 grammar (`ast.parse(feature_version=(3, 9))`) | OK (not run on 3.9 itself) |

The 2 skipped tests are Linux-only: a process working inside an item keeps it (`/proc` check), and a folder holding a
live unix socket is kept. They are untested.

What the tests cover, all inside a throwaway folder under the system temp directory with `HOME`/`USERPROFILE` pointed
at a fake home inside it (so nothing outside it is read or changed):

- **Config**: placeholders `{{HOME}}`/`{{TEMP}}`/`~`, unknown placeholder error, the shipped example loads and all its
  paths expand, every kind of bad config gives a message that says what to fix.
- **Protection**: home and personal folders refused, parents of protected folders refused, drive roots and shallow paths
  refused, a pattern protects a folder and everything inside it, a folder containing a protected folder is kept whole,
  a root in the home folder is refused.
- **Deleting (children rule)**: old goes and young stays; one fresh file deep inside keeps the whole item; 29 days stays
  and 31 goes; churn inside `node_modules` does not count as use; dry run deletes nothing and leaves no trash; `exclude`
  and hidden names; `min_mb`; protected pattern items and their parents kept; a link inside an item is removed but its
  target is untouched (junction on Windows); a top-level link item leaves its target alone; **an open file keeps the
  item (Windows)**; per-run cap; a leftover `.janitor-del-*` from an interrupted delete is finished; read-only files
  are deleted; very long paths (over 260 characters on Windows) are measured and deleted; per-rule `os` filter;
  `enabled: false` and `--only`.
- **Marking**: `mark` then expire (3 days idle with a 5 day limit stays, 8 days goes), `touch` restarts the clock,
  `unmark`, `mark` refuses home/Documents/Desktop and config-protected folders and folders containing a protected
  folder, a hand-made marker on a protected folder is not honoured, marker `days: 0` is raised to `min_days`,
  discovery finds markers missing from the list, `touch` on an unmarked folder restarts its age, `mark` works before
  `init`.
- **Worktrees** (real `git`): dry run changes nothing; a clean idle worktree is removed with `git worktree remove`
  and its branch stays; a dirty one, a young one and one with unreferenced detached-HEAD commits are kept; an orphan
  folder is removed; a repo git cannot read is skipped and nothing in it is deleted.
- **Command rules**: missing tool skipped; dry run does not execute; `unless_running` skips when that process runs; one
  broken rule does not stop the others and the run reports `errors: 1`.
- **Schedule**: `install-schedule --dry-run` for Windows, macOS (plist, `StartCalendarInterval`, `launchctl`), Linux
  systemd (`OnCalendar`, `enable --now`) and cron (`30 3 * * *`); dry run writes nothing; bad `--time` rejected;
  `--platform` without `--dry-run` refused; `uninstall-schedule --dry-run`; the PowerShell script's own `-DryRun`
  keeps the quoting of an argument with a space in the path.
- **Skill and snippet**: `install-skill` fills in the path and leaves no `{{` behind, `--dry-run` writes nothing,
  `snippet` has no unfilled placeholders, the skill has valid frontmatter.
- **End-to-end smoke test** (`tests/test_smoke.py`): builds a temp tree, backdates entries with `os.utime` (and sets the
  creation time through `SetFileTime` on Windows, because a copy's creation time counts as use there), then drives
  `janitor.py` as a user would with a config that points ONLY at that tree: `mark` x3, `touch`, `run --dry-run`
  (asserts "would delete" lists the old items and not the young one, and that nothing changed), then a real run while a
  file in one folder is held open. Asserts: old folders and files deleted; a young folder, a folder with one fresh file
  inside, a config-protected folder, a folder containing a protected folder, and a hidden name kept; the busy folder
  kept, then deleted on the next run once released; the junction target untouched; marked-past-its-days deleted,
  marked-within-its-days kept, touched kept; no `.janitor-del-*` leftovers; `marked.txt` rewritten; `last_run.json`
  has `errors: 0`; a second run changes nothing. Also: `init` creates a loadable config and refuses to overwrite;
  a missing config is a clear message, not a traceback.

## 2. Fresh-folder battle test (as a new user's Claude would)

Done on 2026-12-01, twice (the second time after fixes from the first).

- Copied the kit to a new temp folder outside the repo. Ran every command with a **fake home** (`HOME` and
  `USERPROFILE`), a **fake temp folder** (`TEMP`, `TMP`, `TMPDIR`) and a fake `LOCALAPPDATA` pointing at empty folders
  inside that test folder, so `{{TEMP}}` and `{{HOME}}` expanded into the sandbox and no real folder of the machine was
  ever scanned. (`env -i` was not used: Python on Windows needs `SystemRoot`.)
- Followed `CLAUDE.md` step by step: `python --version`, `git --version` -> `python -m unittest` (all pass) ->
  `python janitor.py init` -> seeded the fake temp with a 41 day old render folder (5.7 MB), a fresh folder, a 50 day old
  Claude scratch session, a 90 day old folder containing a `.git` folder, and a real git repo with a 35 day old clean
  agent worktree -> edited the config the way a user's answers would (cache rules off, worktree search folder set) ->
  `status` ("valid, 7 rules") -> `run --dry-run` -> checked nothing changed -> `run`.
- Dry run listed exactly: the render folder, the stale scratch session and the worktree; it printed
  `SKIP ... contains a protected folder` for the clone. The real run deleted exactly those; the fresh folder and the
  clone stayed; `git branch --list` still showed the worktree's branch.
- `mark` on a folder in the fake home, `touch` it, `mark` on the fake home and on its `Documents` -> both refused.
- `install-skill` wrote `.../home/.claude/skills/janitor-marking/SKILL.md` with the real path filled in (no `{{`);
  `snippet` printed the note with real paths.
- `install-schedule --dry-run` and `uninstall-schedule --dry-run` printed the PowerShell command that would be run.
- `pythonw janitor.py run --dry-run` (the interpreter the Windows task uses, no console) wrote its log file.
- Found and fixed during this: sizes were printed as GB with 3 decimals (now `5.7 MB`); `status` only said the config
  exists (now validates it and counts rules); folders with very long paths were unreadable on Windows and would have been
  kept forever (now handled); folders holding a live socket (tmux, ssh-agent) could have been deleted on Linux/macOS
  (now counted as in use); detached-HEAD commits in a worktree could have been lost (now kept); a repo git cannot read
  could have made every worktree look like an orphan (now skipped).

## 3. Not done on purpose, and not possible here

- **No scheduled task was registered, and no `.claude` folder, launch agent, systemd unit or crontab of the real user
  was created.** `install-schedule` and `uninstall-schedule` were exercised with `--dry-run` only (unit tests plus the
  battle test). The PowerShell script parses without errors (`System.Management.Automation.Language.Parser`) and its
  `-DryRun` output was checked, but the real `Register-ScheduledTask` call has **not been executed**. First real run on
  a user's machine is the real test: after `install-schedule`, confirm with `Get-ScheduledTask -TaskName StaleFileJanitor`.
- The janitor was never run (not even `--dry-run`) against a real folder of this machine; every run used the sandbox.
- macOS and Linux paths are untested as described at the top. The macOS plist and the systemd/cron text are checked
  for their key fields only; `launchctl bootstrap` and `systemctl --user enable` were never executed.

## Also run on Linux (2026-12-07)

Ubuntu, Python 3.13, Node 22: 63 tests, 2 skipped as expected. This run found one Linux-only bug, now fixed: a file written inside `node_modules/<pkg>/` refreshed the age of the `<pkg>` folder and so of the whole project, because only the folder's own name was checked against the skip list. Every parent folder is now checked.
