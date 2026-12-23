#!/usr/bin/env python3
"""
Ingot: save a version of the board in git, without a terminal.

A release is named after `git describe`, so a board with uncommitted changes is
marked "-dirty". check() reports whether the project needs a version, and
save_version() commits the project's files and tags them. ask_version() is the form
for it. Nothing leaves the computer here; see github_publish.py for that.
"""
import getpass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from version_form import field, form
except ImportError:  # the KiCad 7/8 plugin is a package
    from .version_form import field, form

# New (untracked) files are only added when they belong to a KiCad project, so a
# stray file in the folder never ends up in the history. Tracked files always are.
KICAD_SUFFIXES = {".kicad_pro", ".kicad_pcb", ".kicad_sch", ".kicad_sym", ".kicad_mod", ".kicad_dru",
                  ".kicad_wks", ".kicad_jobset", ".step", ".stp", ".wrl"}
KICAD_NAMES = {"sym-lib-table", "fp-lib-table", "kicad_release.json", ".gitignore"}
SKIP_DIRS = re.compile(r"(^|/)(release|[^/]+-backups)/")

GITIGNORE = """\
# Written by Ingot
release/
*-backups/
*.kicad_prl
*.lck
fp-info-cache
_autosave-*
~*
"""


class Skip(Exception):
    """The user chose to go on without publishing."""


class Cancel(Exception):
    """The user cancelled the release."""


class VersionError(Exception):
    """A problem to show to the user as it is."""


class Status:
    def __init__(self):
        self.git = True            # git is installed
        self.repo = False          # the project is in a git repository
        self.tag = None            # version of the current commit, if it has one
        self.last = None           # newest version so far
        self.suggestion = "v1.0"
        self.remote = ""           # address that a version would be pushed to
        self.blocked = None        # why a version cannot be saved now
        self.files = []            # files the next version would commit, relative to the repository
        self.unstaged = []         # the part of files that `git add` still has to see

    @property
    def needs_version(self):
        return bool(self.files) or not self.tag


def find_git():
    """Git may have been installed after KiCad was started, so look where its installer puts it."""
    if not shutil.which("git"):
        for var in ("ProgramFiles", "LOCALAPPDATA"):
            for sub in (("Git", "cmd"), ("Programs", "Git", "cmd")):
                folder = os.path.join(os.environ.get(var) or "", *sub)
                if os.path.isfile(os.path.join(folder, "git.exe")):
                    os.environ["PATH"] += os.pathsep + folder
                    return


