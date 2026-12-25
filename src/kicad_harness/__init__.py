"""KiCad 11 building blocks, checks and a design rulebook for coding agents.

Modules:
- sexpr: KiCad S-expression reader / writer;
- schematic: netlist, ERC, BOM rules, SVG / BOM / pin-map output, through kicad-cli;
- sheet: writes schematics (symbols with their pin positions, wires, labels, sub-sheets);
- libraries: KiCad's stock libraries (both symbol layouts) and the project's lib tables;
- footprint: footprint geometry, KLC graphics, checks and the .kicad_mod writer;
- pcb: netlist-driven board building, the courtyard placer, drawing and rendering;
- compare: datasheet figures next to footprints and placed IC groups;
- cad: FreeCAD primitives and the STEP / WRL writer (inside FreeCAD's Python only);
- rules: the design rulebook and its automated checks;
- harness: stage gates, recorded confirmations / waivers / questions, Claude Code hooks;
- project: new-project scaffold and kicad-harness.toml settings;
- generation: `kh build`, a new project made, checked and published by one program;
- workspace: the disposable folder it works in, publication and recovery.

The command line is `kh`; `kh --help` lists it.
"""
try:
    from ._version import __version__
except ImportError:          # running from a source tree without a build
    __version__ = '0.0.0'
