#!/usr/bin/env python3
"""
Ingot: publish a finished release to GitHub, without a terminal.

setup() runs before the build. It takes the user through everything that is
missing (GitHub's command line tool, an account, signing in, a repository) and
checks that it works. publish() runs after the build: it creates the repository
if needed, updates the README, pushes the version and adds a GitHub Release with
the production files.

Signing in, creating repositories and releases go through GitHub CLI, so Ingot
never sees or stores a password or a token.
"""
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

try:
    import board_version as bv
    from version_form import field, form
except ImportError:  # the KiCad 7/8 plugin is a package
    from . import board_version as bv
    from .version_form import field, form

HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}

# A fixed version with known checksums, so that nothing else can be installed.
GH_VERSION = "2.89.0"
GH_FILES = {
    ("linux", "amd64"): ("linux_amd64.tar.gz", "d0422caade520530e76c1c558da47daebaa8e1203d6b7ff10ad7d6faba3490d8"),
    ("linux", "arm64"): ("linux_arm64.tar.gz", "9e64a623dfc242990aa5d9b3f507111149c4282f66b68eaad1dc79eeb13b9ce5"),
    ("darwin", "amd64"): ("macOS_amd64.zip", "862e21cac6a71f81e7cd6e5127e3cd344f8537441ad2db94cd208319dd17b6e9"),
    ("darwin", "arm64"): ("macOS_arm64.zip", "2423d02ec0a2094898c378703a1b28a5846c08700f87461363857cb8cb3fda94"),
    ("windows", "amd64"): ("windows_amd64.zip", "f3326f6406c98c99701b257d77e2b040eedf83d0176c2c2e9809aa339ceb467e"),
    ("windows", "arm64"): ("windows_arm64.zip", "dfffa1fba55ae9c1ba53c307038ddce26ace3db29c9af329e98d568eceae7d98"),
}
LICENSES = [["", "None for now"], ["cern-ohl-s-2.0", "CERN-OHL-S 2.0 (hardware, changes must stay open)"],
            ["cern-ohl-p-2.0", "CERN-OHL-P 2.0 (hardware, permissive)"], ["mit", "MIT (permissive)"]]
SKIP = ["skip", "Build without publishing"]


def _ask(ui, q, until=None):
    a = ui.ask(q, until)
    if a and a["action"] == "skip":
        raise bv.Skip()
    if a and a["action"] == "cancel":
        raise bv.Cancel()
    return a


# --------------------------------------------------------------------------- #
#  GitHub CLI                                                                  #
# --------------------------------------------------------------------------- #
def _tools_dir():
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "ingot" / "bin"


def find_gh():
    name = "gh.exe" if os.name == "nt" else "gh"
    places = [_tools_dir() / name, Path("/opt/homebrew/bin/gh"), Path("/usr/local/bin/gh"),
              Path(os.environ.get("ProgramFiles") or "/nowhere") / "GitHub CLI" / name]
    return shutil.which("gh") or next((str(p) for p in places if p.is_file()), None)


def _gh_download():
    """(address, checksum) for this computer, or None."""
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    entry = GH_FILES.get((platform.system().lower(), arch))
    return entry and ("https://github.com/cli/cli/releases/download/v%s/gh_%s_%s"
                      % (GH_VERSION, GH_VERSION, entry[0]), entry[1])


def install_gh():
    """Download GitHub CLI into Ingot's own folder. Changes nothing else on the computer."""
    url, checksum = _gh_download()
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
    except OSError as e:
        raise bv.VersionError("The download failed: %s. Check your internet connection." % e)
    if hashlib.sha256(data).hexdigest() != checksum:
        raise bv.VersionError("The downloaded file is not the expected one, so it was not installed.")
    wanted = re.compile(r"(^|/)bin/gh(\.exe)?$")
    if url.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            program = z.read(next(n for n in z.namelist() if wanted.search(n)))
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            program = t.extractfile(next(m for m in t if m.isfile() and wanted.search(m.name))).read()
    target = _tools_dir() / ("gh.exe" if os.name == "nt" else "gh")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".part")
    part.write_bytes(program)
    part.chmod(0o755)
    os.replace(str(part), str(target))
    return str(target)


def _env():
    return dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")