def _git(cwd, *args, stdin=None, check=True, timeout=120):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", LC_ALL="C")
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no console window
    kw.update({"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin})
    try:
        r = subprocess.run(["git"] + list(args), cwd=str(cwd), env=env, timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           encoding="utf-8", errors="surrogateescape", **kw)
    except FileNotFoundError:
        raise VersionError("Git is not installed. Install it from https://git-scm.com and try again.")
    except subprocess.TimeoutExpired:
        raise VersionError("git %s did not finish within %d minutes." % (args[0], timeout // 60))
    if r.returncode == 0:
        return r.stdout
    if check:
        raise VersionError("git %s failed: %s" % (args[0], (r.stderr or r.stdout).strip()))
    return None


def _line(cwd, *args):
    return (_git(cwd, *args, check=False) or "").strip()


def _changed(project_dir):
    """(files to commit, those not staged yet, files with merge conflicts), relative to the repository."""
    out = _git(project_dir, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", ".")
    files, unstaged, conflicts = [], [], []
    for entry in filter(None, out.split("\0")):
        code, path = entry[:2], entry[3:]
        if "U" in code or code in ("AA", "DD"):
            conflicts.append(path)
            continue
        if code == "??":
            name = path.rsplit("/", 1)[-1]
            known = name in KICAD_NAMES or os.path.splitext(name)[1].lower() in KICAD_SUFFIXES
            if not known or name.startswith(("_autosave-", "~")) or SKIP_DIRS.search(path):
                continue
        files.append(path)
        if code[1] != " ":
            unstaged.append(path)
    return files, unstaged, conflicts


def _tag_exists(project_dir, tag):
    return _git(project_dir, "rev-parse", "-q", "--verify", "refs/tags/" + tag, check=False) is not None


def next_version(last, taken=lambda tag: False):
    """v1.2 -> v1.3; the last number goes up until the name is free."""
    m = re.match(r"^(.*?)(\d+)\D*$", last or "")
    head, num = (m.group(1), int(m.group(2)) + 1) if m else ("v1.", 0)
    while taken("%s%d" % (head, num)):
        num += 1
    return "%s%d" % (head, num)


def check(project_dir):
    s = Status()
    try:
        _git(project_dir, "--version")
    except VersionError as e:
        s.git, s.blocked = False, str(e)
        return s
    try:
        _git(project_dir, "rev-parse", "--show-toplevel")
        s.repo = True
        s.files, s.unstaged, conflicts = _changed(project_dir)
    except VersionError as e:
        if "not a git repository" not in str(e):
            s.blocked = str(e)
        return s
    s.remote = remote_url(project_dir)
    has_commit = bool(_line(project_dir, "rev-parse", "-q", "--verify", "HEAD"))
    if has_commit:
        s.tag = _line(project_dir, "describe", "--tags", "--exact-match") or None
        s.last = _line(project_dir, "describe", "--tags", "--abbrev=0") or None
    s.suggestion = next_version(s.last, lambda t: _tag_exists(project_dir, t))
    busy = any((Path(project_dir) / _line(project_dir, "rev-parse", "--git-path", n)).exists()
               for n in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"))
    if conflicts or busy:
        s.blocked = "A git merge or rebase is not finished in this project. Finish it first."
    elif s.files and has_commit and not _line(project_dir, "symbolic-ref", "-q", "HEAD"):
        s.blocked = "An older version of the project is checked out. Switch back to a branch first."
    return s


def clean_version(text):
    """The tag for what the user typed: "1.2" -> "v1.2"."""
    tag = re.sub(r"\s+", "-", text.strip())
    return "v" + tag if tag[:1].isdigit() else tag


def identity(project_dir, name="", email=""):
    """git options with a name and an email, for what the user has not set up.

    git refuses to commit without them. The defaults are the login name on this computer.
    """
    try:
        user = re.sub(r"[^\w.\-]+", "", getpass.getuser()) or "kicad"
    except Exception:
        user = "kicad"
    args = []
    if not (os.environ.get("GIT_AUTHOR_NAME") or _line(project_dir, "config", "user.name")):
        args += ["-c", "user.name=" + (name or user)]
    if not (os.environ.get("GIT_AUTHOR_EMAIL") or _line(project_dir, "config", "user.email")):
        args += ["-c", "user.email=" + (email or user + "@localhost")]
    return args


def new_tag(project_dir, text):
    """The tag for a version that the user typed. Raises VersionError if it can't be used."""
    tag = clean_version(text)
    if not tag:
        raise VersionError("Enter a version, for example v1.0.")
    if tag.startswith("-") or _git(project_dir, "check-ref-format", "refs/tags/" + tag, check=False) is None:
        raise VersionError("\"%s\" can't be used as a version. Use letters, numbers, dots and dashes." % tag)
    if _tag_exists(project_dir, tag):
        raise VersionError("Version %s already exists. The next free one is %s."
                           % (tag, next_version(tag, lambda t: _tag_exists(project_dir, t))))
    return tag


def save_version(project_dir, version, note="", create_repo=False, who=None):
    """Commit the project's changes and tag them; returns the tag. who: (name, email) to use if git has none."""
    tag = new_tag(project_dir, version)
    s = check(project_dir)
    if s.blocked:
        raise VersionError(s.blocked)
    if not s.repo:
        if not create_repo:
            raise VersionError("This project is not in a git repository yet.")
        _git(project_dir, "init")
        ignore = Path(project_dir) / ".gitignore"
        if not ignore.exists():
            ignore.write_text(GITIGNORE, encoding="utf-8")
        s = check(project_dir)
    message = "%s: %s" % (tag, note.strip()) if note.strip() else "Release %s" % tag
    who = identity(project_dir, *(who or ()))
    if s.files:
        root = _line(project_dir, "rev-parse", "--show-toplevel")
        from_stdin = ("--pathspec-from-file=-", "--pathspec-file-nul")
        if s.unstaged:
            _git(root, "add", "-A", *from_stdin, stdin="\0".join(s.unstaged))
        staged = set(_git(root, "diff", "--cached", "--name-only", "--no-renames", "-z").split("\0"))
        files = [f for f in s.files if f in staged]
        if files:
            # Only these paths: anything else the user has staged stays staged.
            _git(root, *who, "commit", "-m", message, *from_stdin, stdin="\0".join(files))
    if not _line(project_dir, "rev-parse", "-q", "--verify", "HEAD"):
        raise VersionError("There are no KiCad files to save in this project.")
    try:
        _git(project_dir, *who, "tag", "-a", tag, "-m", message)
    except VersionError as e:
        raise VersionError("The changes were committed, but the version could not be added. %s" % e)
    return tag


def remote_name(project_dir):
    """The remote that `git push` would use, or ""."""
    names = _line(project_dir, "remote").split()
    branch = _line(project_dir, "symbolic-ref", "-q", "--short", "HEAD")
    for key in ("branch.%s.pushRemote" % branch, "remote.pushDefault", "branch.%s.remote" % branch):
        name = _line(project_dir, "config", key)
        if name in names:
            return name
    return "origin" if "origin" in names else (names[0] if names else "")


def hide_password(text):
    return re.sub(r"(\w+://)[^/@\s]+@", r"\1", text)


def remote_url(project_dir):
    name = remote_name(project_dir)
    if not name:
        return ""
    written = _line(project_dir, "config", "remote.%s.pushurl" % name) or _line(project_dir, "config", "remote.%s.url" % name)
    # get-url also applies the user's own abbreviations (url.<base>.insteadOf)
    return hide_password(written if "github.com" in written
                         else _line(project_dir, "remote", "get-url", "--push", name))


def _version_form(s, typed, error):
    skip = ["skip", "Build without a version"]
    if not s.git:
        return form("Git is not installed",
                    "Ingot uses git, a free program, to keep versions of your board. Install it, then press Check again. "
                    + ("On Ubuntu or Debian, install the package \"git\"." if sys.platform.startswith("linux")
                       else "The standard options in its installer are fine."),
                    [field("link", "", "Open the git download page", "https://git-scm.com/downloads")],
                    [["again", "Check again"], skip])
    if s.blocked:
        return form("A version can't be saved now", s.blocked + " You can still build without a version.",
                    [], [["again", "Check again"], skip])
    publish = field("check", "publish", "Publish to GitHub when the build is done"
                    + (" (%s)" % s.remote if s.remote else ""), typed.get("publish", False))
    if not s.needs_version:
        return form("Build %s" % s.tag, "The board is saved as %s and has not changed since." % s.tag,
                    [publish], [["save", "Build"]], error=error)
    if not s.repo:
        text = ("This project has no version history yet. Saving a version starts one: "
                "a git repository in the project folder.")
    elif s.files:
        text = ("The board has changes that are not in a saved version, "
                "so the release would be marked \"dirty\".")
    else:
        text = "The board is saved in git, but it has no version number yet."
    if s.last:
        text += " The last version is %s." % s.last
    fields = [field("text", "version", "Version", typed.get("version") or s.suggestion),
              field("text", "note", "What changed (optional)", typed.get("note", ""))]
    if s.files:
        fields.append(field("list", "", "Files that will be saved (%d)" % len(s.files), s.files))
    return form("Give this release a version", text + " If the schematic is open, save it first.",
                fields + [publish], [["save", "Save version and build"], skip], error=error)


def ask_version(project_dir, ui, setup):
    """Offer to save a version, and to publish it. Returns None if the user cancelled the release.

    Otherwise returns {"tag": ..., "note": ..., "plan": ...}. setup(project_dir, tag, ui) prepares
    publishing; it returns the plan, or raises Skip or Cancel. Without a plan nothing is published.
    ui has ask(form, until=None), status(text) and say(text).
    """
    typed, error, plan = {}, "", None
    nothing = {"tag": "", "note": "", "plan": None}
    while True:
        find_git()
        s = check(project_dir)
        if s.repo and not s.blocked and not s.needs_version \
                and _line(project_dir, "config", "--local", "ingot.published") == s.tag:
            return dict(nothing, tag=s.tag)
        typed = dict(typed, **ui.ask(_version_form(s, typed, error)))
        if typed["action"] == "cancel":
            return None
        if typed["action"] == "skip":
            return nothing
        if typed["action"] == "again":
            continue
        new = s.needs_version
        try:
            tag = new_tag(project_dir, typed["version"]) if new else s.tag
            if typed["publish"] and not plan:
                plan = setup(project_dir, tag, ui)
            if new:
                ui.status("Saving the version")
                save_version(project_dir, tag, typed["note"], create_repo=True, who=(plan or {}).get("who"))
                ui.say("[Ingot] saved version %s" % tag)
        except VersionError as e:
            error = str(e)
            continue
        except Skip:
            typed["publish"], error = False, "Publishing is off. You can turn it on again below."
            continue
        except Cancel:
            return None
        return {"tag": tag, "note": typed.get("note", "").strip() if new else "",
                "plan": plan if typed["publish"] else None}
