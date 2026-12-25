from kicad_harness.sexpr import S, Sym, dump, find, find_all, parse


def test_round_trip():
    text = '(footprint "X" (version 20241229) (at 1.5 -2 90) (layers "F.Cu" "*.Mask") ' \
           '(descr "a \\"quoted\\" word"))'
    t = parse(text)
    assert t[0] == 'footprint' and isinstance(t[0], Sym)
    assert find(t, 'at') == ['at', 1.5, -2, 90]
    assert find(t, 'descr')[1] == 'a "quoted" word'
    assert parse(dump(t)) == t


def test_build_and_numbers():
    n = S('pad', '1', Sym('smd'), S('at', 0.10000001, -0.0), S('size', 1, 2), S('locked', True))
    out = dump(n)
    assert '(at 0.1 0)' in out and '(locked yes)' in out and '(pad "1" smd' in out
    assert find_all(parse(out), 'size') == [['size', 1, 2]]


def test_escapes_survive_a_round_trip():
    text = '(text "line 1\\nline 2 \\"q\\" back\\\\slash\\ttab")'
    t = parse(text)
    assert t[1] == 'line 1\nline 2 "q" back\\slash\ttab'
    assert dump(t) == text
    assert parse(dump(parse(dump(t)))) == t


def test_xy_runs_wrap_like_kicad():
    pts = [(-8.89, -8.89), (-8.89, 11.43), (-1.27, 11.43), (2.54, 15.24), (3.81, 15.24),
           (3.81, 13.97), (6.35, 13.97), (7.62, 15.24), (20.32, 15.24), (20.32, -8.89)]
    t = S('a', S('b', S('c', S('d', S('polyline', S('pts', *[S('xy', *p) for p in pts]),
                                       S('stroke', S('width', 0)))))))
    rows = [r for r in dump(t).split('\n') if '(xy' in r]
    # as KiCad 10 saved it: the run continues while the line is under 99 characters
    assert rows == ['\t' * 6 + '(xy -8.89 -8.89) (xy -8.89 11.43) (xy -1.27 11.43) (xy 2.54 15.24) '
                    '(xy 3.81 15.24) (xy 3.81 13.97)',
                    '\t' * 6 + '(xy 6.35 13.97) (xy 7.62 15.24) (xy 20.32 15.24) (xy 20.32 -8.89)']
    assert '\t' * 5 + '(stroke' in dump(t).split('\n')       # other children: one per line
    assert parse(dump(t)) == t


def test_hidden_both_spellings():
    from kicad_harness.sexpr import is_hidden, unhide
    v7 = parse('(property "Reference" "#PWR01" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))')
    v10 = parse('(property "Rating" "16V" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))')
    shown = parse('(property "Value" "hide" (at 0 0 0) (effects (font (size 1.27 1.27))))')
    old = parse('(property "Value" "x" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide no)))')
    assert is_hidden(v7) and is_hidden(v10)
    assert not is_hidden(shown) and not is_hidden(old)       # a value spelt "hide" is text
    for n in (v7, v10):
        unhide(n)
        assert not is_hidden(n) and 'hide' not in dump(n)
