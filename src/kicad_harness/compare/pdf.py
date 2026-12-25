"""Datasheet pages as images: whole pages, crops in points or page fractions, and TI's
"Example board layout" / "Example stencil design" figures found from the page text."""
from PIL import Image, ImageChops

from .. import pdf as pdftool

DPI = 200
PT = 72.0


def render_page(pdf, page, dpi=DPI):
    return pdftool.render(pdf, page, dpi)


def page_words(pdf, page):
    """[(text, x0, y0, x1, y1)] in points."""
    return pdftool.words(pdf, page)


def find_text(pdf, text, pages=None):
    """[(page, line)] of the lines holding `text` (case-insensitive), to locate a figure."""
    hits = []
    out = pdftool.text(pdf, layout=True)
    for n, body in enumerate(out.split('\f'), 1):
        if pages and n not in pages:
            continue
        hits += [(n, line.strip()) for line in body.splitlines() if text.lower() in line.lower()]
    return hits


def unframe(im, frac=0.7):
    """Whiten rows and columns that are mostly dark: the drawing frame and header rule."""
    px = im.load()
    dark = [[sum(px[x, y]) < 660 for x in range(im.width)] for y in range(im.height)]
    for y in range(im.height):
        if sum(dark[y]) > frac * im.width:
            for x in range(im.width):
                px[x, y] = (255, 255, 255)
    for x in range(im.width):
        if sum(dark[y][x] for y in range(im.height)) > frac * im.height:
            for y in range(im.height):
                px[x, y] = (255, 255, 255)
    return im


def trim(im, pad=12):
    """Crop to the non-white content, keeping pad px around it."""
    diff = ImageChops.difference(im, Image.new('RGB', im.size, 'white')).convert('L')
    box = diff.point(lambda v: 255 if v > 40 else 0).getbbox()
    if not box:
        return im
    x0, y0, x1, y1 = box
    return im.crop((max(0, x0 - pad), max(0, y0 - pad),
                    min(im.width, x1 + pad), min(im.height, y1 + pad)))


def crop_pt(im, box, dpi=DPI):
    s = dpi / PT
    return im.crop(tuple(round(v * s) for v in box))


def crop_frac(im, box):
    """Crop by page fractions (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = box
    w, h = im.size
    return im.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))


def ti_figure(pdf, page, package, kind):
    """kind 'board' or 'stencil': the land pattern / solder paste example of a TI
    package page, from under the header to the end of its caption."""
    words = page_words(pdf, page)
    head = min((w for w in words if w[0] == package), key=lambda w: w[2])
    first = 'PATTERN' if kind == 'board' else 'PASTE'
    cap = next(w for i, w in enumerate(words[:-1])
               if w[0] == first and words[i + 1][0] == 'EXAMPLE' and w[2] > head[4])
    # caption block: following lines centred under it, each close below the last
    cx, y1 = (cap[1] + cap[3]) / 2, cap[4]
    for w in sorted(words, key=lambda w: w[2]):
        if w[2] > y1 - 1 and w[2] - y1 < 6 and abs((w[1] + w[3]) / 2 - cx) < 130:
            y1 = max(y1, w[4])
    im = render_page(pdf, page)
    wpt = im.width * PT / DPI
    return trim(unframe(crop_pt(im, (0.085 * wpt, head[4] + 14, 0.915 * wpt, y1 + 4))))


def figure(spec):
    """spec: ('ti', pdf, page, package, kind), ('box', pdf, page, (x0, y0, x1, y1) points)
    or ('frac', pdf, page, (x0, y0, x1, y1) page fractions)."""
    if spec[0] == 'ti':
        return ti_figure(*spec[1:])
    kind, pdf, page, box = spec
    if kind == 'frac':
        return crop_frac(render_page(pdf, page), box)
    return trim(crop_pt(render_page(pdf, page), box))
