// Datasheet PDFs through macOS's PDFKit, for machines without poppler.  Run by
// kicad_harness.pdf as `osascript -l JavaScript pdfkit.js <mode> <pdf> ...`:
//   text   <pdf> <first> <last>            the pages' text, a form feed after each page
//   words  <pdf> <first> <last>            JSON: per page, [text, x0, y0, x1, y1] of each
//                                          word in points, origin top-left of the crop box
//                                          (what `pdftotext -bbox` gives)
//   render <pdf> <page> <dpi> <out.png>    one page as a PNG
// A PDF that does not open (not a PDF, broken, encrypted) is an error (exit 1).
ObjC.import('Quartz');
ObjC.import('Foundation');
ObjC.import('AppKit');

function open(path) {
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(path));
  if (doc.isNil() || doc.pageCount === 0) throw new Error('cannot open ' + path);
  if (doc.isLocked) throw new Error('encrypted: ' + path);
  return doc;
}

function range(doc, first, last) {
  const n = doc.pageCount;
  const a = Math.max(1, parseInt(first || '1')), b = Math.min(n, parseInt(last || String(n)));
  if (a > n) throw new Error('no page ' + a + ' (' + n + ' pages)');   // as pdftotext fails
  const out = [];
  for (let i = a; i <= b; i++) out.push(i - 1);
  return out;
}

function pageText(p) {
  const s = p.string;
  return s.isNil() ? '' : s.js;
}

function pageWords(p) {
  const box = p.boundsForBox($.kPDFDisplayBoxCropBox);
  const H = box.size.height, X = box.origin.x, Y = box.origin.y;
  const str = pageText(p), out = [], re = /\S+/g;
  let m;
  while ((m = re.exec(str)) !== null) {
    const sel = p.selectionForRange($.NSMakeRange(m.index, m[0].length));
    if (sel.isNil()) continue;
    const b = sel.boundsForPage(p);
    if (b.size.width <= 0 || b.size.height <= 0) continue;
    const x0 = b.origin.x - X, y1 = H - (b.origin.y - Y);
    out.push([m[0], x0, y1 - b.size.height, x0 + b.size.width, y1]);
  }
  return out;
}

function render(p, dpi, out) {
  const box = p.boundsForBox($.kPDFDisplayBoxCropBox);
  const s = dpi / 72.0;
  let w = Math.round(box.size.width * s), h = Math.round(box.size.height * s);
  if (p.rotation % 180 !== 0) { const t = w; w = h; h = t; }
  const ctx = $.CGBitmapContextCreate(null, w, h, 8, 0, $.CGColorSpaceCreateDeviceRGB(),
                                      $.kCGImageAlphaNoneSkipLast);
  $.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1);
  $.CGContextFillRect(ctx, $.CGRectMake(0, 0, w, h));
  $.CGContextScaleCTM(ctx, s, s);
  $.CGContextSetInterpolationQuality(ctx, $.kCGInterpolationHigh);
  p.drawWithBoxToContext($.kPDFDisplayBoxCropBox, ctx);   // applies the page's rotation
  const rep = $.NSBitmapImageRep.alloc.initWithCGImage($.CGBitmapContextCreateImage(ctx));
  const png = rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG,
                                                    $.NSDictionary.dictionary);
  if (!png.writeToFileAtomically(out, true)) throw new Error('cannot write ' + out);
  return w + 'x' + h;
}

function run(argv) {
  const mode = argv[0], doc = open(argv[1]);
  if (mode === 'text') {
    return range(doc, argv[2], argv[3]).map(i => pageText(doc.pageAtIndex(i)) + '\f').join('');
  }
  if (mode === 'words') {
    return JSON.stringify(range(doc, argv[2], argv[3]).map(i => pageWords(doc.pageAtIndex(i))));
  }
  if (mode === 'render') {
    const [i] = range(doc, argv[2], argv[2]);   // past the last page: "no page N", as text
    return render(doc.pageAtIndex(i), parseFloat(argv[3]), argv[4]);
  }
  throw new Error('unknown mode ' + mode);
}
