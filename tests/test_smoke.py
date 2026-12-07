"""End-to-end smoke test: builds a throwaway tree, backdates files with os.utime (and the creation time on
Windows), then drives janitor.py exactly as a user would (init, mark, touch, dry run, real run, status)
with a config that points ONLY at that tree.

Run: python -m unittest tests.test_smoke   (or: python -m pytest -q)"""
import json
import os
import subprocess
import sys
import unittest

from tests.helpers import IS_WIN, KIT, Sandbox, backdate, janitor, make_dir, make_link


class Smoke(Sandbox):
    def cli(self, *args, ok=True):
        res = subprocess.run([sys.executable, str(KIT / "janitor.py"), "--config", str(self.cfgfile),
                              "--state-dir", str(self.state), *map(str, args)],
                             capture_output=True, text=True, env=dict(os.environ))
        if ok:
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def build_tree(self):
        t = self.tmp
        make_dir(t / "old_dir", ["a.bin", "sub/b.bin"])
        (t / "old_file.log").write_text("x")
        make_dir(t / "young_dir")
        make_dir(t / "mixed_dir", ["old.bin", "sub/old2.bin"])
        make_dir(t / "in_use_dir")
        make_dir(t / "protected_dir")
        make_dir(t / "has_protected_inside" / "keepers")
        make_dir(t / "has_link")
        make_dir(t / ".hidden_old")
        self.precious = make_dir(self.root / "precious", ["important.txt"])
        self.linked = make_link(t / "has_link" / "j", self.precious)
        for n in ("old_dir", "old_file.log", "mixed_dir", "in_use_dir", "protected_dir",
                  "has_protected_inside", "has_link", ".hidden_old"):
            backdate(t / n, 45)
        (t / "mixed_dir" / "sub" / "written_today.txt").write_text("new")     # one fresh file inside

        self.marked_old = make_dir(self.root / "work" / "marked_old")
        self.marked_young = make_dir(self.root / "work" / "marked_young")
        self.marked_touched = make_dir(self.root / "work" / "marked_touched")
        for d in (self.marked_old, self.marked_young, self.marked_touched):
            self.cli("mark", d, "--days", 5, "--note", "smoke test")
        backdate(self.marked_old, 10)
        backdate(self.marked_young, 2)
        backdate(self.marked_touched, 10)
        self.cli("touch", self.marked_touched)

    def setUp(self):
        super().setUp()
        self.cfgfile = self.root / "janitor.json"
        self.cfgfile.write_text(json.dumps({
            "max_delete_gb_per_run": 1,
            "default_days": 30,
            "min_days": 1,
            "protect": [f"*{os.sep}protected_dir", f"*{os.sep}keepers"],
            "rules": [
                {"name": "temp", "type": "children", "roots": [str(self.tmp)], "exclude": [".*"], "days": 30},
                {"name": "marked", "type": "markers", "days": 30},
            ]}))
        self.build_tree()

    def test_dry_run_then_real_run(self):
        t = self.tmp
        before = sorted(p.name for p in t.iterdir())

        # 1. dry run: reports, deletes nothing
        res = self.cli("run", "--dry-run")
        self.assertIn("would delete", res.stdout)
        self.assertIn("old_dir", res.stdout)
        self.assertNotIn("young_dir", res.stdout)
        self.assertEqual(sorted(p.name for p in t.iterdir()), before)
        self.assertTrue(self.marked_old.exists())

        # 2. real run
        held = open(t / "in_use_dir" / "data.bin", "rb") if IS_WIN else None
        try:
            self.cli("run")
        finally:
            if held:
                held.close()

        gone = ["old_dir", "old_file.log", "has_link"]
        kept = ["young_dir", "mixed_dir", "protected_dir", "has_protected_inside", ".hidden_old"]
        if IS_WIN:
            kept.append("in_use_dir")                # an open file blocks the rename
        else:
            gone.append("in_use_dir")                # (Linux: see test_janitor for the /proc check)
        for n in gone:
            self.assertFalse(os.path.lexists(t / n), f"{n} should be deleted")
        for n in kept:
            self.assertTrue((t / n).exists(), f"{n} should be kept")
        self.assertTrue((self.precious / "important.txt").exists(), "link target must never be touched")
        self.assertFalse(self.marked_old.exists(), "marked folder past its days is deleted")
        self.assertTrue(self.marked_young.exists(), "marked folder within its days is kept")
        self.assertTrue(self.marked_touched.exists(), "touched folder is kept")
        self.assertFalse(list(t.glob(".janitor-del-*")), "no half-deleted leftovers")

        # 3. the list of marked folders was rewritten, the log and last_run exist
        listed = (self.state / "marked.txt").read_text().split()
        self.assertNotIn(str(self.marked_old), listed)
        self.assertIn(str(self.marked_young), listed)
        report = json.loads((self.state / "last_run.json").read_text())
        self.assertEqual(report["errors"], 0)
        self.assertGreaterEqual(report["rules"]["temp"]["deleted"], 2)
        self.assertIn("marked folders: 2", self.cli("status").stdout)

        # 4. once the file is closed the busy folder goes on the next run; after that, runs change nothing
        self.cli("run")
        self.assertFalse((t / "in_use_dir").exists())
        snapshot = sorted(p.name for p in t.iterdir())
        self.cli("run")
        self.assertEqual(sorted(p.name for p in t.iterdir()), snapshot)

    def test_init_creates_a_loadable_config(self):
        os.environ.pop("JANITOR_CONFIG", None)
        fresh = self.root / "fresh" / "janitor.json"
        res = subprocess.run([sys.executable, str(KIT / "janitor.py"), "--config", str(fresh), "init"],
                             capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(res.returncode, 0, res.stderr)
        janitor.load_config(fresh)
        again = subprocess.run([sys.executable, str(KIT / "janitor.py"), "--config", str(fresh), "init"],
                               capture_output=True, text=True, env=dict(os.environ))
        self.assertNotEqual(again.returncode, 0, "init must not overwrite without --force")

    def test_missing_config_is_a_clear_error_not_a_crash(self):
        res = subprocess.run([sys.executable, str(KIT / "janitor.py"), "--config", str(self.root / "nope.json"),
                              "run", "--dry-run"], capture_output=True, text=True, env=dict(os.environ))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("python janitor.py init", res.stderr)
        self.assertNotIn("Traceback", res.stderr)


if __name__ == "__main__":
    unittest.main()
