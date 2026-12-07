---
name: janitor-marking
description: Use whenever you create a temporary or rebuildable folder OUTSIDE your own scratchpad (render intermediates, extracted archives, downloaded sources you will not need again, test output, frame dumps, scratch copies, build leftovers), whenever you reuse such a folder later, and at the end of any task that left scratch files behind. Marks the folder with the stale-file-janitor so it deletes itself after N days without a write, restarts that clock when the folder is used again, and cleans up what is known to be finished. Do NOT use it for finished work, user data, source code, raw media or anything the user would be sad to lose.
---

# janitor-marking: temporary folders that clean themselves

The stale-file-janitor deletes temporary things nobody has written to for N days (default 30), once a day, in the
background. This skill is how a Claude Code session cooperates with it so it never leaves a pile of leftovers behind,
and never loses something that is still needed.

`{{JANITOR_PY}}` below is the full path of the installed `janitor.py` (the installer fills it in). If you still see
the braces, find `janitor.py` next to `janitor.example.json` in the kit folder, or ask the user once.

## 1. Mark every temporary folder you create outside your scratchpad

Right after you create a folder you will not keep (only folders YOU created in this session; never one that already
existed, that holds the user's data, or that you merely read from):

```
python "{{JANITOR_PY}}" mark <folder> --days 30 --note "<what it is and which task made it>"
```

- Use it for: render/encode intermediates, extracted archives, downloaded sources you will not need again, test
  output, frame dumps, scratch copies. (A folder that contains a `.git` folder is protected by default, so `mark` refuses it: do not
  mark clones.)
- Pick `--days` honestly: 7 for a throwaway test run, 30 (default) for intermediates you might reuse next week.
- The janitor refuses to mark the user's home, Desktop, Documents, Downloads, system folders and anything on the
  user's protect list. If `mark` says `refused`, do not work around it: put the files somewhere else.
- Marking is cheap and reversible: `python "{{JANITOR_PY}}" unmark <folder>` keeps a folder for good.

## 2. Touch a marked folder when you use it again

"Used" means a file inside was written or created. Merely reading does not count. When you come back to a marked
folder only to read from it (for example you reuse a cached intermediate), restart its clock:

```
python "{{JANITOR_PY}}" touch <folder>
```

## 3. Clean up when you finish

At the end of a task delete what YOU created and know is no longer needed (superseded renders, frame dumps, scratch
copies). When you are unsure whether something is still needed, leave it marked instead of deleting it or keeping
it forever. Never delete another session's files: the janitor handles those once they are idle.

## 4. What this skill never does

- It never marks or deletes finished deliverables, the user's own documents, source code, raw footage or models.
- It never runs `janitor.py run` for real by itself. The daily schedule does that. If the user asks you to run it,
  run `python "{{JANITOR_PY}}" run --dry-run` first and show the list.
- It never edits `janitor.json` to remove protections.
