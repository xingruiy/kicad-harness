"""Comparison-image captions draw µ and Ω (part values) on every platform."""
from kicad_harness.compare import imaging


def test_font_has_micro_and_ohm():
    for fnt in (imaging.font(18), imaging.font(18, bold=True)):
        assert fnt.getname()[0].startswith('DejaVu Sans')
        # a glyph the font has differs from its missing-glyph box
        box = fnt.getmask('￿').getbbox()
        for ch in 'µΩ':
            assert fnt.getmask(ch).getbbox() != box
