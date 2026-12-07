# Changelog

## 1.0.0 (2026-12-01)

- First release: cleans temp folders, Claude Code scratchpads, agent worktrees, marked folders and tool caches.
- Cross-platform: Windows, macOS and Linux (link handling, creation-time vs modified-time, temp dir, in-use check
  per OS). Windows-only rules are skipped elsewhere through a per-rule `os` filter.
- Config uses `{{HOME}}`, `{{TEMP}}`, `~` and environment variables; validated with clear error messages.
- Safety rails: folders containing a protected folder are never deleted, protect patterns cover
  everything inside the match, built-in protection for home/personal/system folders, `min_days` floor for markers,
  per-run lock, skips items owned by other users and special files on Linux/macOS, a partly readable folder counts as
  in use, Windows long paths.
- New commands: `init`, `unmark`, `install-schedule` / `uninstall-schedule` (Task Scheduler, launchd, systemd user
  timer or cron, always current user, `--dry-run` preview), `install-skill`, `snippet`.
- New `command` rule options `unless_running` (process names) and `unless_in_use` that work on every OS.
- `janitor-marking` Claude Code skill and a paste-in note for the global CLAUDE.md.
- Test suite (63 tests, `python -m unittest` or pytest) including an end-to-end smoke test on a backdated temp tree.
