"""Unit tests for janitor.py. Run: python -m unittest   (or: python -m pytest -q)

Every test works inside a throwaway folder under the system temp dir, with HOME/USERPROFILE pointed at
a fake home inside it. Nothing outside that folder is read or changed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import IS_WIN, KIT, Sandbox, backdate, janitor, make_dir, make_link


def CHILDREN(root, **kw):
    return {"name": "t", "type": "children", "roots": [str(root)], "days": 30, **kw}


def run_cli(*args, **kw):
    return subprocess.run([sys.executable, str(KIT / "janitor.py"), *map(str, args)],
                          capture_output=True, text=True, env=dict(os.environ), **kw)


class ExpandAndConfig(Sandbox):
    def test_placeholders(self):
        self.assertEqual(janitor.expand("{{HOME}}/a"), os.path.normpath(str(self.home / "a")))
        self.assertEqual(janitor.expand("{{TEMP}}"), os.path.normpath(tempfile.gettempdir()))
        self.assertEqual(janitor.expand("~/b"), os.path.normpath(str(self.home / "b")))

    def test_unknown_placeholder_is_an_error(self):
        with self.assertRaises(janitor.ConfigError):
            janitor.expand("{{NOPE}}/x")

    def test_example_config_loads(self):
        cfg = janitor.load_config(KIT / "janitor.example.json")
        self.assertGreaterEqual(len(cfg["rules"]), 5)
        for r in cfg["rules"]:                       # every path in it must expand
            for key in ("roots", "search"):
                for p in r.get(key, []):
                    janitor.expand(p)

    def test_bad_configs_say_what_is_wrong(self):
        bad = [({"rules": [{"name": "a", "type": "nope"}]}, "unknown type"),
               ({"rules": [{"name": "a", "type": "children"}]}, "needs roots"),
               ({"rules": [{"name": "a", "type": "command"}]}, "needs cmd"),
               ({"default_days": 0}, "positive"),
               ({"protect": "x"}, "protect"),
               ({"rules": [{"name": "a", "type": "markers"}, {"name": "a", "type": "markers"}]}, "duplicate")]
        p = self.root / "bad.json"
        for raw, word in bad:
            p.write_text(json.dumps(raw))
            with self.assertRaises(janitor.ConfigError) as cm:
                janitor.load_config(p)
            self.assertIn(word, str(cm.exception))
        p.write_text("{not json")
        with self.assertRaises(janitor.ConfigError):
            janitor.load_config(p)
        with self.assertRaises(janitor.ConfigError):
            janitor.load_config(self.root / "missing.json")


class Protection(Sandbox):
    def j(self, protect=()):
        p = self.root / "c.json"
        p.write_text(json.dumps({"protect": list(protect)}))
        return janitor.Janitor(janitor.load_config(p), self.state, quiet=True)

    def test_home_and_user_folders_are_refused(self):
        j = self.j()
        for p in (self.home, self.home / "Documents", self.home / "Desktop", self.home / ".ssh"):
            self.assertIsNotNone(j.protected(str(p)), p)
        self.assertIsNone(j.protected(str(self.home / "scratch" / "x")))

    def test_parents_of_protected_folders_are_refused(self):
        self.assertIsNotNone(self.j().protected(str(self.home.parent)))

    def test_drive_root_and_shallow_paths_refused(self):
        anchor = Path(os.path.abspath(os.sep))
        self.assertIsNotNone(self.j().protected(str(anchor)))
        self.assertIsNotNone(self.j().protected(str(anchor / "one")))

    def test_pattern_protects_folder_and_everything_inside(self):
        j = self.j([f"*{os.sep}keepers"])
        self.assertIsNotNone(j.protected(str(self.root / "a" / "keepers")))
        self.assertIsNotNone(j.protected(str(self.root / "a" / "keepers" / "deep" / "x")))
        self.assertIsNone(j.protected(str(self.root / "a" / "other")))

    def test_folder_containing_a_protected_folder_is_refused(self):
        j = self.j([f"*{os.sep}keepers"])
        make_dir(self.root / "a" / "keepers")
        self.assertIsNotNone(j.contains_protected(str(self.root / "a")))

    def test_roots_in_home_are_refused(self):
        make_dir(self.home / "proj" / "old")
        backdate(self.home / "proj", 99)
        j = self.run_janitor(self.cfg([CHILDREN(self.home)]))
        self.assertTrue((self.home / "proj").exists())
        self.assertEqual(j.summary, {})


class Deleting(Sandbox):
    def test_old_deleted_young_kept(self):
        make_dir(self.tmp / "old")
        make_dir(self.tmp / "young")
        (self.tmp / "old.txt").write_text("x")
        backdate(self.tmp / "old", 40)
        backdate(self.tmp / "old.txt", 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertFalse((self.tmp / "old").exists())
        self.assertFalse((self.tmp / "old.txt").exists())
        self.assertTrue((self.tmp / "young").exists())

    def test_one_fresh_file_keeps_the_whole_folder(self):
        make_dir(self.tmp / "mixed", ["a.bin", "sub/b.bin"])
        backdate(self.tmp / "mixed", 40)
        (self.tmp / "mixed" / "sub" / "fresh.txt").write_text("new")
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertTrue((self.tmp / "mixed" / "a.bin").exists())

    def test_just_over_the_limit_goes_just_under_stays(self):
        make_dir(self.tmp / "edge29")
        make_dir(self.tmp / "edge31")
        backdate(self.tmp / "edge29", 29)
        backdate(self.tmp / "edge31", 31)
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertTrue((self.tmp / "edge29").exists())
        self.assertFalse((self.tmp / "edge31").exists())

    def test_node_modules_churn_does_not_count_as_use(self):
        make_dir(self.tmp / "proj", ["main.py", "node_modules/pkg/index.js"])
        backdate(self.tmp / "proj", 40)
        (self.tmp / "proj" / "node_modules" / "pkg" / "new.js").write_text("x")
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertFalse((self.tmp / "proj").exists())

    def test_dry_run_deletes_nothing_but_reports(self):
        make_dir(self.tmp / "old")
        backdate(self.tmp / "old", 40)
        j = self.run_janitor(self.cfg([CHILDREN(self.tmp)]), dry=True)
        self.assertTrue((self.tmp / "old").exists())
        self.assertEqual(j.summary["t"]["deleted"], 1)
        self.assertFalse(list(self.tmp.glob(".janitor-del-*")))

    def test_exclude_pattern_and_hidden(self):
        for n in (".hidden", "keepme-1", "go"):
            make_dir(self.tmp / n)
            backdate(self.tmp / n, 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp, exclude=[".*", "keepme-*"])]))
        self.assertTrue((self.tmp / ".hidden").exists() and (self.tmp / "keepme-1").exists())
        self.assertFalse((self.tmp / "go").exists())

    def test_min_mb(self):
        make_dir(self.tmp / "tiny", size=10)
        backdate(self.tmp / "tiny", 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp, min_mb=1)]))
        self.assertTrue((self.tmp / "tiny").exists())

    def test_protected_pattern_item_and_its_parent_kept(self):
        make_dir(self.tmp / "precious")
        make_dir(self.tmp / "holder" / "precious")
        backdate(self.tmp / "precious", 40)
        backdate(self.tmp / "holder", 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp)], protect=[f"*{os.sep}precious"]))
        self.assertTrue((self.tmp / "precious").exists())
        self.assertTrue((self.tmp / "holder" / "precious").exists(), "parent of a protected folder must stay")

    def test_link_inside_an_item_is_removed_but_never_followed(self):
        target = make_dir(self.root / "precious", ["important.txt"])
        item = make_dir(self.tmp / "with_link")
        if not make_link(item / "j", target):
            self.skipTest("cannot create a directory link here")
        backdate(item, 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertFalse(item.exists())
        self.assertTrue((target / "important.txt").exists(), "link target must be untouched")

    def test_top_level_link_item_leaves_target_alone(self):
        target = make_dir(self.root / "precious", ["important.txt"])
        if not make_link(self.tmp / "lnk", target):
            self.skipTest("cannot create a directory link here")
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]), later_days=40)
        self.assertFalse(os.path.lexists(self.tmp / "lnk"))
        self.assertTrue((target / "important.txt").exists())

    @unittest.skipUnless(IS_WIN, "an open file blocks the rename only on Windows")
    def test_open_file_keeps_the_item_windows(self):
        make_dir(self.tmp / "busy")
        make_dir(self.tmp / "idle")
        backdate(self.tmp / "busy", 40)
        backdate(self.tmp / "idle", 40)
        with open(self.tmp / "busy" / "data.bin", "rb"):
            j = self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertTrue((self.tmp / "busy").exists())
        self.assertFalse((self.tmp / "idle").exists())
        self.assertEqual(j.summary["t"]["skipped_in_use"], 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "working-folder check is Linux only")
    def test_process_working_inside_keeps_the_item_linux(self):
        make_dir(self.tmp / "busy")
        backdate(self.tmp / "busy", 40)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.tmp / "busy")
        try:
            time.sleep(0.5)
            self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        finally:
            p.kill()
            p.wait()
        self.assertTrue((self.tmp / "busy").exists())

    def test_per_run_cap_stops_deleting(self):
        for n in "abc":
            make_dir(self.tmp / n, size=600_000)
            backdate(self.tmp / n, 40)
        cfg = self.cfg([CHILDREN(self.tmp)], max_delete_gb_per_run=1_000_000 / (1 << 30))
        self.run_janitor(cfg)                          # cap about 1 MB: one 600 KB item fits, two do not
        left = [n for n in "abc" if (self.tmp / n).exists()]
        self.assertEqual(len(left), 2)

    def test_leftover_trash_from_an_interrupted_delete_is_finished(self):
        make_dir(self.tmp / ".janitor-del-123-old")
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertFalse((self.tmp / ".janitor-del-123-old").exists())

    def test_readonly_files_are_deleted(self):
        make_dir(self.tmp / "ro", ["f.txt"])
        os.chmod(self.tmp / "ro" / "f.txt", 0o444)
        backdate(self.tmp / "ro", 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertFalse((self.tmp / "ro").exists())

    @unittest.skipIf(IS_WIN, "unix sockets")
    def test_folder_holding_a_socket_is_kept(self):
        import socket
        make_dir(self.tmp / "tmux-like")
        sock = socket.socket(socket.AF_UNIX)
        short = tempfile.mkdtemp(prefix="s", dir="/tmp")          # unix socket paths are short
        try:
            sock.bind(os.path.join(short, "sock"))
            os.rename(os.path.join(short, "sock"), self.tmp / "tmux-like" / "sock")
            backdate(self.tmp / "tmux-like", 40)
            self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        finally:
            sock.close()
            shutil.rmtree(short, ignore_errors=True)
        self.assertTrue((self.tmp / "tmux-like").exists())

    def test_very_long_paths_are_measured_and_deleted(self):
        deep = self.tmp / "deep"
        for _ in range(12):
            deep = deep / ("d" * 30)                  # well over 260 characters on Windows
        os.makedirs(janitor._long(str(deep)))
        with open(janitor._long(str(deep / "f.txt")), "w") as f:
            f.write("x")
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertTrue((self.tmp / "deep").exists(), "fresh: kept")
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]), later_days=40)
        self.assertFalse((self.tmp / "deep").exists(), "idle: deleted, long path and all")

    def test_os_filter_skips_rules_for_other_systems(self):
        make_dir(self.tmp / "old")
        backdate(self.tmp / "old", 40)
        other = "linux" if janitor.OS_NAME == "windows" else "windows"
        self.run_janitor(self.cfg([CHILDREN(self.tmp, os=[other])]))
        self.assertTrue((self.tmp / "old").exists())
        self.run_janitor(self.cfg([CHILDREN(self.tmp, os=[janitor.OS_NAME])]))
        self.assertFalse((self.tmp / "old").exists())

    def test_disabled_rule_and_only_filter(self):
        make_dir(self.tmp / "old")
        backdate(self.tmp / "old", 40)
        self.run_janitor(self.cfg([CHILDREN(self.tmp, enabled=False)]))
        self.assertTrue((self.tmp / "old").exists())
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]), only="other")
        self.assertTrue((self.tmp / "old").exists())


class Marking(Sandbox):
    def cfgfile(self, protect=()):
        p = self.root / "janitor.json"
        p.write_text(json.dumps(self.cfg([{"name": "marked", "type": "markers", "days": 30}],
                                         protect=list(protect))))
        return p

    def cli(self, *args, protect=()):
        return run_cli("--config", self.cfgfile(protect), "--state-dir", self.state, *args)

    def rules(self, **kw):
        return self.cfg([{"name": "marked", "type": "markers", "days": 30, **kw}])

    def test_mark_then_expire(self):
        d = self.root / "scratch"
        d.mkdir()
        (d / "f").write_text("x")
        self.assertEqual(self.cli("mark", d, "--days", 5, "--note", "test").returncode, 0)
        self.assertTrue((d / janitor.MARKER).exists())
        backdate(d, 3)
        self.run_janitor(self.rules())
        self.assertTrue(d.exists(), "3 days idle, limit 5")
        backdate(d, 8)
        self.run_janitor(self.rules())
        self.assertFalse(d.exists())
        self.assertNotIn(str(d), (self.state / "marked.txt").read_text())

    def test_touch_restarts_the_clock(self):
        d = self.root / "scratch"
        d.mkdir()
        (d / "f").write_text("x")
        self.cli("mark", d, "--days", 5)
        backdate(d, 8)
        self.assertEqual(self.cli("touch", d).returncode, 0)
        self.run_janitor(self.rules())
        self.assertTrue(d.exists())

    def test_unmark_keeps_it_for_good(self):
        d = self.root / "scratch"
        d.mkdir()
        self.cli("mark", d, "--days", 5)
        self.assertEqual(self.cli("unmark", d).returncode, 0)
        backdate(d, 99)
        self.run_janitor(self.rules())
        self.assertTrue(d.exists())

    def test_mark_refuses_protected_places(self):
        for p in (self.home, self.home / "Documents", self.home / "Desktop"):
            res = self.cli("mark", p)
            self.assertNotEqual(res.returncode, 0, p)
            self.assertIn("refused", res.stderr)
        self.assertFalse((self.home / janitor.MARKER).exists())

    def test_mark_refuses_a_folder_that_contains_a_protected_one(self):
        d = make_dir(self.root / "clone" / ".git" / "objects")
        res = self.cli("mark", self.root / "clone", protect=[f"*{os.sep}.git"])
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse((self.root / "clone" / janitor.MARKER).exists())

    def test_mark_refuses_config_protected_places(self):
        res = self.cli("mark", self.root / "vault", protect=[f"*{os.sep}vault"])
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse((self.root / "vault").exists())

    def test_protected_folder_is_not_deleted_even_with_a_hand_made_marker(self):
        d = make_dir(self.root / "vault")
        (d / janitor.MARKER).write_text(json.dumps({"days": 1}))
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "marked.txt").write_text(str(d) + "\n")
        backdate(d, 99)
        self.run_janitor(self.cfg([{"name": "marked", "type": "markers", "days": 30}],
                                  protect=[f"*{os.sep}vault"]))
        self.assertTrue(d.exists())

    def test_marker_days_below_the_minimum_are_raised(self):
        d = make_dir(self.root / "scratch")
        (d / janitor.MARKER).write_text(json.dumps({"days": 0}))
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "marked.txt").write_text(str(d) + "\n")
        self.run_janitor(self.rules())               # just written: idle 0 days < min_days 1
        self.assertTrue(d.exists())

    def test_discovery_finds_markers_that_are_not_in_the_list(self):
        d = make_dir(self.root / "work" / "deep" / "scratch")
        (d / janitor.MARKER).write_text(json.dumps({"days": 2}))
        backdate(d, 5)
        self.run_janitor(self.rules(search=[str(self.root / "work")]))
        self.assertFalse(d.exists())

    def test_touch_on_unmarked_folder_updates_its_age(self):
        d = make_dir(self.tmp / "plain")
        backdate(d, 40)
        self.assertEqual(self.cli("touch", d).returncode, 0)
        self.run_janitor(self.cfg([CHILDREN(self.tmp)]))
        self.assertTrue(d.exists())


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Worktrees(Sandbox):
    def git(self, *a, cwd):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)

    def setUp(self):
        super().setUp()
        self.repo = self.root / "work" / "repo"
        self.repo.mkdir(parents=True)
        self.git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "a.txt").write_text("a")
        self.git("add", ".", cwd=self.repo)
        self.git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "init", cwd=self.repo)
        self.wt = self.repo / ".claude" / "worktrees"
        for name in ("clean", "dirty", "young"):
            self.git("worktree", "add", "-q", "-b", name, str(self.wt / name), cwd=self.repo)
        (self.wt / "dirty" / "a.txt").write_text("changed")
        make_dir(self.wt / "orphan", ["x.txt"])
        for n in ("clean", "dirty", "orphan"):
            backdate(self.wt / n, 40)

    def rules(self):
        return self.cfg([{"name": "wt", "type": "worktrees", "search": [str(self.root / "work")],
                          "max_depth": 3, "days": 30, "orphan_days": 7}])

    def test_dry_run_changes_nothing(self):
        self.run_janitor(self.rules(), dry=True)
        for n in ("clean", "dirty", "orphan", "young"):
            self.assertTrue((self.wt / n).exists(), n)

    def test_detached_head_commits_are_kept(self):
        self.git("worktree", "add", "-q", "--detach", str(self.wt / "detached"), cwd=self.repo)
        (self.wt / "detached" / "n.txt").write_text("n")
        self.git("add", ".", cwd=self.wt / "detached")
        self.git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "lonely",
                 cwd=self.wt / "detached")
        backdate(self.wt / "detached", 40)
        self.run_janitor(self.rules())
        self.assertTrue((self.wt / "detached").exists(), "commit no branch contains: kept")
        self.assertFalse((self.wt / "clean").exists())

    def test_unreadable_repo_is_skipped(self):
        self.git("worktree", "add", "-q", "-b", "later", str(self.wt / "later"), cwd=self.repo)
        backdate(self.wt / "later", 40)
        shutil.move(str(self.repo / ".git"), str(self.root / "gitdir-moved"))   # git can no longer read the repo
        self.run_janitor(self.rules())
        self.assertTrue((self.wt / "later").exists())
        self.assertTrue((self.wt / "orphan").exists(), "nothing deleted when git cannot say what is registered")

    def test_real_run(self):
        self.run_janitor(self.rules())
        self.assertFalse((self.wt / "clean").exists(), "clean idle worktree removed")
        self.assertTrue((self.wt / "dirty").exists(), "uncommitted changes kept")
        self.assertTrue((self.wt / "young").exists(), "recent worktree kept")
        self.assertFalse((self.wt / "orphan").exists(), "orphan folder removed")
        branches = subprocess.run(["git", "branch", "--list", "clean"], cwd=self.repo, capture_output=True,
                                  text=True).stdout
        self.assertIn("clean", branches, "the branch of a removed worktree stays")


class Commands(Sandbox):
    def cmd_rule(self, code, **kw):
        return {"name": "c", "type": "command", "cmd": [sys.executable, "-c", code], **kw}

    def test_command_rule_skips_missing_tool(self):
        j = self.run_janitor(self.cfg([{"name": "c", "type": "command", "cmd": ["definitely-not-a-tool-xyz"]}]))
        self.assertEqual(j.errors, 0)

    def test_command_rule_dry_run_does_not_execute(self):
        marker = self.root / "ran.txt"
        code = f"open({str(marker)!r},'w').write('x')"
        self.run_janitor(self.cfg([self.cmd_rule(code)]), dry=True)
        self.assertFalse(marker.exists())
        self.run_janitor(self.cfg([self.cmd_rule(code)]))
        self.assertTrue(marker.exists())

    def test_command_rule_skips_when_the_tool_is_running(self):
        marker = self.root / "ran.txt"
        code = f"open({str(marker)!r},'w').write('x')"
        me = os.path.basename(sys.executable).lower()
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        try:
            time.sleep(0.5)
            self.run_janitor(self.cfg([self.cmd_rule(code, unless_running=[me])]))
        finally:
            p.kill()
            p.wait()
        self.assertFalse(marker.exists())

    def test_one_broken_rule_does_not_stop_the_others(self):
        make_dir(self.tmp / "old")
        backdate(self.tmp / "old", 40)
        rules = [{"name": "bad", "type": "command", "cmd": [sys.executable], "unless_in_use": 5},
                 CHILDREN(self.tmp)]
        j = self.run_janitor(self.cfg(rules))
        self.assertFalse((self.tmp / "old").exists())
        self.assertEqual(j.errors, 1)


class Schedule(Sandbox):
    def preview(self, plat, *extra, cmd="install-schedule"):
        res = run_cli("--config", self.root / "c.json", "--state-dir", self.state, cmd, "--dry-run",
                      "--platform", plat, *extra)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def test_dry_run_windows(self):
        out = self.preview("windows")
        self.assertIn("register-task.ps1", out)
        self.assertIn("StaleFileJanitor", out)
        self.assertIn("03:30", out)
        self.assertIn("nothing is registered", out.lower())

    def test_dry_run_macos_plist(self):
        out = self.preview("macos", "--time", "04:15")
        self.assertIn("StartCalendarInterval", out)
        self.assertIn("<integer>4</integer>", out)
        self.assertIn("<integer>15</integer>", out)
        self.assertIn("launchctl bootstrap", out)

    def test_dry_run_linux_systemd_and_cron(self):
        out = self.preview("linux", "--backend", "systemd")
        self.assertIn("OnCalendar=*-*-* 03:30:00", out)
        self.assertIn("enable --now stale-file-janitor.timer", out)
        out = self.preview("linux", "--backend", "cron")
        self.assertIn("30 3 * * *", out)
        self.assertIn("# stale-file-janitor", out)

    def test_dry_run_changes_nothing_on_disk(self):
        self.preview("macos")
        self.preview("linux", "--backend", "systemd")
        self.assertFalse((self.home / "Library").exists())
        self.assertFalse((self.home / ".config").exists())

    def test_bad_time_is_rejected(self):
        res = run_cli("install-schedule", "--dry-run", "--time", "25:99")
        self.assertNotEqual(res.returncode, 0)

    def test_platform_without_dry_run_is_refused(self):
        res = run_cli("install-schedule", "--platform", "macos")
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse((self.home / "Library").exists())

    def test_uninstall_dry_run(self):
        out = self.preview("macos", cmd="uninstall-schedule")
        self.assertIn("would delete", out)

    @unittest.skipUnless(IS_WIN, "Windows PowerShell script")
    def test_powershell_script_dry_run_keeps_quoting(self):
        res = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                              str(KIT / "scripts" / "register-task.ps1"), "-Execute", sys.executable,
                              "-Arguments", r'"C:\a b\janitor.py" run', "-Time", "03:30", "-DryRun"],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(r'"C:\a b\janitor.py" run', res.stdout)


class SkillAndSnippet(Sandbox):
    def test_install_skill_fills_in_the_path(self):
        dest = self.root / "skills"
        res = run_cli("--state-dir", self.state, "install-skill", "--dest", dest)
        self.assertEqual(res.returncode, 0, res.stderr)
        text = (dest / "janitor-marking" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", text)
        self.assertIn(str(KIT / "janitor.py"), text)
        self.assertTrue(text.startswith("---\nname: janitor-marking\n"))

    def test_install_skill_dry_run_writes_nothing(self):
        dest = self.root / "skills"
        run_cli("install-skill", "--dest", dest, "--dry-run")
        self.assertFalse(dest.exists())

    def test_snippet_has_no_unfilled_placeholders(self):
        res = run_cli("--state-dir", self.state, "snippet")
        self.assertEqual(res.returncode, 0)
        self.assertNotIn("{{", res.stdout)
        self.assertIn("janitor.py", res.stdout)

    def test_mark_works_before_init_with_the_builtin_protections(self):
        d = self.root / "scratch"
        res = run_cli("--state-dir", self.state, "--config", self.root / "none.json", "mark", d)
        self.assertEqual(res.returncode, 0, res.stderr)
        res = run_cli("--state-dir", self.state, "--config", self.root / "none.json", "mark", self.home)
        self.assertNotEqual(res.returncode, 0)

    def test_every_skill_file_has_frontmatter(self):
        text = (KIT / "skills" / "janitor-marking" / "SKILL.md").read_text(encoding="utf-8")
        head = text.split("---")[1]
        self.assertIn("name: janitor-marking", head)
        self.assertIn("description: Use whenever", head)


if __name__ == "__main__":
    unittest.main()
