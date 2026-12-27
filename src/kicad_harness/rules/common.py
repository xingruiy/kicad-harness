"""Shared rule exceptions and patterns for component and violation names."""
import re

PASSIVE = re.compile(r'(R|C|L|FB)\d+')     # references of resistors, capacitors, inductors


class Findings(list):
    """A checker's usual tuples plus measurements to keep with its coverage record."""

    def __init__(self, **measurements):
        super().__init__()
        self.measurements = measurements


class Skip(Exception):
    """The check can't run on this project yet; the message says why."""


class Missing(Skip):
    """The check can't run because something it needs is missing: a tool (needs='tool'),
    or the design file a stage makes (needs='schematic' or 'board').  A stage gate treats
    it as not checked, unlike a plain Skip (nothing there to check).  What a project leaves
    undeclared is reported the same way (needs='intent'), by rules.check from the
    IntentReport: a checker only skips it."""

    def __init__(self, message, needs='tool'):
        super().__init__(message)
        self.needs = needs


NO_DATASHEET = ('R', 'C', 'TP', 'H', 'MH', 'FID', 'JP', 'NT', 'G', 'LOGO', 'REF')
NOTHING_TO_CITE = ('n/a', 'none')       # a Datasheet field that says there is none
CONNECTOR = re.compile(r'^(J|P|CN|X)\d')
POWER_PIN = re.compile(r'^(SW\d*|LX\d*|PH\d*|OUT\w*|BST|BOOT|HB\d*|HS\d*|VM|PHASE\w*|'
                       r'GH\w*|GL\w*|SH\w*)$', re.I)
DRC_PLACEMENT = re.compile(r'courtyard|not_allowed|copper_edge|hole_clearance|hole_to_hole')
DRC_SILK = re.compile(r'^(silk_|text_height|text_thickness)')    # L8's, checked before routing
