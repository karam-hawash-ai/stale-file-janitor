# Installing stale-file-janitor (instructions for Claude Code)

You are installing a tool that DELETES files on a schedule. Be careful, and follow these steps in order.
The rules that matter most: nothing is deleted for real until the user has seen a dry-run list of their own
config and said yes; the schedule is registered only after that; never point the tool at a folder the user did
not name; never edit protections out of the config.

## 1. Check prerequisites

- `python --version` (or `python3 --version`; on macOS/Linux often only `python3` exists, and on Windows `python` may open
  the Microsoft Store stub, in which case try `py -3`) must be 3.9 or newer. Use that same interpreter for every command
  below, and a stable system install: the daily schedule remembers it. If missing, tell the user and
  point them to https://www.python.org/downloads/ . Stop until it is installed. Use the same interpreter below.
- `git --version` is only needed for the agent-worktree rule. If it is missing, that rule is skipped; tell the user.
- Confirm you are inside this kit's folder (it contains `janitor.py` and `janitor.example.json`). If the user only
  gave you the URL, clone it somewhere permanent first (the schedule will point at it), for example
  `git clone <url> ~/tools/stale-file-janitor`, and `cd` into it. Tell the user where it lives and that it must
  stay there. Your shell does not keep the working folder between calls on every setup: start each command with
  `cd <kit folder> &&`, or call `janitor.py` by its absolute path (the tests need the kit folder as the working folder).

## 2. Dependencies

None: Python standard library only. Do not run `pip install` (pytest is optional; the tests also run with
`python -m unittest`).

## 3. Run the tests first

```
python -m unittest
```

All tests must pass (some skip on other platforms; that is fine). They only touch a throwaway folder under the
system temp directory and a fake home inside it. If one fails, read why, fix the cause, re-run. Do not continue
with a failing suite.

## 4. Ask the user (ONE message)

Show them what the tool does in two sentences (deletes temp folders and caches unused for N days; never deletes
anything in use, never follows links, protected paths refused) and ask:

1. "Which folders should be cleaned?" Offer these, default yes for the first:
   - the system temp folder (`temp` and `claude-scratch` rules),
   - agent worktrees (`<repo>/.claude/worktrees`): ask for the folders where their code lives (default
     `~/projects`, `~/code`, `~/src`),
   - the `uv` / `npm` cache cleanup (only if those tools are installed: check `uv --version`, `npm --version`),
   - on Windows, the crash-dump folder rule (`windows-crash-dumps`, 60 days, shipped with `"enabled": false`; set it to `true` only if they say yes),
   - any extra folder of their own (a render folder, a downloads scratch folder). For each, ask whether the folder
     itself is the scratch area (then it is a `children` root) or whether single folders get marked.
2. "How many days unused before something is deleted?" Default 30.
3. "Anything that must NEVER be touched?" Add each answer to `protect`. Mention that models, raw footage,
   finished deliverables and `.git` folders are the usual candidates.
4. "Install the skill that makes Claude mark its temporary folders, and add a short note to your global
   CLAUDE.md?" Default yes for the skill; the CLAUDE.md note only with their consent.
5. "Run it daily? At what time?" Default 03:30. Do not register anything yet: that comes after the dry run.

No secrets are involved. Do not ask for any.

## 5. Write the user's config

```
python janitor.py init
```

This creates `~/.stale-file-janitor/janitor.json` (it will not overwrite an existing one; if it exists, read it and
merge instead). Edit that file to match the answers: remove rules they declined (or set `"enabled": false`), change
`days`, fill `search` for `agent-worktrees` with their code folders, add their extra folders as `children` rules with
`roots`, add their never-touch patterns to `protect`. Keep valid JSON (see README "Configuration" for every key).
**Every folder left in the config must be one the user named or approved.** The example ships placeholder search
folders (`~/projects`, `~/code`, `~/src`, `~/dev`, `~/work`) and a disabled crash-dump rule: replace the `search` lists with
their folders (an empty list is fine) and set `"enabled": false` on rules they did not choose (and `true` on those they did).
Never delete the `protect` list that ships in the example, and never point a `children` root at their home folder,
Desktop, Documents or Downloads (the tool refuses those anyway).

Then check it loads: `python janitor.py status` must show `config: ... (valid, N rules)`.

## 6. Dry run against the real config, and SHOW the list

```
python janitor.py run --dry-run
```

Read the output. Show the user the full list of `would delete` lines (path, size, idle days) and the `would run`
lines, plus the total. Point out anything surprising (very large items, items in folders they did not mention).
Ask: "This is what a real run would delete right now. Go ahead, or should I narrow the rules or protect
something?" If they want changes, edit the config and dry-run again. Do NOT run the real thing until they say yes.

If the list is empty, that is normal on a fresh machine. Say so.

## 7. First real run (only after the user said yes)

```
python janitor.py run
python janitor.py status
```

Report what it freed and any `kept` / `in use` lines.

## 8. Schedule it (only if the user wants it daily)

Preview first, show the output, then register:

```
python janitor.py install-schedule --dry-run --time 03:30
python janitor.py install-schedule --time 03:30
```

It registers for the current user only (Windows Task Scheduler task `StaleFileJanitor`, macOS launchd agent
`dev.stale-file-janitor`, Linux systemd user timer `stale-file-janitor.timer`, or cron with `--backend cron`). No
admin rights or sudo are needed or allowed; if a command asks for them, stop and tell the user. Tell the user plainly: from now on it deletes, every day, things that become idle later and that they have not
seen in a list; the log (`~/.stale-file-janitor/logs/`) and `python janitor.py run --dry-run` show what happens.
Verify (in PowerShell on Windows):
Windows `Get-ScheduledTask -TaskName StaleFileJanitor`, macOS `launchctl print gui/$(id -u)/dev.stale-file-janitor`,
Linux `systemctl --user list-timers stale-file-janitor.timer` (or `crontab -l`).

## 9. Skill and CLAUDE.md note (if the user agreed)

```
python janitor.py install-skill        # to ~/.claude/skills/janitor-marking/SKILL.md (use --dest for a project)
python janitor.py snippet              # prints the note with the real paths filled in
```

Append the snippet's output to the end of the user's `~/.claude/CLAUDE.md` (create the file if needed; never
overwrite existing content, and show them what you added). Skill changes apply to new Claude Code sessions.

## 10. Report back

Tell the user, briefly:
- where the kit, the config (`janitor.json`), the state folder (`marked.txt`, logs, `last_run.json`) and the
  skill live,
- which rules are active and the day count, what is protected,
- what the first real run freed (or that nothing was due),
- whether the schedule is registered, its time, and how to remove it (`python janitor.py uninstall-schedule`),
- how sessions mark folders (`mark`, `touch`, `unmark`) and that the janitor never deletes in-use or protected
  folders,
- the limits: on Linux/macOS "in use" detection is best effort, and it cannot know what is valuable, so the
  `protect` list is theirs to maintain.