def _gh(gh, *args, stdin=None, timeout=120):
    kw = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
    try:
        r = subprocess.run([gh] + list(args), env=_env(), timeout=timeout, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, encoding="utf-8", errors="replace", **kw, **NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise bv.VersionError("GitHub did not answer in time.")
    except OSError as e:
        raise bv.VersionError("GitHub's tool could not be started: %s" % e)
    if r.returncode:
        raise bv.VersionError((r.stderr or r.stdout).strip() or "GitHub's tool failed (%s)." % args[0])
    return r.stdout.strip()


def _signed_out(e):
    return re.search(r"gh auth login|HTTP 401|Bad credentials", str(e))


def _user(gh):
    """The signed-in account, or None."""
    try:
        return json.loads(_gh(gh, "api", "user"))
    except bv.VersionError as e:
        if _signed_out(e):
            return None
        raise bv.VersionError("GitHub could not be reached: %s" % e)


def _need_gh(ui):
    error = ""
    while True:
        gh = find_gh()
        if gh:
            return gh
        if _gh_download():
            text = ("Ingot uses GitHub's own free tool, GitHub CLI, to sign you in and publish your board. "
                    "It is a download of about 15 MB into Ingot's own folder; nothing else is changed.")
            q = form("Set up GitHub", text, [], [["install", "Download and continue"], SKIP], error=error)
        else:
            q = form("Set up GitHub", "Install GitHub CLI, then press Check again.",
                     [field("link", "", "Open cli.github.com", "https://cli.github.com")],
                     [["again", "Check again"], SKIP])
        if _ask(ui, q)["action"] == "install":
            ui.status("Downloading GitHub CLI")
            try:
                install_gh()
            except (bv.VersionError, OSError) as e:
                error = str(e)


def sign_in(gh, ui, error=""):
    """GitHub's device sign-in: the user types a short code on github.com."""
    while True:
        ui.status("Preparing the sign-in")
        # "workflow" is needed to push a project that contains GitHub Actions files.
        p = subprocess.Popen([gh, "auth", "login", "--hostname", "github.com", "--git-protocol", "https",
                              "--skip-ssh-key", "--web", "--scopes", "workflow"], env=_env(),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             encoding="utf-8", errors="replace", **NO_WINDOW)
        lines = []
        reader = threading.Thread(target=lambda: [lines.append(x) for x in iter(p.stdout.readline, "")], daemon=True)
        reader.start()
        code = None
        for _ in range(150):
            code = re.search(r"one-time code:? \(?([0-9A-Z]{4}-[0-9A-Z]{4})", "".join(lines))
            if code or p.poll() is not None:
                break
            time.sleep(0.2)
        try:
            if code:
                _ask(ui, form(
                    "Sign in to GitHub",
                    "1. Copy the code below.\n2. Open the GitHub page and paste the code.\n3. Sign in and press "
                    "Authorize.\n\nIngot continues by itself when you are done. You don't need a key or a "
                    "password for git. If you have no account yet, create a free one first.",
                    [field("code", "", "Your code", code.group(1)),
                     field("link", "", "Open github.com/login/device", "https://github.com/login/device"),
                     field("link", "", "Create a free GitHub account", "https://github.com/signup")],
                    [SKIP], error=error), until=lambda: p.poll() is not None)
        finally:
            if p.poll() is None:
                p.terminate()
        p.wait()
        reader.join(2)
        p.stdout.close()
        user = _user(gh) if p.returncode == 0 else None
        if user:
            return user
        error = "The sign-in did not finish. " + "".join(lines).strip().rpartition("\n")[2]
        if not code:
            _ask(ui, form("Sign in to GitHub", "GitHub's sign-in could not be started.", [],
                          [["again", "Try again"], SKIP], error=error))


# --------------------------------------------------------------------------- #
#  Before the build                                                            #
# --------------------------------------------------------------------------- #
def github_repo(url):
    """"owner/name" for an address on github.com, otherwise None."""
    m = re.match(r"^(?:https?://(?:[^/@]*@)?(?:www\.)?github\.com/|(?:ssh://)?git@github\.com[:/]|(?:www\.)?github\.com/)"
                 r"([\w.\-]+/[\w.\-]+?)(?:\.git)?/?$", url.strip())
    return m.group(1) if m else None


def _repo_info(gh, repo):
    try:
        return json.loads(_gh(gh, "api", "repos/" + repo))
    except bv.VersionError as e:
        if "HTTP 404" in str(e):
            return None
        raise


def title_block(project_dir):
    """(title, first comment) of the board."""
    for pro in sorted(Path(project_dir).glob("*.kicad_pro")):
        try:
            head = pro.with_suffix(".kicad_pcb").read_text(encoding="utf-8", errors="replace")[:20000]
        except OSError:
            head = ""
        title = re.search(r'\(title "((?:[^"\\]|\\.)*)"', head)
        comment = re.search(r'\(comment 1 "((?:[^"\\]|\\.)*)"', head)
        clean = lambda m: re.sub(r"\\(.)", r"\1", m.group(1)) if m and "${" not in m.group(1) else ""
        return clean(title) or pro.stem, clean(comment)
    return Path(project_dir).name, ""


def _ask_repo(gh, login, project_dir, ui):
    """Which repository to publish to. A new one is only created after the build."""
    title, about = title_block(project_dir)
    typed = {"name": re.sub(r"[^\w.\-]+", "-", title).strip("-.") or "board", "description": about or title + " PCB",
             "visibility": "private", "topics": "kicad, pcb, hardware", "license": "", "website": "",
             "existing": False, "address": ""}
    error = ""
    while True:
        answer = _ask(ui, form(
            "Create a GitHub repository",
            "This board has no place on GitHub yet. Ingot creates it in the account \"%s\" when the build is done." % login,
            [field("text", "name", "Repository name", typed["name"]),
             field("text", "description", "Description", typed["description"]),
             field("choice", "visibility", "Who can see it", typed["visibility"],
                   choices=[["private", "Private: only you and people you invite"],
                            ["public", "Public: everyone on the internet"]]),
             field("text", "topics", "Topics, separated by commas", typed["topics"]),
             field("text", "website", "Website (optional)", typed["website"]),
             field("choice", "license", "License", typed["license"], choices=LICENSES),
             field("check", "existing", "Use a repository I already have instead", typed["existing"]),
             field("text", "address", "Its address, such as https://github.com/%s/board" % login, typed["address"],
                   needs="existing")],
            [["save", "Continue"], SKIP], error=error))
        typed.update(answer)
        try:
            if typed["existing"]:
                repo = github_repo(typed["address"])
                if not repo:
                    raise bv.VersionError("Enter the address of the repository, such as https://github.com/%s/board."
                                          % login)
                _check_access(gh, repo)
                return {"repo": repo, "link": True}
            name = re.sub(r"[^\w.\-/]+", "-", typed["name"].strip()).strip("-/")
            repo = name if "/" in name else "%s/%s" % (login, name)
            if not re.match(r"^[\w.\-]+/[\w.\-]+$", repo):
                raise bv.VersionError("Enter a name for the repository.")
            if _repo_info(gh, repo):
                raise bv.VersionError("%s already exists. Choose another name, or tick the box to use it." % repo)
            topics = [re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:50] for t in typed["topics"].split(",")]
            website = typed["website"].strip()
            if website and not re.match(r"^https?://", website):
                website = "https://" + website
            return {"repo": repo, "create": {
                "description": " ".join(typed["description"].split())[:350], "visibility": typed["visibility"],
                "topics": [t for t in topics if t][:20], "website": website, "license": typed["license"]}}
        except bv.VersionError as e:
            error = str(e)


