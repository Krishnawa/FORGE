#!/usr/bin/env python3
"""Stands in for GitHub CLI in the tests. FAKE_GITHUB is a folder that plays the server."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

root = Path(os.environ["FAKE_GITHUB"])
args = sys.argv[1:]
with open(root / "calls.log", "a") as fh:
    fh.write(json.dumps(args) + "\n")


def fail(text):
    sys.exit(text)


def option(name):
    return args[args.index(name) + 1] if name in args else ""


if args[:2] == ["auth", "login"]:
    print("! First copy your one-time code: AB12-CD34", flush=True)
    print("Open this URL to continue in your web browser: https://github.com/login/device", flush=True)
    while not (root / "approved").exists():
        time.sleep(0.1)
    (root / "signed-in").touch()
    sys.exit()
if not (root / "signed-in").exists():
    fail("To get started with GitHub CLI, please run:  gh auth login")
if args[:2] == ["api", "user"]:
    print(json.dumps({"id": 7, "login": "me"}))
elif args[0] == "api" and args[1].startswith("repos/"):
    if not (root / (args[1][6:] + ".git")).exists():
        fail("gh: Not Found (HTTP 404)")
    print(json.dumps({"permissions": {"push": not (root / "read-only").exists()}}))
elif args[0] == "api" and args[1].startswith("licenses/"):
    print("License text (c) [year] [fullname]")
elif args[:2] == ["repo", "create"]:
    subprocess.run(["git", "init", "-q", "--bare", str(root / (args[2] + ".git"))], check=True)
elif args[:2] == ["repo", "edit"]:
    pass
elif args[0] == "release":
    folder = root / "releases" / args[2]
    if (root / "release-fails").exists():
        fail("HTTP 502: Bad Gateway")
    if args[1] == "view" and not folder.exists():
        fail("release not found")
    if args[1] in ("create", "upload"):
        folder.mkdir(parents=True, exist_ok=True)
        for f in args[3:args.index("-R")]:
            (folder / Path(f).name).write_bytes(Path(f).read_bytes())
    if args[1] == "create":
        (folder / "notes.md").write_text(sys.stdin.read())
        (folder / "title").write_text(option("--title"))
else:
    fail("unknown command: %s" % args)
