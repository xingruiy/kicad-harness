"""Datasheet PDFs as text, word positions and page images.  poppler's pdftotext /
pdftoppm do it where they are installed; on macOS without them, PDFKit does, through
osascript and pdfkit.js (nothing to install).  `text_tool()` / `image_tool()` say which."""
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile

from .tools import run, which

JXA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pdfkit.js')
TEXT_HINT = 'install poppler-utils (pdftotext)'
IMAGE_HINT = 'install poppler-utils (pdftoppm)'
PDFKIT = 'macOS PDFKit'


class Unreadable(RuntimeError):
    """The PDF can't be opened: not a PDF, broken, or encrypted."""


def pdfkit():
    """osascript's path when PDFKit can stand in for poppler (macOS), else None."""
    return which('osascript') if sys.platform == 'darwin' else None


def text_tool():
    """'pdftotext', 'pdfkit' or None: what reads a PDF's text here."""
    return 'pdftotext' if which('pdftotext') else ('pdfkit' if pdfkit() else None)


def image_tool():
    """'pdftoppm', 'pdfkit' or None: what renders a PDF's pages here."""
    return 'pdftoppm' if which('pdftoppm') else ('pdfkit' if pdfkit() else None)


def _jxa(mode, *args):
    r = subprocess.run([pdfkit(), '-l', 'JavaScript', JXA, mode, *map(str, args)],
                       capture_output=True, text=True)
    if r.returncode:
        err = r.stderr.strip().splitlines()
        raise Unreadable(err[-1] if err else f'pdfkit.js {mode} failed')
    return r.stdout[:-1] if r.stdout.endswith('\n') else r.stdout   # osascript adds one


def text(pdf, first=None, last=None, layout=False):
    """The text of pages first..last (all when None), a form feed after each page, as
    `pdftotext [-layout]` prints it.  With PDFKit the layout is rebuilt from the word
    positions: one row per text line, words at the columns their x positions give."""
    tool = text_tool()
    if tool == 'pdftotext':
        args = ['-q', *(['-layout'] if layout else []),
                *(['-f', first] if first else []), *(['-l', last] if last else [])]
        r = run('pdftotext', *args, pdf, '-', check=False)
        if r.returncode:
            raise Unreadable(f'pdftotext cannot read {pdf}')
        return r.stdout
    if tool != 'pdfkit':
        raise RuntimeError(f'no PDF text tool: {TEXT_HINT}')
    if not layout:
        return _jxa('text', pdf, first or 1, last or '')
    pages = json.loads(_jxa('words', pdf, first or 1, last or ''))
    return ''.join(layout_text(words) + '\f' for words in pages)


def layout_text(words, space_width=None):
    """Lines of text from [(text, x0, y0, x1, y1)], laid out as `pdftotext -layout` does:
    words whose vertical centres fall within half a word height of each other form a
    row; between two words go as many spaces as fit in the gap (at least one), and the
    first word is indented by its distance from the page's left margin.  A space is 0.28
    of the row's text height (Helvetica's, at the font size) unless given."""
    if not words:
        return ''
    rows = []                                          # [centre, height, [words]]
    for w in sorted(words, key=lambda w: ((w[2] + w[4]) / 2, w[1])):
        cy, h = (w[2] + w[4]) / 2, w[4] - w[2]
        if rows and abs(cy - rows[-1][0]) <= max(h, rows[-1][1]) / 2:
            rows[-1][2].append(w)
            rows[-1][0] = (rows[-1][0] * (len(rows[-1][2]) - 1) + cy) / len(rows[-1][2])
            rows[-1][1] = max(rows[-1][1], h)
        else:
            rows.append([cy, h, [w]])
    left = min(w[1] for w in words)
    lines = []
    for _, _, row in rows:
        row.sort(key=lambda w: w[1])
        sw = space_width or max(0.28 * statistics.median(w[4] - w[2] for w in row), 0.5)
        line, x = '', left
        for w in row:
            line += ' ' * (max(1, round((w[1] - x) / sw)) if line else
                           max(0, round((w[1] - x) / sw))) + w[0]
            x = w[3]
        lines.append(line)
    return '\n'.join(lines) + '\n'


def words(pdf, page):
    """[(text, x0, y0, x1, y1)] of one page in points, origin top-left."""
    if text_tool() == 'pdftotext':
        out = run('pdftotext', '-f', page, '-l', page, '-bbox', pdf, '-').stdout
        return [(m[4], *map(float, m[:4])) for m in re.findall(
            r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">'
            r'([^<]*)</word>', out)]
    if text_tool() != 'pdfkit':
        raise RuntimeError(f'no PDF text tool: {TEXT_HINT}')
    return [tuple(w) for w in json.loads(_jxa('words', pdf, page, page))[0]]


def render(pdf, page, dpi):
    """One page as a PIL RGB image."""
    from PIL import Image
    tool = image_tool()
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, 'p.png')
        if tool == 'pdftoppm':
            run('pdftoppm', '-r', dpi, '-png', '-singlefile', '-f', page, '-l', page, pdf,
                out[:-4])
        elif tool == 'pdfkit':
            _jxa('render', pdf, page, dpi, out)
        else:
            raise RuntimeError(f'no PDF image tool: {IMAGE_HINT}')
        return Image.open(out).convert('RGB')


def has_text(pdf, pages=3):
    """Whether the first pages hold searchable text (a scan has none).  Raises Unreadable."""
    return len(re.sub(r'\s', '', text(pdf, 1, pages))) >= 20
