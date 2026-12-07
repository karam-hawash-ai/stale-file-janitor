## Temporary files clean themselves after N days unused

Anything temporary or rebuildable (render intermediates, extracted archives, downloaded sources I will not need
again, test output, scratch copies, agent worktrees) deletes itself after {{DAYS}} days without use, and using it again
restarts the {{DAYS}} days. Finished work (deliverables, source code, original recordings, documents, models) is never temporary.

* The daily job is the stale-file-janitor (`python "{{JANITOR_PY}}"`). Its rules live in `{{CONFIG_PATH}}`.
* Every session marks the temporary folders it creates outside its scratchpad:
  `python "{{JANITOR_PY}}" mark <dir> --days {{DAYS}} --note "<what it is>"`. If one is needed again later and was only
  read, `python "{{JANITOR_PY}}" touch <dir>` restarts its clock.
* Clean up as you finish: delete what you made and know is no longer needed. When unsure, mark it instead of keeping
  it forever. Never delete another session's files, and never run the janitor for real by hand without a dry run first.