def _check_access(gh, repo):
    info = _repo_info(gh, repo)
    if not info:
        raise bv.VersionError("GitHub can't find %s, or your account can't open it." % repo)
    if info.get("archived"):
        raise bv.VersionError("%s is archived, so nothing can be added to it." % repo)
    if not (info.get("permissions") or {}).get("push"):
        raise bv.VersionError("Your GitHub account can't write to %s." % repo)


def setup(project_dir, tag, ui):
    """Everything that publishing needs. Returns the plan for publish()."""
    url = bv.remote_url(project_dir)
    if url and not github_repo(url):
        return {"repo": None}  # another git server: push only
    gh = _need_gh(ui)
    ui.status("Checking the GitHub sign-in")
    user = _user(gh) or sign_in(gh, ui)
    login = user["login"]
    who = (login, "%s+%s@users.noreply.github.com" % (user["id"], login))
    if url:
        plan = {"repo": github_repo(url)}
        _check_access(gh, plan["repo"])
    else:
        plan = _ask_repo(gh, login, project_dir, ui)
    ui.say("[Ingot] signed in to GitHub as %s, will publish to %s" % (login, plan["repo"]))
    return dict(plan, gh=gh, who=who)


# --------------------------------------------------------------------------- #
#  After the build                                                             #
# --------------------------------------------------------------------------- #
def _create_repo(project_dir, plan):
    new = plan.get("create")
    if bv.remote_name(project_dir):
        return
    if new:
        args = ["repo", "create", plan["repo"], "--" + new["visibility"], "--description", new["description"]]
        if new["website"]:
            args += ["--homepage", new["website"]]
        # On a second try the repository can be there already.
        if not _repo_info(plan["gh"], plan["repo"]):
            _gh(plan["gh"], *args)
        if new["topics"]:
            try:
                _gh(plan["gh"], "repo", "edit", plan["repo"], "--add-topic", ",".join(new["topics"]))
            except bv.VersionError as e:
                print("[Ingot] the topics were not added: %s" % e)
    bv._git(project_dir, "remote", "add", "origin", "https://github.com/%s.git" % plan["repo"])


