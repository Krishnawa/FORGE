![FORGE: KiCad plugins that finish the job](assets/banner.png)

# FORGE

FORGE is a home for KiCad plugins that take the repetitive work out of designing and manufacturing circuit boards.

## Why FORGE exists

Finishing a board in KiCad still leaves a lot of clicking: plot dialogs, separate exports, several plugins and files to rename by hand. It takes time on every revision, and a missed step can mean sending the wrong files to the fab.

FORGE turns jobs like that into small, focused tools. The first plugin, Ingot, handles the production release. More may follow, and each one will live in its own folder here.

## Plugins

| | Plugin | What it does | KiCad |
|:-:|---|---|---|
| <img src="ingot/assets/logo.svg" alt="Ingot logo" width="48"> | **[Ingot](ingot/README.md)** | Builds a complete, versioned production release in one click: Gerbers, drill files, BOM, pick and place, STEP, renders, and Schematic, Assembly and Fabrication PDFs | 7, 8, 9, 10 |

An ingot is the finished, stamped block that leaves a forge. The plugin does the same for a board: one finished package, stamped with its revision, date and version.

To install Ingot, follow [its README](ingot/README.md#use-it-as-a-kicad-plugin-kicad-9-10-and-later).

## File structure

```
FORGE/
├── README.md              this page
├── LICENSE                MIT License
├── assets/                the banner on this page
└── ingot/                 one folder per plugin
    ├── README.md          how to install and use the plugin
    ├── LICENSE            MIT License
    ├── kicad_release.py   the engine, also usable from the command line and CI
    ├── plugin/            the KiCad plugin source and icons
    ├── build.py           builds the installable packages
    ├── dist/              the packages you install in KiCad
    ├── Linux/  Windows/   setup scripts
    ├── Common Files/      GitHub Actions template and example config
    ├── Example Output/    a sample release
    └── assets/            logo
```

## Adding another plugin

Create a new folder at the root, named after the plugin in lowercase. Keep everything the plugin needs inside it, including its own README and LICENSE, then add a row to the table above. Plugins don't share files, so each one can be changed and released without affecting the others.

## License

Everything in FORGE is released under the [MIT License](LICENSE).
