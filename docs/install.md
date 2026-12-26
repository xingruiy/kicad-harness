# Installation

The easiest way is to give `https://github.com/xingruiy/kicad-harness` to your favourite agent and
ask it to install kicad-harness for your board project. These are the steps, for it or for you:

1. Install the package in a virtual environment and run `kh doctor`, as below.
2. From the root of the board project install the skill: `kh agent install claude --project . --hooks`
   for Claude Code, `kh agent install codex --project . --hooks` for Codex
   ([more on both](agents.md)).
3. Start a new agent session in the board project.

## The package

kicad-harness needs KiCad 11 (or a 10.99 nightly) and any Python from 3.10. It drives KiCad
through `kicad-cli`: exports and checks, and headless servers whose IPC API reads and writes
the boards. pip brings the client for it, kicad-python.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install kicad-harness       # or: pip install git+https://github.com/xingruiy/kicad-harness
kh doctor
```

## Which KiCad is used

`kh doctor` shows the `kicad-cli` in use. It is looked for in this order:
1. `kh --kicad-cli PATH ...`, for one command, or in Python
   `with kicad_harness.tools.use_kicad_cli(path):`;
2. the `KICAD_CLI` environment variable: a `kicad-cli`, or a KiCad `.AppImage`;
3. `kicad-cli` on `PATH`;
4. on macOS `/Applications/KiCad 11/KiCad.app`, then any other `/Applications/KiCad*/KiCad.app`.

An older KiCad may stay installed beside it: the search in 3 and 4 passes over it. One chosen
by 1 or 2 is refused with a message. On Linux, point `KICAD_CLI` at a wrapper that `exec`s the
nightly's `kicad-cli`, as [ci.yml](../.github/workflows/ci.yml) does: the package's own
`kicad-cli-nightly` leaves its servers running.

## Optional tools

Some commands need optional tools. `kh doctor` reports what is missing:
- `poppler-utils`: datasheet text and figures (on macOS, PDFKit stands in without an install);
- `inkscape`: layer plots of a `.kicad_pcb` to PNG (Gerber plots don't need it);
- FreeCAD: 3D models.