def _license(project_dir, plan):
    key = (plan.get("create") or {}).get("license")
    path = Path(project_dir) / "LICENSE"
    if not key or path.exists():
        return
    try:
        text = _gh(plan["gh"], "api", "licenses/" + key, "--jq", ".body")
    except bv.VersionError as e:
        print("[Ingot] the license was not added: %s" % e)
        return
    text = text.replace("[year]", time.strftime("%Y")).replace("[fullname]", plan["who"][0])
    path.write_text(text + "\n", encoding="utf-8")


def _git_options(plan):
    """Let git use the sign-in of GitHub CLI for this push, also for a remote that is set up for SSH keys."""
    if not plan.get("gh"):
        return []
    helper = "credential.https://github.com.helper="
    return ["-c", helper, "-c", helper + '!"%s" auth git-credential' % plan["gh"].replace("\\", "/"),
            "-c", "url.https://github.com/.insteadOf=git@github.com:",
            "-c", "url.https://github.com/.insteadOf=ssh://git@github.com/"]


def _explain(text):
    text = bv.hide_password(text)
    if "already exists" in text and "tag" in text:
        return "GitHub already has a different version with this number. Save the board under a new version."
    if re.search(r"non-fast-forward|fetch first", text):
        return ("GitHub has changes that are not on this computer. Pull them first, or use an empty repository, "
                "then try again.")
    if re.search(r"workflow. scope", text):
        return "GitHub needs an extra permission for this project's workflow files. Press Sign in again."
    if re.search(r"could not read (Username|Password)|Authentication failed|Permission denied|HTTP 40[13]", text):
        return "GitHub did not accept the sign-in. Press Sign in again."
    return text


