"""Placement, routing, fan-out and comparison algorithms, apart from the API that drives KiCad.

They reach KiCad only through driver.kicad() and never import _ipc, which imports this package
and adds what touches KiCad."""
