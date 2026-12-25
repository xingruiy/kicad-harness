"""Boards: netlist-driven footprints, outlines, the courtyard placer, drawing and renders;
the board setup before routing (setup: stack-up, constraints, net classes); manufacturing
files (fab) and Gerber / drill files read back and plotted (gerber).

`kh build` makes boards with build.build_new() and copper.route_new(), from data that is gone with
the run; sync and repair change one that exists (`kh edit`).

Boards are read and written by headless KiCad 11 servers over its IPC API (backend.py); fab
uses kicad-cli's exports, and setup and gerber are pure Python."""
