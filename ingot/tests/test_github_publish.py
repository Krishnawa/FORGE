"""Run with: python3 -m unittest discover ingot/tests"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from test_board_version import INGOT, Base, Ui

import board_readme
import board_version as bv
import github_publish as gp

try:
    import PIL  # noqa: F401
except ImportError:
    PIL = None


class GitHub(Base):
    """A project, a finished build, and a folder that plays github.com."""

    def setUp(self):
        super().setUp()
        self.server = self.root.parent / "github"
        self.server.mkdir()
        config = self.root.parent / "gitconfig"
        config.write_text('[url "%s/"]\n\tinsteadOf = https://github.com/\n[init]\n\tdefaultBranch = main\n' % self.server)
        os.environ.update(FAKE_GITHUB=str(self.server), GIT_CONFIG_GLOBAL=str(config))
        p = mock.patch.object(gp, "find_gh", lambda: str(INGOT / "tests" / "fake_gh.py"))
        p.start()
        self.addCleanup(p.stop)
        (self.dir / "b.kicad_pcb").write_text('(kicad_pcb (title_block (title "My Board") (comment 1 "Blinks")))')

    def signed_in(self):
        (self.server / "signed-in").touch()

    def build(self, tag, problems=()):
        out = self.dir / "release" / ("My_Board_RevA_" + tag)
        (out / "04_Production" / "Gerbers").mkdir(parents=True)
        (out / "04_Production" / "Gerbers" / "x.gbr").write_text("x")
        (out / "04_Production" / ("%s-Gerbers.zip" % out.name)).write_text("g")
        (out.parent / (out.name + ".zip")).write_text("z")
        (out / "01_Renders").mkdir()
        renders = {}
        if PIL:
            from PIL import Image
            im = Image.new("RGBA", (600, 400))
            im.paste((20, 120, 60, 255), (100, 100, 500, 300))
            im.save(out / "01_Renders" / "top.png")
            renders = {"top": "01_Renders/top.png"}
        (out / "release.json").write_text(json.dumps({
            "title": "My Board", "description": "Blinks", "chips": ["2 layers"], "table": [["Size", "10 x 10 mm"]],
            "problems": list(problems), "renders": renders}))
        return out

    def publish(self, version, *answers, problems=()):
        ui = Ui(answers)
        result = gp.publish(str(self.dir), self.build(version["tag"], problems), version, ui, sys.executable)
        return result, ui.shown

    def start(self, *answers):
        ui = Ui(answers)
        return bv.ask_version(str(self.dir), ui, gp.setup), ui.shown

    def on_server(self, repo="me/My-Board"):
        out = self.git("ls-remote", "https://github.com/%s.git" % repo)
        return {l.split()[1]: l.split()[0] for l in out.splitlines()}

    SAVE = {"action": "save", "publish": True, "note": "First"}


@unittest.skipUnless(PIL, "needs Pillow")
class Publish(GitHub):
    def test_everything_from_nothing(self):
        """No repository, no sign-in: one pass through all forms ends in a release."""
        def approve(until):
            self.assertFalse(until())
            (self.server / "approved").touch()
            while not until():
                pass

        version, shown = self.start(self.SAVE, approve, {"action": "save", "license": "mit", "visibility": "public",
                                                         "topics": "KiCad, My Topic"})
        self.assertEqual([f["heading"] for f in shown],
                         ["Give this release a version", "Sign in to GitHub", "Create a GitHub repository"])
        self.assertEqual(shown[1]["fields"][0]["value"], "AB12-CD34")
        self.assertEqual([f["value"] for f in shown[2]["fields"]][:3], ["My-Board", "Blinks", "private"])
        self.assertFalse((self.server / "me").exists())  # nothing is on GitHub before the build is done
        (published, url), shown = self.publish(version)
        self.assertEqual((published, url, shown),
                         (True, "https://github.com/me/My-Board/releases/tag/v1.0", []))
        refs = self.on_server()
        self.assertEqual(refs["refs/heads/main"], refs["refs/tags/v1.0^{}"])
        self.root = self.dir
        files = self.git("ls-tree", "-r", "--name-only", "v1.0").split()
        self.assertEqual(files, [".gitignore", "LICENSE", "README.md", "b.kicad_pcb", "b.kicad_pro",
                                 "docs/ingot/banner.jpg", "docs/ingot/board-top.png"])
        self.assertIn("me@users.noreply.github.com", self.git("log", "-1", "--format=%ae"))
        self.assertEqual(self.git("status", "--porcelain"), "")
        release = self.server / "releases" / "v1.0"
        self.assertEqual(sorted(p.name for p in release.iterdir()),
                         ["My_Board_RevA_v1.0-Gerbers.zip", "My_Board_RevA_v1.0.zip", "notes.md", "title"])
        self.assertTrue((release / "notes.md").read_text().startswith("First\n"))
        calls = (self.server / "calls.log").read_text()
        self.assertIn('"--public", "--description", "Blinks"', calls)
        self.assertIn('"kicad,my-topic"', calls)
        self.assertEqual(self.start()[1], [])  # published and unchanged: no form next time

    def connected(self):
        """A project that is on GitHub already."""
        self.signed_in()
        self.repo()
        (self.server / "me").mkdir()
        self.git("init", "-q", "--bare", str(self.server / "me" / "b.git"))
        self.git("remote", "add", "origin", "https://github.com/me/b.git")

    def test_existing_remote_and_retry(self):
        self.connected()
        self.edit()
        version, shown = self.start(self.SAVE)
        self.assertEqual(len(shown), 1)
        (self.server / "release-fails").touch()

        def fixed(_until):
            (self.server / "release-fails").unlink()
            return {"action": "again"}

        (published, _), shown = self.publish(version, fixed)
        self.assertTrue(published)
        self.assertIn("502", shown[0]["error"])
        self.assertFalse(shown[0]["cancel"])
        self.assertEqual(self.git("log", "--format=%s").split("\n")[:2], ["Update the README for v1.0", "v1.0: First"])

    def test_finish_without_publishing(self):
        self.connected()
        version, _ = self.start(self.SAVE)
        (published, _), shown = self.publish(version, {"action": "skip"}, problems=["DRC: 2 error(s)"])
        self.assertEqual((published, shown[0]["fields"][0]["value"]), (False, ["DRC: 2 error(s)"]))
        self.assertEqual(self.on_server("me/b"), {})

    def test_rejected_push_sends_nothing(self):
        self.connected()
        self.git("commit", "--allow-empty", "-m", "theirs")
        self.git("push", "https://github.com/me/b.git", "main")
        self.git("reset", "--hard", "HEAD~1")
        self.edit("mine")
        version, _ = self.start(self.SAVE)
        (published, _), shown = self.publish(version, {"action": "skip"})
        self.assertFalse(published)
        self.assertIn("not on this computer", shown[0]["error"])
        self.assertEqual(list(self.on_server("me/b")), ["HEAD", "refs/heads/main"])

    def test_published_version_never_changes(self):
        self.connected()
        version, _ = self.start(self.SAVE)
        self.git("push", "https://github.com/me/b.git", "main", "v1.0")
        before = self.on_server("me/b")
        self.assertTrue(self.publish(version)[0][0])
        self.assertEqual(self.on_server("me/b"), before)

    def test_ssh_remote_uses_the_same_sign_in(self):
        self.repo()
        for url in ("git@github.com:me/b.git", "ssh://git@github.com/me/b.git"):
            got = self.git(*gp._git_options({"gh": "gh"}), "ls-remote", "--get-url", url)
            self.assertEqual(got.strip(), "https://github.com/me/b.git")

    def test_no_write_access(self):
        self.connected()
        (self.server / "read-only").touch()
        _, shown = self.start(self.SAVE, {"action": "skip"})
        self.assertIn("can't write", shown[1]["error"])

    def test_repository_name_taken_then_linked(self):
        self.connected()
        self.git("remote", "remove", "origin")
        version, shown = self.start(self.SAVE, {"action": "save", "name": "b"},
                                    {"action": "save", "existing": True, "address": "github.com/me/b"})
        self.assertIn("already exists", shown[2]["error"])
        self.assertTrue(self.publish(version)[0][0])
        self.assertIn("refs/tags/v1.0", self.on_server("me/b"))


class Parts(unittest.TestCase):
    def test_addresses(self):
        for url in ("https://github.com/me/b", "https://u:p@github.com/me/b.git", "git@github.com:me/b.git",
                    "ssh://git@github.com/me/b.git", "github.com/me/b/", "www.github.com/me/b"):
            self.assertEqual(gp.github_repo(url), "me/b", url)
        for url in ("", "me/b", "https://gitlab.com/me/b", "https://github.com/me", "https://evil.com/github.com/me/b"):
            self.assertIsNone(gp.github_repo(url), url)

    def test_download_must_match_the_checksum(self):
        with mock.patch("urllib.request.urlopen", mock.mock_open(read_data=b"other")), \
                mock.patch.object(gp, "_gh_download", lambda: ("https://x/gh.zip", "00")), \
                self.assertRaisesRegex(bv.VersionError, "not the expected"):
            gp.install_gh()

    def test_readme_keeps_what_the_user_wrote(self):
        new = board_readme.compose(None, "T", "D", "IMG1", "BOARD1")
        self.assertLess(new.index("IMG1"), new.index("# T"))
        edited = new.replace("# T\n", "# T\n\nMy own words.\n") + "\nMore of mine.\n"
        again = board_readme.compose(edited, "T", "D", "IMG2", r"BOARD2 \1")
        self.assertEqual(again, edited.replace("IMG1", "IMG2").replace("BOARD1", r"BOARD2 \1"))
        old = board_readme.compose("# Mine\n", "T", "D", "IMG1", "BOARD1")
        self.assertTrue(old.startswith("# Mine\n\n<!-- ingot:board:start"))
        self.assertEqual(board_readme.compose(old, "T", "D", "IMG2", "BOARD1"), old.replace("IMG1", "IMG2"))


if __name__ == "__main__":
    unittest.main()
