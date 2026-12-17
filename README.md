# kicad_release.py: one command for a complete KiCad production release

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

## Install (once)

| OS | Command |
|---|---|
| Ubuntu / Debian / Fedora / Arch / macOS | `bash setup.sh` |
| Windows | `powershell -ExecutionPolicy Bypass -File setup.ps1` (this also creates `make_release.cmd`) |

The setup script installs KiCad 9 if it is missing, the Python packages (reportlab, pypdf, pypdfium2, svglib, numpy, pillow) and the **Interactive HTML BOM** plugin. If you skip setup, `kicad_release.py` installs any missing Python packages itself the first time it runs.

Works with KiCad **7, 8 and 9**. It turns on extra outputs when the KiCad version supports them:

| Feature | 7 | 8 | 9 |
|---|:-:|:-:|:-:|
| Gerbers, drill, PnP, netlist, BOM, STEP, all PDFs, 2D renders, iBOM | ✓ | ✓ | ✓ |
| ERC / DRC reports, IPC-2581, KiCad BOM | | ✓ | ✓ |
| 3D raytraced renders, ODB++ | | | ✓ |

## Options

```
python3 kicad_release.py [project] [-o OUT] [-n NAME] [-c CONFIG] [--kicad-cli PATH]
                         [--no-ibom] [--no-zip] [--no-auto-install] [--strict]
```

* `--strict` exits with code 1 if any step failed. Use it in CI.
* If a step fails, the others still run, and the console and README.md show which step failed.

## Make it yours

* **Title block.** The title, revision, date and company come from the PCB (*File → Board Setup → Title Block*). If the PCB has none, they come from the schematic. Text variables such as `${REVISION}` in the project are expanded.
* **Stackup.** The stackup table, copper weights, solder-mask/silkscreen colours, finish and board thickness come from *Board Setup → Physical Stackup*.
* **DNP.** DNP parts are taken from the KiCad *Do not populate* attribute, or from a `DNP` field. They get a red cross on the assembly drawing and are left out of the JLCPCB BOM/CPL.
* **Fab drawing extras.** Anything you draw on `Dwgs.User` / `Cmts.User` (for example extra dimensions or notes) is overlaid on the fabrication drawing.
* **Notes and overrides.** Copy `kicad_release.example.json` next to your `.kicad_pro` as `kicad_release.json` to change the fab notes, assembly notes, company, revision and more.
* **CI.** `ci/kicad-release.yml` is a GitHub Actions workflow. It builds the full release on every `v*` tag in the official `kicad/kicad:9.0` container.

## Tips

* Tag your releases in git (`git tag v1.0`). The folder name then includes `v1.0`, and the assembly/fab covers show it plus the recent git history.
* Commit before releasing. A `-dirty` suffix in the folder name means that uncommitted changes went into this release.
