"""Run with: python3 -m unittest discover ingot/tests"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import board_version as bv  # noqa: E402
import kicad_release  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        self.dir = self.root / "hard ware é"
        self.dir.mkdir(parents=True)
        env = {"HOME": tmp.name, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        (self.dir / "b.kicad_pcb").write_text("1")
        (self.dir / "b.kicad_pro").write_text("{}")

    def git(self, *a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t"] + list(a), cwd=self.root,
                              check=True, capture_output=True, text=True).stdout

    def repo(self):
        self.git("init", "-b", "main")
        (self.root / "fw.c").write_text("a")
        self.git("add", ".")
        self.git("commit", "-m", "first")

    def desc(self):
        return kicad_release.Project(self.dir, {}).git_desc

    def edit(self, text="2"):
        (self.dir / "b.kicad_pcb").write_text(text)


class Versions(Base):
    def test_dirty_board_becomes_clean_version(self):
        self.repo()
        self.edit()
        self.assertTrue(self.desc().endswith("-dirty"))
        s = bv.check(self.dir)
        self.assertEqual((s.files, s.suggestion), (["hard ware é/b.kicad_pcb"], "v1.0"))
        self.assertEqual(bv.save_version(self.dir, "1.0", "First build"), "v1.0")
        self.assertEqual(self.desc(), "v1.0")
        self.assertFalse(bv.check(self.dir).needs_version)
        self.assertIn("v1.0: First build", self.git("log", "-1", "--format=%s"))
        self.edit("3")
        self.assertEqual(bv.check(self.dir).suggestion, "v1.1")

    def test_untagged_clean_board_is_only_tagged(self):
        self.repo()
        head = self.git("rev-parse", "HEAD")
        self.assertTrue(bv.check(self.dir).needs_version)
        bv.save_version(self.dir, "v2")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.desc()), (head, "v2"))

    def test_other_work_is_left_alone(self):
        self.repo()
        self.edit()
        (self.root / "fw.c").write_text("b")
        self.git("add", "fw.c")
        (self.dir / "secret.env").write_text("x")
        (self.dir / "release").mkdir()
        (self.dir / "release" / "b.step").write_text("x")
        (self.dir / "new.kicad_sch").write_text("x")
        bv.save_version(self.dir, "v1.0")
        self.assertEqual(self.git("show", "--name-only", "--format=", "-z", "HEAD").strip("\0").split("\0"),
                         ["hard ware é/b.kicad_pcb", "hard ware é/new.kicad_sch"])
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "fw.c\n")
        self.assertEqual(self.desc(), "v1.0")

    def test_deleted_renamed_and_staged_then_deleted(self):
        self.repo()
        self.git("mv", "hard ware é/b.kicad_pcb", "hard ware é/c.kicad_pcb")
        (self.dir / "gone.kicad_sch").write_text("x")
        self.git("add", ".")
        (self.dir / "gone.kicad_sch").unlink()
        bv.save_version(self.dir, "v1.0")
        self.assertEqual(self.desc(), "v1.0")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_new_repository(self):
        s = bv.check(self.dir)
        self.assertFalse(s.repo or s.blocked)
        with self.assertRaises(bv.VersionError):
            bv.save_version(self.dir, "v1.0")
        self.assertFalse((self.dir / ".git").exists())
        bv.save_version(self.dir, "v1.0", create_repo=True)
        self.assertEqual(self.desc(), "v1.0")

    def test_bad_versions_change_nothing(self):
        self.repo()
        self.git("tag", "v1.0")
        self.edit()
        head = self.git("rev-parse", "HEAD")
        for bad in ("", "  ", "v1.0", "1.0", "a..b", "-d", "a:b", "x~1"):
            with self.subTest(bad), self.assertRaises(bv.VersionError):
                bv.save_version(self.dir, bad)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_blocked_states(self):
        self.repo()
        self.git("checkout", "-b", "x")
        self.edit("x")
        self.git("commit", "-am", "x")
        self.git("checkout", "main")
        self.edit("y")
        self.git("commit", "-am", "y")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "x")
        self.assertIn("merge", bv.check(self.dir).blocked)
        self.git("merge", "--abort")
        self.git("checkout", "--detach")
        self.edit("z")
        self.assertIn("older version", bv.check(self.dir).blocked)

    def test_failing_hook_is_reported(self):
        self.repo()
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\necho nope >&2\nexit 1\n")
        hook.chmod(0o755)
        self.edit()
        with self.assertRaisesRegex(bv.VersionError, "nope"):
            bv.save_version(self.dir, "v1.0")
        self.assertEqual(self.git("tag"), "")

    def test_form_answers(self):
        self.repo()
        self.git("tag", "v1.0")
        self.edit()
        self.assertFalse(bv.ensure_version(self.dir, lambda q: {"action": "cancel"}))
        self.assertTrue(bv.ensure_version(self.dir, lambda q: {"action": "skip"}))
        self.assertTrue(self.desc().endswith("-dirty"))
        questions = []

        def ask(q):
            questions.append(q)
            return {"action": "save", "version": ["v1.0", "v1.1"][len(questions) - 1], "note": "n"}

        self.assertTrue(bv.ensure_version(self.dir, ask, log=lambda s: None))
        self.assertIn("already exists", questions[1]["error"])
        self.assertEqual((questions[1]["note"], self.desc()), ("n", "v1.1"))
        self.assertTrue(bv.ensure_version(self.dir, None))  # already saved: no question

    def remote(self):
        path = self.root.parent / "remote.git"
        self.git("init", "--bare", "-b", "main", str(path))
        return path

    def refs(self, path):
        return [l.split()[1] for l in self.git("ls-remote", str(path)).splitlines() if l.split()[1] != "HEAD"]

    def save(self, version, **more):
        """Runs the form with one answer; later questions are recorded and skipped."""
        asked = []

        def ask(q):
            asked.append(q)
            if len(asked) > 1:
                return {"action": "skip"}
            return dict({"action": "save", "version": version, "note": ""}, **more)

        self.assertTrue(bv.ensure_version(self.dir, ask, log=lambda s: None))
        return asked

    def test_push_only_when_asked(self):
        self.repo()
        path = self.remote()
        self.git("remote", "add", "origin", str(path))
        self.git("tag", "private")
        self.edit()
        self.assertEqual(self.save("v1.0")[0]["remote"], str(path))
        self.assertEqual(self.refs(path), [])
        self.edit("3")
        self.assertEqual(len(self.save("v1.1", push=True)), 1)
        self.assertEqual(self.refs(path), ["refs/heads/main", "refs/tags/v1.1", "refs/tags/v1.1^{}"])

    def test_push_uses_the_upstream_branch(self):
        self.repo()
        path = self.remote()
        self.git("remote", "add", "hub", str(path))
        self.git("push", "-u", "hub", "main:trunk")
        self.edit()
        self.save("v1.0", push=True)
        self.assertEqual(self.refs(path), ["refs/heads/trunk", "refs/tags/v1.0", "refs/tags/v1.0^{}"])

    def test_rejected_push_sends_nothing_and_keeps_the_version(self):
        self.repo()
        path = self.remote()
        self.git("remote", "add", "origin", str(path))
        self.edit("theirs")
        self.git("commit", "-am", "theirs")
        self.git("push", "origin", "main")
        self.git("reset", "--hard", "HEAD~1")
        self.edit("mine")
        asked = self.save("v1.0", push=True)
        self.assertEqual(asked[1]["push_failed"], "v1.0")
        self.assertIn("newer changes", asked[1]["error"])
        self.assertEqual((self.refs(path), self.desc()), (["refs/heads/main"], "v1.0"))

    def test_first_push_needs_an_address(self):
        self.repo()
        self.edit()
        asked = self.save("v1.0", push=True, address="my board")
        self.assertIn("address", asked[1]["error"])
        self.assertEqual(self.git("tag"), "")
        path = self.remote()
        with mock.patch.object(bv, "clean_address", str):  # the test remote is a folder
            self.assertEqual(len(self.save("v1.0", push=True, address=str(path))), 1)
        self.assertIn("refs/tags/v1.0", self.refs(path))

    def test_wrong_address_can_be_corrected(self):
        self.repo()
        path = self.remote()
        answers = [{"action": "save", "version": "v1.0", "note": "", "push": True, "address": str(path) + "x"},
                   {"action": "save", "address": str(path)}]
        with mock.patch.object(bv, "clean_address", str):
            self.assertTrue(bv.ensure_version(self.dir, lambda q: answers.pop(0), log=lambda s: None))
        self.assertIn("refs/tags/v1.0", self.refs(path))
        self.assertEqual(self.git("remote"), "origin\n")

    def test_failed_address_is_not_kept(self):
        self.repo()
        with mock.patch.object(bv, "clean_address", str):
            self.assertIn("push_failed", self.save("v1.0", push=True, address="/nowhere")[1])
        self.assertEqual((self.git("remote"), self.desc()), ("", "v1.0"))

    def test_addresses(self):
        self.assertEqual(bv.clean_address(" github.com/me/b "), "https://github.com/me/b")
        self.assertEqual(bv.clean_address("git@github.com:me/b.git"), "git@github.com:me/b.git")
        for bad in ("", "me/b", "--upload-pack=x", "ext::sh -c x", "/tmp/x", "https://github.com"):
            with self.subTest(bad), self.assertRaises(bv.VersionError):
                bv.clean_address(bad)
        self.assertEqual(bv._hide_password("to https://u:tok@github.com/a"), "to https://github.com/a")

    def test_next_version(self):
        self.assertEqual(bv.next_version("v1.9"), "v1.10")
        self.assertEqual(bv.next_version("RevB"), "v1.0")
        self.assertEqual(bv.next_version("v1.2", {"v1.3"}.__contains__), "v1.4")

    def test_git_missing(self):
        with mock.patch.dict(os.environ, {"PATH": "/nowhere"}):
            self.assertIn("not installed", bv.check(self.dir).blocked)


if __name__ == "__main__":
    unittest.main()
