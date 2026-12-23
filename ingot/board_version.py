#!/usr/bin/env python3
"""
Ingot: save a version of the board in git, without a terminal.

A release is named after `git describe`, so a board with uncommitted changes is
marked "-dirty". check() reports whether the project needs a version, and
save_version() commits the project's files and tags them. Nothing is pushed.
"""
import getpass
import os
import re
import subprocess
from pathlib import Path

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


class VersionError(Exception):
    """A problem to show to the user as it is."""


class Status:
    def __init__(self):
        self.git = True            # git is installed
        self.repo = False          # the project is in a git repository
        self.tag = None            # version of the current commit, if it has one
        self.last = None           # newest version so far
        self.suggestion = "v1.0"
        self.blocked = None        # why a version cannot be saved now
        self.files = []            # files the next version would commit, relative to the repository
        self.unstaged = []         # the part of files that `git add` still has to see

    @property
    def needs_version(self):
        return bool(self.files) or not self.tag


def _git(cwd, *args, stdin=None, check=True):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", LC_ALL="C")
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no console window
    kw.update({"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin})
    try:
        r = subprocess.run(["git"] + list(args), cwd=str(cwd), env=env, timeout=120,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           encoding="utf-8", errors="surrogateescape", **kw)
    except FileNotFoundError:
        raise VersionError("Git is not installed. Install it from https://git-scm.com and try again.")
    except subprocess.TimeoutExpired:
        raise VersionError("git %s did not finish within two minutes." % args[0])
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


def _identity(project_dir):
    """git refuses to commit without a name and an email; use the login name if none is set."""
    try:
        user = re.sub(r"[^\w.\-]+", "", getpass.getuser()) or "kicad"
    except Exception:
        user = "kicad"
    args = []
    if not (os.environ.get("GIT_AUTHOR_NAME") or _line(project_dir, "config", "user.name")):
        args += ["-c", "user.name=" + user]
    if not (os.environ.get("GIT_AUTHOR_EMAIL") or _line(project_dir, "config", "user.email")):
        args += ["-c", "user.email=%s@localhost" % user]
    return args


def save_version(project_dir, version, note="", create_repo=False):
    """Commit the project's changes and tag them; returns the tag."""
    tag = clean_version(version)
    if not tag:
        raise VersionError("Enter a version, for example v1.0.")
    s = check(project_dir)
    if s.blocked:
        raise VersionError(s.blocked)
    if tag.startswith("-") or _git(project_dir, "check-ref-format", "refs/tags/" + tag, check=False) is None:
        raise VersionError("\"%s\" can't be used as a version. Use letters, numbers, dots and dashes." % tag)
    if not s.repo:
        if not create_repo:
            raise VersionError("This project is not in a git repository yet.")
        _git(project_dir, "init")
        ignore = Path(project_dir) / ".gitignore"
        if not ignore.exists():
            ignore.write_text(GITIGNORE, encoding="utf-8")
        s = check(project_dir)
    if _tag_exists(project_dir, tag):
        raise VersionError("Version %s already exists. The next free one is %s."
                           % (tag, next_version(tag, lambda t: _tag_exists(project_dir, t))))
    message = "%s: %s" % (tag, note.strip()) if note.strip() else "Release %s" % tag
    who = _identity(project_dir)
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


def ensure_version(project_dir, ask, log=print):
    """Offer to save a version if the board needs one. Returns False if the user cancelled.

    ask(question) shows the form (see version_form.py) and returns
    {"action": "save", "skip" or "cancel", "version": ..., "note": ...}.
    """
    typed = {}
    error = ""
    while True:
        s = check(project_dir)
        if not s.git:
            log("[Ingot] " + s.blocked + " Building without a version.")
            return True
        if not s.blocked and not s.needs_version:
            return True
        answer = ask({"repo": s.repo, "last": s.last or "", "files": s.files, "blocked": s.blocked or "",
                      "version": typed.get("version") or s.suggestion, "note": typed.get("note", ""),
                      "error": error})
        if answer["action"] == "cancel":
            return False
        if answer["action"] != "save":
            return True
        typed = answer
        try:
            tag = save_version(project_dir, answer["version"], answer["note"], create_repo=True)
        except VersionError as e:
            error = str(e)
            continue
        log("[Ingot] saved version %s" % tag)
        return True
