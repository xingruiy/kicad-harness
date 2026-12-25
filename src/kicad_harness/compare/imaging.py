"""Panel layout for comparison images: titles, wrapped captions, scaling, rows."""
from PIL import Image, ImageDraw, ImageFont

GAP = 40


def font(size, bold=False):
    """DejaVu Sans: the system's (Linux), else the copy matplotlib ships (macOS and
    Windows have none by that name).  Pillow's built-in font has no µ or Ω, so a value
    such as 1000µF would come out as a box."""
    name = 'DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        pass
    try:
        from matplotlib import font_manager
        path = font_manager.findfont(font_manager.FontProperties(
            family='DejaVu Sans', weight='bold' if bold else 'normal'), fallback_to_default=False)
        return ImageFont.truetype(path, size)
    except (ImportError, OSError, ValueError):
        return ImageFont.load_default()


BIG, MID, SMALL = font(26, True), font(20, True), font(18)


def wrap(text, fnt, width):
    lines, cur = [], ''
    for word in text.split():
        t = f'{cur} {word}'.strip()
        if cur and fnt.getlength(t) > width:
            lines.append(cur)
            t = word
        cur = t
    return lines + [cur] if cur else lines


def panel(im, title, lines, min_w=420):
    """im with a title and wrapped lines above it, at least min_w wide."""
    w = max(im.width, min_w)
    body = [l for line in lines for l in wrap(line, SMALL, w - 24)]
    cap = 44 + 23 * len(body) + 8
    out = Image.new('RGB', (w, cap + im.height), 'white')
    out.paste(im, ((w - im.width) // 2, cap))
    d = ImageDraw.Draw(out)
    d.text((12, 8), title, fill='black', font=MID)
    for i, line in enumerate(body):
        d.text((12, 42 + 23 * i), line, fill='#444444', font=SMALL)
    return out


CAPTION = 110           # px above each caption()ed panel


def caption(im, text, sub, max_lines=3):
    """Title and a subtitle wrapped to the panel width, in a fixed CAPTION band above the
    image (so panels in a row line up)."""
    lines = wrap(sub, SMALL, im.width - 24) or ['']
    out = Image.new('RGB', (im.width, im.height + CAPTION), 'white')
    out.paste(im, (0, CAPTION))
    d = ImageDraw.Draw(out)
    d.text((12, 8), text, fill='black', font=BIG)
    for i, line in enumerate(lines[:max_lines]):
        d.text((12, 42 + 22 * i), line, fill='#555555', font=SMALL)
    return out


def fit(im, h):
    return im.resize((round(im.width * h / im.height), h), Image.LANCZOS)


def row(images, gap=GAP):
    """Images side by side, top-aligned, on white."""
    h = max(i.height for i in images)
    out = Image.new('RGB', (sum(i.width for i in images) + gap * (len(images) - 1), h), 'white')
    x = 0
    for i in images:
        out.paste(i, (x, 0))
        x += i.width + gap
    return out


def side_by_side(left, right, path, gap=GAP):
    out = row([left, right], gap)
    out.save(path)
    return path


def stack(title, head, rows, path, gap=GAP):
    """A titled sheet: header lines, then rows separated by rules."""
    width = max(r.width for r in rows)
    hlines = [l for line in head for l in wrap(line, SMALL, width - 24)]
    top = 52 + 24 * len(hlines) + gap
    out = Image.new('RGB', (width, top + sum(r.height + gap for r in rows)), 'white')
    d = ImageDraw.Draw(out)
    d.text((12, 12), title, fill='black', font=BIG)
    for i, line in enumerate(hlines):
        d.text((12, 52 + 24 * i), line, fill='#444444', font=SMALL)
    y = top
    for r in rows:
        d.line([(0, y - gap // 2), (width, y - gap // 2)], fill='#dddddd', width=2)
        out.paste(r, (0, y))
        y += r.height + gap
    out.save(path)
    return path
