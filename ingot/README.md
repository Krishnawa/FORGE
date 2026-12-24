<img src="assets/logo.svg" alt="Ingot logo" width="96">

# Ingot: one click for a complete KiCad production release

**License:** [MIT](LICENSE)

Ingot is a [FORGE](../README.md) plugin. Use it from a button in the KiCad PCB Editor, or from the command line and CI with `kicad_release.py`. Run the commands below from this folder.

The video's workflow (KiCad 8 + Board2PDF) has you click through plot dialogs, plugins and exports by hand. This tool does all of it with **one command**, using KiCad's own `kicad-cli`, and adds modern, easy-to-read Schematic, Assembly and Fabrication PDFs.

```bash
python3 kicad_release.py  path/to/my_project          # folder or .kicad_pro
```

## What you get

The output goes in `<project>/release/` by default. Each release folder is named after the board title, revision, date and git version:

```
release/
├── MyBoard_RevB_2026-12-17_v1.2-3-g1a2b3c4/
│   ├── 00_Documents/
│   │   ├── …-Schematic.pdf      cover page, sheet index, PDF bookmarks, white background
│   │   ├── …-Assembly.pdf       cover · top / bottom assembly views · DNP marked · BOM table · test points
│   │   └── …-Fabrication.pdf    cover · outline + dimensions + drill symbols & table · stackup + fab notes · layer overview
│   ├── 01_Renders/              3D renders top/bottom/isometric (KiCad 9) + photo-style 2D renders (any version)
│   ├── 02_Plots/
│   │   ├── Assembly/            assembly top / bottom (single-page vector PDFs)
│   │   ├── Fab/                 fabrication drawing, stackup, KiCad drill maps
│   │   ├── Layers/              every fab layer as a vector PDF with title block
│   │   └── Schematic/           SVG per sheet
│   ├── 03_3D/                   STEP with components + board-only STEP
│   ├── 04_Production/
│   │   ├── Gerbers/             Gerber X2 + Excellon (PTH/NPTH) + job file
│   │   ├── …-Gerbers.zip        the zip you upload to the fab
│   │   ├── Drill/               Excellon files
│   │   ├── BOM/                 grouped BOM, per-part BOM, JLCPCB BOM, KiCad BOM, Interactive HTML BOM
│   │   ├── Netlist/             KiCad netlist, XML, SPICE
│   │   ├── PnP/                 pick & place all/top/bottom, JLCPCB CPL, test-point list
│   │   ├── …-IPC2581.xml        (KiCad 8+)
│   │   └── …-ODB.zip            (KiCad 9+)
│   ├── 05_Reports/              ERC + DRC (with schematic parity) as JSON + text (KiCad 8+)
│   ├── README.md                summary, check results, file list with checksums
│   └── SHA256SUMS.txt
└── MyBoard_RevB_2026-12-17_v1.2-3-g1a2b3c4.zip
```

## Use it as a KiCad plugin (KiCad 9, 10 and later)

The plugin adds a **Ingot** button to the PCB Editor toolbar. When you press it, it saves the board, builds the full release and then offers **Open release folder**. While it works, a window shows the current step, a progress bar, the elapsed time, the log, and a small hammer striking an ingot. The window uses wxPython, which normally comes with KiCad; without it, the same progress opens as a page in your web browser.

**Versions without a terminal.** If the board has changes that are not committed, or has no version (git tag) yet, Ingot asks for one before it builds. It suggests the next number, such as `v1.1` after `v1.0`, and lists the files it will save. **Save version and build** commits the project's files and tags them, so the release is named `…_v1.1` instead of `…-dirty`. **Build without a version** changes nothing in git. If the project has no git repository, saving the first version creates one in the project folder.

* Only the project folder is committed. New files are added only if they are KiCad files or 3D models, and the `release/` and backup folders are left out.
* Everything stays on your computer unless you tick **Publish to GitHub when the build is done**.
* The version is separate from the title block revision (`RevA`), which Ingot doesn't change.

**Publish to GitHub.** Tick the box in the version form, and Ingot builds everything first and then puts it on GitHub:

1. It creates the repository if the board has none. The form asks for the name, description, visibility (private unless you change it), topics, website and license.
2. It writes the board's `README.md`: a banner, the renders, the board data, the file structure and links to the downloads. The pictures go in `docs/ingot/`. In a README you already have, only the part between Ingot's markers changes.
3. It pushes the commit and its version tag, both or neither.
4. It adds a **GitHub Release** on that tag, with the Gerber zip, the zip of the whole release, the PDFs, the BOM and placement files and the STEP model.

You don't need to know git for this. If something is missing, Ingot helps you before the build starts: it links to the git installer, downloads [GitHub CLI](https://cli.github.com) into its own folder after asking, and signs you in with a short code on github.com. There are no keys or passwords to set up, and GitHub CLI keeps the sign-in, not Ingot. If ERC, DRC or a build step found errors, Ingot asks before it publishes. If publishing fails, the build is kept and you can try again, also later: press Ingot again on the unchanged board.

It uses KiCad's new **IPC API plugin system** (`plugin.json` + `kicad-python`). That is the system KiCad 9 introduced and KiCad 10+ keeps building on. The old SWIG `pcbnew` plugin API is being phased out, so the plugin does not depend on it. A small legacy SWIG plugin is still included for KiCad 7/8.

**Install**

In the *Plugin and Content Manager*, choose *Install from File…* and pick `dist/ingot-ipc-<ver>.zip` (KiCad 9/10+) or `dist/ingot-swig-<ver>.zip` (KiCad 7/8).

If you installed it earlier under its old name, *Production Release*, uninstall that first. KiCad treats Ingot as a separate plugin, so you would otherwise have two buttons.