def _update_readme(project_dir, out, tag, plan, python):
    """Commit the README, its pictures and the license as part of this version, which is still only local."""
    _license(project_dir, plan)
    job = {"project": str(project_dir), "out": str(out), "tag": tag, "repo": plan["repo"],
           "description": (plan.get("create") or {}).get("description", "")}
    r = subprocess.run([python, os.path.join(HERE, "board_readme.py")], input=json.dumps(job), timeout=300,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"), **NO_WINDOW)
    if r.returncode:
        raise bv.VersionError("The README could not be written: %s" % r.stderr.strip().rpartition("\n")[2])
    files = [f for f in json.loads(r.stdout) + (["LICENSE"] if (plan.get("create") or {}).get("license") else [])
             if (Path(project_dir) / f).exists()]
    who = bv.identity(project_dir, *plan["who"])
    bv._git(project_dir, "add", "--", *files)
    if bv._git(project_dir, "diff", "--cached", "--quiet", "--", *files, check=False) is None:
        message = bv._line(project_dir, "tag", "-l", "--format=%(contents)", tag) or "Release " + tag
        bv._git(project_dir, *who, "commit", "-m", "Update the README for " + tag, "--", *files)
        bv._git(project_dir, *who, "tag", "-f", "-a", tag, "-m", message)


def release_files(out):
    """The files that people download from a release."""
    out = Path(out)
    found = [out.parent / (out.name + ".zip")]
    for pattern in ("04_Production/*-Gerbers.zip", "00_Documents/*.pdf", "04_Production/BOM/*-BOM.csv",
                    "04_Production/BOM/*-BOM-JLCPCB.csv", "04_Production/BOM/*-iBOM.html",
                    "04_Production/PnP/*-CPL-JLCPCB.csv", "03_3D/*.step"):
        found += sorted(p for p in out.glob(pattern) if not p.name.endswith("-board-only.step"))
    return [str(p) for p in found if p.is_file()]


def release_notes(facts, note):
    lines = [note, ""] if note else []
    lines += ["| | |", "|---|---|"] + ["| %s | %s |" % tuple(row) for row in facts["table"]]
    lines += ["", "**To order the board,** upload the file that ends in `-Gerbers.zip` to your board manufacturer. "
              "The largest zip holds every file of this release."]
    return "\n".join(lines) + "\n"


def _release(out, tag, note, facts, plan):
    gh, repo, files = plan["gh"], plan["repo"], release_files(out)
    try:
        _gh(gh, "release", "view", tag, "-R", repo)
        exists = True
    except bv.VersionError as e:
        if "not found" not in str(e).lower():
            raise
        exists = False
    if exists:
        _gh(gh, "release", "upload", tag, *files, "-R", repo, "--clobber", timeout=3600)
    else:
        _gh(gh, "release", "create", tag, *files, "-R", repo, "--verify-tag", "--title",
            "%s %s" % (facts["title"], tag), "--notes-file", "-", stdin=release_notes(facts, note), timeout=3600)
    return "https://github.com/%s/releases/tag/%s" % (repo, tag)


def _publish(project_dir, out, tag, note, facts, plan, ui, python):
    git = lambda *a, **kw: bv._git(project_dir, *_git_options(plan), *a, **kw)
    if plan["repo"]:
        ui.status("Preparing the GitHub repository")
        _create_repo(project_dir, plan)
    remote = bv.remote_name(project_dir)
    branch = bv._line(project_dir, "symbolic-ref", "-q", "--short", "HEAD")
    on_server = git("ls-remote", remote, "refs/tags/" + tag)
    # A version that is already on GitHub never changes. A new one gets the README of this build.
    if plan["repo"] and branch and not on_server.strip() and not bv.check(project_dir).files \
            and bv._line(project_dir, "rev-parse", "HEAD") == bv._line(project_dir, "rev-parse", tag + "^{commit}"):
        ui.status("Writing the README and its pictures")
        _update_readme(project_dir, out, tag, plan, python)
    refs = ["refs/tags/" + tag]
    if branch:
        target = "refs/heads/" + branch
        if bv._line(project_dir, "config", "branch.%s.remote" % branch) == remote:
            target = bv._line(project_dir, "config", "branch.%s.merge" % branch) or target
        refs.insert(0, "HEAD:" + target)
    ui.status("Pushing %s" % tag)
    git("push", "--atomic", "-u", remote, *refs, timeout=1800)
    ui.say("[Ingot] pushed %s to %s" % (tag, bv.remote_url(project_dir)))
    url = ""
    if plan["repo"]:
        ui.status("Uploading the files to the GitHub Release")
        url = _release(out, tag, note, facts, plan)
        ui.say("[Ingot] published %s" % url)
    bv._git(project_dir, "config", "--local", "ingot.published", tag)
    return url


def publish(project_dir, out, version, ui, python=sys.executable):
    """Publish what was built. Returns (published, address of the release)."""
    tag, plan = version["tag"], version["plan"]
    try:
        facts = json.loads((Path(out) / "release.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        ui.say("[Ingot] nothing was published, because the release is incomplete: %s" % e)
        return False, ""
    leave = ["skip", "Finish without publishing"]
    if facts["problems"]:
        a = ui.ask(form("Publish this release?", "The build is finished, but it has problems. You can fix them first "
                        "and publish the next version instead.",
                        [field("list", "", "Problems", facts["problems"])],
                        [leave, ["publish", "Publish anyway"]], cancel=False))
        if a["action"] != "publish":
            ui.say("[Ingot] not published")
            return False, ""
    while True:
        try:
            return True, _publish(project_dir, out, tag, version["note"], facts, plan, ui, python)
        except (bv.VersionError, OSError, ValueError, subprocess.SubprocessError) as e:
            ui.say("[Ingot] publishing stopped: %s" % bv.hide_password(str(e)))
            error = _explain(str(e))
        buttons = [["again", "Try again"], leave]
        if plan.get("gh"):
            buttons.insert(1, ["signin", "Sign in again"])
        a = ui.ask(form("%s is not on GitHub yet" % tag, "The release was built and is saved on this computer. "
                        "You can also publish it later: press Ingot again.", [], buttons, cancel=False, error=error))
        if a["action"] == "signin":
            try:
                sign_in(plan["gh"], ui)
            except (bv.Skip, bv.Cancel):
                return False, ""
        elif a["action"] != "again":
            return False, ""
