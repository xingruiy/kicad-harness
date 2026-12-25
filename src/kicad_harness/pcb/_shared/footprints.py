"""Measure wire pads against the KiCad board outline."""


def wire_pad_edge_findings(board, names, edge):
    """[(severity, message, where)] for wire-pad copper of footprints named in `names`
    closer than `edge` mm to the board outline."""
    from shapely.geometry import Polygon

    from .driver import kicad
    P = kicad()
    b = P.LoadBoard(board)
    ol = P.SHAPE_POLY_SET()
    if not b.GetBoardPolygonOutlines(ol, True) or not ol.OutlineCount():
        return []

    def polygon(o):
        return Polygon([(P.ToMM(o.CPoint(k).x), P.ToMM(o.CPoint(k).y))
                        for k in range(o.PointCount())])
    poly = polygon(ol.COutline(0))
    out = []
    for fpr in b.GetFootprints():
        if fpr.GetFPID().GetLibItemName().wx_str() not in names:
            continue
        for pad in fpr.Pads():
            layer = P.F_Cu if pad.IsOnLayer(P.F_Cu) else P.B_Cu
            cu = pad.GetEffectivePolygon(layer, P.ERROR_INSIDE)
            shape = polygon(cu.COutline(0))
            d = poly.exterior.distance(shape)
            if not poly.contains(shape):
                d = -d
            if d < edge - 1e-3:
                out.append(('warning', f'{fpr.GetReference()} pad {pad.GetNumber()}: copper '
                            f'{d:.2f} mm from the board edge (>= {edge})', ''))
    return out