**First run (KiCad 9/10+)**

* Turn on **Preferences → Plugins → Enable KiCad API**, then restart KiCad.
* The first time the plugin loads, KiCad creates its Python environment and installs `requirements.txt` (kicad-python, reportlab, …). This takes about a minute and needs internet. On Linux it needs `python3-venv` (`Linux/setup.sh` installs it).
* If the button doesn't show up, look for the plugin under *Tools → External Plugins*, and check the warning triangle in the status bar. *Preferences → PCB Editor → Plugins* (KiCad 10) lists the plugin and has its show-button toggle.

The plugin runs the same `kicad_release.py` engine as the command line, so a release made from the button is identical to one from CI. kicad-cli flags are checked against `kicad-cli … --help` at run time, and any flag a newer or older KiCad doesn't support is dropped automatically.

## Install the command-line tool (once)

| OS | Command |
|---|---|
| Ubuntu / Debian / Fedora / Arch / macOS | `bash Linux/setup.sh` |
| Windows | `powershell -ExecutionPolicy Bypass -File Windows\setup.ps1` (this also creates `make_release.cmd`) |

The setup script installs KiCad 9 if it is missing, the Python packages (reportlab, pypdf, pypdfium2, svglib, numpy, pillow) and the **Interactive HTML BOM** plugin. If you skip setup, `kicad_release.py` installs any missing Python packages itself the first time it runs. It never installs Interactive HTML BOM: if that tool is missing, the step is skipped and the log shows the command to add it.

Works with KiCad **7, 8, 9 and 10**. It turns on extra outputs when the KiCad version supports them:

| Feature | 7 | 8 | 9 | 10+ |
|---|:-:|:-:|:-:|:-:|
| Gerbers, drill, PnP, netlist, BOM, STEP, all PDFs, 2D renders | ✓ | ✓ | ✓ | ✓ |
| ERC / DRC reports, IPC-2581, KiCad BOM | | ✓ | ✓ | ✓ |
| 3D raytraced renders, ODB++ | | | ✓ | ✓ |
| Toolbar plugin | legacy | legacy | IPC | IPC |
| Interactive HTML BOM (needs KiCad's SWIG `pcbnew` module) | ✓ | ✓ | ✓ | ✓ while KiCad ships SWIG |

## Options

```
python3 kicad_release.py [project] [-o OUT] [-n NAME] [-c CONFIG] [--kicad-cli PATH]
                         [--no-ibom] [--no-zip] [--no-auto-install] [--strict] [--fail-on-errors]
```

* `--strict` exits with code 1 if any step failed. Use it in CI.
* `--fail-on-errors` exits with code 1 if ERC or DRC reports errors. Warnings and violations you excluded in KiCad don't count. The release is still built, so you can read the reports.
* If a step fails, the others still run, and the console and README.md show which step failed.

## Make it yours

* **Title block.** The title, revision, date and company come from the PCB (*File → Board Setup → Title Block*). If the PCB has none, they come from the schematic. Text variables such as `${REVISION}` in the project are expanded.
* **Stackup.** The stackup table, copper weights, solder-mask/silkscreen colours, finish and board thickness come from *Board Setup → Physical Stackup*.
* **DNP.** DNP parts are taken from the KiCad *Do not populate* attribute, or from a `DNP` field. They get a red cross on the assembly drawing and are left out of the JLCPCB BOM/CPL.
* **Fab drawing extras.** Anything you draw on `Dwgs.User` / `Cmts.User` (for example extra dimensions or notes) is overlaid on the fabrication drawing.
* **Notes and overrides.** Copy `Common Files/kicad_release.example.json` next to your `.kicad_pro` as `kicad_release.json` to change the fab notes, assembly notes, company, revision and more.
* **CI.** [`Common Files/kicad-release.yml`](Common%20Files/kicad-release.yml) is a GitHub Actions workflow. Copy it to `.github/workflows/` in your hardware repo, and `kicad_release.py` to `tools/`. On every `v*` tag it builds the full release in the official `kicad/kicad:9.0` container and publishes the zip as a GitHub Release. If ERC or DRC reports errors, the run fails and nothing is published, but the zip is still attached to the run.

## Tips

* Give each release a version, from the plugin's form or with `git tag v1.0`. The folder name then includes `v1.0`, and the assembly/fab covers show it plus the recent git history.
* Commit before releasing. A `-dirty` suffix in the folder name means that uncommitted changes in the project folder went into this release.

## Files in this folder

| Path | What it is |
|---|---|
| `kicad_release.py` | The release engine. The command line, CI and both plugins run this file. |
| `board_version.py` | Saves a version (commit and tag) for the plugins |
| `github_publish.py` | Signs in to GitHub and publishes a finished release |
| `board_readme.py` | Writes the board's README and banner |
| `plugin/version_form.py` | The forms, as a window |
| `tests/` | Tests: `python3 -m unittest discover tests` |
| `plugin/ipc/` | Plugin source for KiCad 9 and later |
| `plugin/swig/` | Legacy plugin source for KiCad 7/8 |
| `plugin/icons/` | Toolbar and package icons |
| `build.py` | Builds both plugin packages into `dist/` |
| `dist/` | The packages you install in KiCad |
| `Linux/`, `Windows/` | Setup scripts (the Linux one also covers macOS) |
| `Common Files/` | GitHub Actions template and example config |
| `Example Output/` | A sample release |
| `assets/` | Logo |
| `LICENSE` | MIT License |

After changing the engine or the plugin source, run `python3 build.py`. For a new version, first set the same version number in `kicad_release.py` and both `metadata.json` files; the build stops if they differ.

## License

Ingot is released under the [MIT License](LICENSE).
