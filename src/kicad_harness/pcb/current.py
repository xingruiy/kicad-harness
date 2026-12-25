"""Current in copper (rule R3): track widths from IPC-2221, vias for a current, the
resistance of tracks and vias, and a rail's voltage from its name.  No KiCad needed.

    from kicad_harness.pcb import current
    current.track_width(2.0)                 # 0.78 mm: 2 A on 1 oz outer copper, 10 C rise
    current.track_width(2.0, oz=0.5, inner=True)
    current.vias_for(3.0, drill=0.3)         # 3: side by side where the path changes layer
    current.rail_voltage('/power/+3V3')      # 3.3
"""
import math
import re

OZ_MM = 0.035                 # copper thickness of 1 oz/ft2
MIL = 0.0254                  # mm
RHO = 1.72e-5                 # ohm mm, copper at 20 C
PLATING = 0.025               # mm, a via barrel's copper (IPC class 2: 20 um at least)
VIA_DRILL = 0.3               # mm, the via the rulebook's per-via current is given for
SPARE_VIA = 0.5               # of a lone via's capacity: above it a second one is worth it


def track_width(current, oz=1.0, inner=False, rise=10.0):
    """Screening estimate in mm using the legacy IPC-2221 fit, with current in A,
    temperature rise in C and area in mil². Validate thermal performance separately
    using the actual stack-up, copper, environment and load profile."""
    k = 0.024 if inner else 0.048
    area = (current / (k * rise ** 0.44)) ** (1 / 0.725)         # mil2
    return area / (oz * OZ_MM / MIL) * MIL


def via_capacity(drill, per_via=1.0):
    """A one via of this drill carries: `per_via` for a 0.3 mm via, in proportion to the
    barrel's circumference."""
    return per_via * drill / VIA_DRILL


def vias_for(current, drill=VIA_DRILL, per_via=1.0):
    """Vias side by side where a power path changes layer: enough for the current, one at
    least.  Whether a lone via wants a spare is SPARE_VIA's."""
    return max(1, math.ceil(current / via_capacity(drill, per_via) - 1e-9))


def track_resistance(length, width, oz=1.0):
    """Ohm of a track `length` mm long and `width` mm wide on `oz` oz copper."""
    return RHO * length / (width * oz * OZ_MM)


def via_resistance(drill, height=1.6, plating=PLATING):
    """Ohm of one via's plated barrel through a board `height` mm thick."""
    return RHO * height / (math.pi * max(drill - plating, plating) * plating)


RAIL_TOKEN = re.compile(r'^[+-]?(?:(\d+)V(\d+)|(\d+(?:\.\d+)?)V)$', re.I)


def rail_voltage(name):
    """The voltage a rail's name gives (+3V3 3.3, 5V 5, +1.8V 1.8, VCC_3V3 3.3, -12V 12),
    or None (VIN, VBUS, VBAT)."""
    for token in re.split(r'[/_\s]+', str(name)):
        m = RAIL_TOKEN.match(token)
        if m:
            if m.group(1) is not None:
                return float(f'{m.group(1)}.{m.group(2)}')
            return float(m.group(3))
    return None
