#!/usr/bin/env python3
"""Build the installable KiCad packages into dist/.

    python3 build.py

ingot-ipc-<version>.zip   KiCad 9 and later
ingot-swig-<version>.zip  KiCad 7 and 8
"""
import json
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Used by both packages, next to the engine
SHARED = [HERE / "board_version.py", HERE / "github_publish.py", HERE / "board_readme.py",
          HERE / "plugin" / "version_form.py"]
ICONS = HERE / "plugin" / "icons"
ENGINE = HERE / "kicad_release.py"
LICENSE = HERE.parent / "LICENSE"

# runtime -> (source files, icons) placed in the package's plugins/ folder
PACKAGES = {
    "ipc": (["plugin.json", "release_action.py", "progress_ui.py", "forge_anim.py", "requirements.txt"],
            ["icon-24.png", "icon-48.png", "icon-dark-24.png", "icon-dark-48.png"]),
    "swig": (["__init__.py"], ["icon-24.png", "icon-dark-24.png"]),
}


def add(zf, name, path):
    # Fixed timestamp and mode: the same sources always give the same zip and checksum.
    info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    zf.writestr(info, path.read_bytes())


def build(runtime, engine_version):
    src = HERE / "plugin" / runtime
    meta = json.loads((src / "metadata.json").read_text(encoding="utf-8"))
    version = meta["versions"][0]["version"]
    if version != engine_version:
        sys.exit("%s/metadata.json is version %s but kicad_release.py is %s" % (runtime, version, engine_version))
    files, icons = PACKAGES[runtime]
    out = HERE / "dist" / ("ingot-%s-%s.zip" % (runtime, version))
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w") as zf:
        add(zf, "metadata.json", src / "metadata.json")
        for name in files:
            add(zf, "plugins/" + name, src / name)
        for name in icons:
            add(zf, "plugins/" + name, ICONS / name)
        add(zf, "plugins/kicad_release.py", ENGINE)
        for path in SHARED:
            add(zf, "plugins/" + path.name, path)
        if LICENSE.is_file():
            add(zf, "plugins/LICENSE", LICENSE)
        add(zf, "resources/icon.png", ICONS / "icon-64.png")
    print("built", out.relative_to(HERE))


def main():
    engine_version = re.search(r'^__version__ = "(.+)"', ENGINE.read_text(encoding="utf-8"), re.M).group(1)
    for runtime in PACKAGES:
        build(runtime, engine_version)


if __name__ == "__main__":
    main()
