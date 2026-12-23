#!/usr/bin/env python3
"""
Turn a built plugin zip into the files KiCad's addon repository wants.

    python3 prepare_submission.py PACKAGE.zip --url DOWNLOAD_URL [--previous metadata.json] [-o OUT]

Writes OUT/packages/<identifier>/metadata.json and icon.png. Copy that folder
into a fork of https://gitlab.com/kicad/addons/metadata and open a merge request.

--url       the public address where exactly this zip can be downloaded
--previous  the metadata.json already published for this plugin; its versions
            are kept and the new one is added on top (needed for every update)

Uses only the Python standard library.
"""
import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path


def allowed(name):
    return name in ("metadata.json", "resources/icon.png") or name.startswith("plugins/")


def main():
    ap = argparse.ArgumentParser(description="Prepare a KiCad addon repository submission")
    ap.add_argument("package", type=Path)
    ap.add_argument("--url", required=True)
    ap.add_argument("--previous", type=Path)
    ap.add_argument("-o", "--output", type=Path, default=Path("submission"))
    args = ap.parse_args()

    if not args.url.startswith("https://"):
        sys.exit("--url must be a public https:// address")

    with zipfile.ZipFile(args.package) as z:
        files = [i for i in z.infolist() if not i.is_dir()]
        extra = [i.filename for i in files if not allowed(i.filename) or "__pycache__" in i.filename]
        if extra:
            sys.exit("KiCad does not allow these files in the zip: " + ", ".join(extra))
        meta = json.loads(z.read("metadata.json"))
        icon = z.read("resources/icon.png")
        install_size = sum(i.file_size for i in files)

    if len(meta["versions"]) != 1:
        sys.exit("metadata.json inside the zip must list exactly one version")
    version = meta["versions"][0]
    if any(k.startswith("download_") for k in version):
        sys.exit("metadata.json inside the zip must not contain download_* fields")

    data = args.package.read_bytes()
    version.update(
        download_url=args.url,
        download_sha256=hashlib.sha256(data).hexdigest(),
        download_size=len(data),
        install_size=install_size,
    )

    if args.previous:
        old = json.loads(args.previous.read_text(encoding="utf-8"))
        if old["identifier"] != meta["identifier"]:
            sys.exit("--previous is for %s, not %s" % (old["identifier"], meta["identifier"]))
        if any(v["version"] == version["version"] for v in old["versions"]):
            sys.exit("version %s is already published; raise the version number" % version["version"])
        meta["versions"] += old["versions"]

    out = args.output / "packages" / meta["identifier"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "icon.png").write_bytes(icon)
    print("%s %s -> %s" % (meta["identifier"], version["version"], out))


if __name__ == "__main__":
    main()
