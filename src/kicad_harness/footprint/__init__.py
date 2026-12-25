"""Footprints as code: pads and patterns (geometry), KLC graphics, geometry checks, the
.kicad_mod writer and a reader.

    from kicad_harness.footprint import Pad, dual_pins, exposed_pad, footprint
    pads = dual_pins(4, 1.27, 5.4, 1.55, 0.6) + exposed_pad('9', 2.4, 3.1, vias, paste)
    footprint('MyPkg', 'descr (datasheet p.N)', 'tags', 3.9, 4.9, pads,
              opening=(2.4, 3.1), out='library/my.pretty', generator='gen_footprints')
"""
from .checks import (
                     MIN_PAD_GAP,
                     PASTE_TO_DRILL,
                     FootprintError,
                     check_gaps,
                     check_holes,
                     check_numbers,
                     check_pads,
                     check_paste,
                     check_pin_map,
                     min_gap,
                     paste_coverage,
)
from .geometry import (
                     AWG_DIAMETER,
                     VIA_DRILL,
                     VIA_PAD,
                     WIRE_OD,
                     Pad,
                     dual_pins,
                     exposed_pad,
                     mirror4,
                     pad_gap,
                     quad_pins,
                     r3,
                     side_pads,
                     via_grid,
                     wire_pad_size,
                     wire_smd_pad_size,
)
from .graphics import (
                     CRT_MARGIN,
                     SILK_TO_PAD,
                     SILK_W,
                     circle,
                     clip_segment,
                     courtyard,
                     fab_body,
                     line,
                     pin1_arrow,
                     poly,
                     polyline,
                     rect,
                     silk_outline,
                     text_prop,
                     user_text,
)
from .library import Library
from .read import (
    FootprintInfo,
    PadInfo,
    is_board_feature,
    is_wire_footprint,
    missing_models,
    pad_numbers,
    read_footprint,
    read_library,
    read_node,
)
from .writer import (
    MODELS,
    connector,
    copy_stock,
    footprint,
    is_stock_copy,
    model_path,
    wire_pads,
    write_footprint,
)

__all__ = [
    'AWG_DIAMETER', 'CRT_MARGIN', 'MIN_PAD_GAP', 'MODELS', 'PASTE_TO_DRILL', 'SILK_TO_PAD',
    'SILK_W', 'VIA_DRILL', 'VIA_PAD', 'WIRE_OD', 'FootprintError', 'FootprintInfo', 'Library',
    'Pad', 'PadInfo',
    'check_gaps', 'check_holes', 'check_numbers', 'check_pads', 'check_paste', 'check_pin_map',
    'circle',
    'clip_segment', 'connector', 'copy_stock', 'courtyard', 'dual_pins', 'exposed_pad', 'fab_body',
    'footprint', 'is_board_feature', 'is_stock_copy', 'is_wire_footprint', 'line',
    'min_gap', 'mirror4', 'missing_models', 'model_path', 'pad_gap', 'pad_numbers',
    'paste_coverage', 'pin1_arrow', 'poly',
    'polyline', 'quad_pins', 'r3', 'read_footprint', 'read_library', 'read_node', 'rect',
    'side_pads',
    'silk_outline', 'text_prop', 'user_text', 'via_grid', 'wire_pad_size', 'wire_pads',
    'wire_smd_pad_size',
    'write_footprint',
]
