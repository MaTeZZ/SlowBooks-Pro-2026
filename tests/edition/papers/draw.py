"""Drawing helpers for the made-up test set: till paper, photographs of it, web-style PDFs and bare PDFs."""

import io
import os
import random
import zlib
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter

HERE = Path(__file__).parent
os.environ.setdefault("SOURCE_DATE_EPOCH", "1798761600")  # a font cut down for a PDF is stamped with the time
PHOTOS = True  # False: no photos and no scans, which take nearly all the time
# the second is what a Windows computer has
FONTS = {
    "dejavu": ("DejaVuSansMono.ttf", "consola.ttf"),
    "dejavub": ("DejaVuSansMono-Bold.ttf", "consolab.ttf"),
    "liberation": ("LiberationMono-Regular.ttf", "cour.ttf"),
    "liberationb": ("LiberationMono-Bold.ttf", "courbd.ttf"),
    "sans": ("LiberationSans-Regular.ttf", "arial.ttf"),
    "sansb": ("LiberationSans-Bold.ttf", "arialbd.ttf"),
}


def grain(size, sigma, rng):
    """Repeatable noise around 128 (Pillow's own effect_noise cannot be seeded)."""
    return Image.frombytes("L", size, rng.randbytes(size[0] * size[1])).point(lambda p: max(0, min(255, int(128 + (p - 128) * sigma / 74))))


def font(name, size):
    if name == "hand":
        return ImageFont.truetype(str(HERE / "fonts/Caveat.ttf"), size)
    first, second = FONTS[name]
    try:
        return ImageFont.truetype(first, size)
    except OSError:
        return ImageFont.truetype(second, size)


def slip(lines, face="dejavu", width=640, size=26, ink=20):
    """A till receipt. A line is "text" (centred), ("left", "right"), "---", or a dict with
    left/right/size/bold/hand/center."""
    rng = random.Random(str(lines)[:200])
    img = Image.new("L", (width, 6000), 250)
    d = ImageDraw.Draw(img)
    y, pad = 40, 30
    for ln in lines:
        if ln == "":
            y += size // 2
            continue
        if ln == "---":
            d.text((pad, y), "-" * int((width - 2 * pad) / d.textlength("-", font(face, size))), ink, font(face, size))
            y += int(size * 1.3)
            continue
        if isinstance(ln, str):
            ln = {"center": ln}
        elif isinstance(ln, tuple):
            ln = {"left": ln[0], "right": ln[1]}
        s = ln.get("size", size)
        f = font(face + "b" if ln.get("bold") else face, s)
        if "center" in ln:
            d.text(((width - d.textlength(ln["center"], f)) / 2, y), ln["center"], ink, f)
        if ln.get("left"):
            d.text((pad, y), ln["left"], ink, f)
        if ln.get("right"):
            d.text((width - pad - d.textlength(ln["right"], f), y), ln["right"], ink, f)
        if ln.get("hand"):
            h = font("hand", int(s * 1.9))
            t = Image.new("L", (width, s * 4), 255)
            td = ImageDraw.Draw(t)
            td.text((10, 0), ln["hand"], 45, h, stroke_width=1)
            t = t.rotate(rng.uniform(-2, 4), fillcolor=255)
            w = int(td.textlength(ln["hand"], h)) + 30
            t = t.crop((0, 0, w, s * 4))
            box = (width - pad - w, y - s)
            img.paste(ImageChops.darker(img.crop((box[0], max(0, box[1]), box[0] + w, max(0, box[1]) + t.height)), t), (box[0], max(0, box[1])))
        y += int(s * 1.35)
    return img.crop((0, 0, width, y + 50))


def photo(img, seed, tilt=0.0, turn=0, dark=1.0, shadow=0.0, blur=0.0, noise=8, fade=0.0, skew=0.0, bg=(120, 90, 62), margin=0.12, wave=0.0, height=2000):
    """What a phone makes of it: on a table, tilted, unevenly lit, a little soft and grainy."""
    if not PHOTOS:
        return None
    rng = random.Random(seed)
    img = img.convert("L")
    if fade:
        img = img.point(lambda p: int(255 - (255 - p) * (1 - fade)))
    if wave:  # creased paper: bands of light and dark
        band = Image.new("L", (1, img.height))
        band.putdata([int(255 * (1 - wave * abs(((y / 170 + rng.random() * 0.08) % 2) - 1))) for y in range(img.height)])
        img = ImageChops.multiply(img, band.resize(img.size))
    mx, my = int(img.width * margin) + 20, int(img.height * margin / 2) + 20
    page = Image.new("RGB", (img.width + 2 * mx, img.height + 2 * my), bg)
    page = Image.blend(page, grain(page.size, 40, rng).convert("RGB"), 0.15)
    page.paste(ImageOps.colorize(img, (15, 15, 20), (246, 243, 236)), (mx, my))
    if skew:
        w, h = page.size
        page = page.transform((w, h), Image.QUAD, (skew * w, 0, 0, h, w, h, w - skew * w * 0.6, skew * h * 0.3), Image.BICUBIC)
    if tilt:
        page = page.rotate(tilt, Image.BICUBIC, expand=True, fillcolor=bg)
    page = page.resize((int(page.width * height / page.height), height), Image.LANCZOS)
    if shadow:
        g = Image.linear_gradient("L").resize(page.size).rotate(90 * rng.randrange(4), expand=False)
        g = g.point(lambda p: int(255 - shadow * (255 - p)))
        page = ImageChops.multiply(page, Image.merge("RGB", (g, g, g)))
    if dark != 1:
        page = ImageEnhance.Brightness(page).enhance(dark)
    if blur:
        page = page.filter(ImageFilter.GaussianBlur(blur))
    if noise:
        n = grain(page.size, noise, rng).convert("RGB")
        page = ImageChops.add(page, n, 1, -128)
    return page.rotate(turn, expand=True) if turn else page


def html_pdf(body, css="", page="Letter", margin="16mm"):
    from weasyprint import HTML

    return HTML(
        string=f"<style>@page{{size:{page};margin:{margin}}}body{{font:10pt 'Liberation Sans';color:#111}}table{{border-collapse:collapse;width:100%}}"
        f"td,th{{padding:2pt 4pt;text-align:left;vertical-align:top}}.r{{text-align:right}}.pg{{break-after:page}}.pg:last-child{{break-after:auto}}{css}</style>{body}"
    ).write_pdf()


def pictures(pdf, dpi=200):
    doc = pdfium.PdfDocument(pdf)
    return [doc[i].render(scale=dpi / 72).to_pil() for i in range(len(doc))]


# how wide Helvetica's letters are, for a program that places every letter alone
W = dict(zip(" !#$&()*,-./0123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", (
    0.278, 0.278, 0.556, 0.556, 0.667, 0.333, 0.333, 0.389, 0.278, 0.333, 0.278, 0.278, *[0.556] * 10, 0.278,
    0.667, 0.667, 0.722, 0.722, 0.667, 0.611, 0.778, 0.722, 0.278, 0.5, 0.667, 0.556, 0.833, 0.722, 0.778, 0.667, 0.778, 0.722, 0.667, 0.611, 0.722, 0.667, 0.944, 0.667, 0.667, 0.611,
    0.556, 0.556, 0.5, 0.556, 0.556, 0.278, 0.556, 0.556, 0.222, 0.222, 0.5, 0.222, 0.833, 0.556, 0.556, 0.556, 0.556, 0.333, 0.5, 0.278, 0.556, 0.5, 0.722, 0.5, 0.5, 0.5,
)))


def bare_pdf(pages, size=(612, 792)):
    """A PDF written by hand: pages = [[(x, y, size, text, {options})]], y from the top.
    Options: right, white, invisible, letters (each letter placed alone, as old statement printers do)."""
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", None, b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"]
    kids = []
    for texts in pages:
        out = []
        for x, y, s, t, o in texts:
            if o.get("right"):
                x -= sum(W.get(c, 0.6) for c in t) * s

            def esc(v):
                return v.encode("cp1252", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")

            head = b"q " + (b"1 1 1 rg " if o.get("white") else b"") + b"BT " + (b"3 Tr " if o.get("invisible") else b"") + b"/F %.2f Tf " % s
            if o.get("letters"):
                for c in t:
                    if c != " ":
                        out.append(head + b"1 0 0 1 %.2f %.2f Tm (%s) Tj ET Q" % (x, size[1] - y, esc(c)))
                    x += W.get(c, 0.6) * s
            else:
                out.append(head + b"1 0 0 1 %.2f %.2f Tm (%s) Tj ET Q" % (x, size[1] - y, esc(t)))
        data = zlib.compress(b"\n".join(out))
        objs.append(b"<</Filter/FlateDecode/Length %d>>stream\n" % len(data) + data + b"\nendstream")
        objs.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]/Contents %d 0 R/Resources<</Font<</F 3 0 R>>>>>>" % (*size, len(objs)))
        kids.append(b"%d 0 R" % len(objs))
    objs[1] = b"<</Type/Pages/Kids[" + b" ".join(kids) + b"]/Count %d>>" % len(kids)
    buf = io.BytesIO(b"%PDF-1.4\n")
    buf.seek(0, 2)
    offs = []
    for i, ob in enumerate(objs, 1):
        offs.append(buf.tell())
        buf.write(b"%d 0 obj\n" % i + ob + b"\nendobj\n")
    x = buf.tell()
    buf.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs))
    buf.write(b"trailer <</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x))
    return buf.getvalue()


def overlay(pdf, pages):
    """Put bare text on top of an existing PDF (page by page)."""
    top, w = PdfReader(io.BytesIO(bare_pdf(pages))), PdfWriter(clone_from=io.BytesIO(pdf))
    for i, p in enumerate(top.pages):
        w.pages[i].merge_page(p)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def picture_pdf(images, dpi=200, quality=80):
    """A scan: pictures only."""
    if not PHOTOS:
        return None
    b = io.BytesIO()
    ims = [i.convert("RGB") for i in images]
    ims[0].save(b, "PDF", save_all=True, append_images=ims[1:], resolution=dpi, quality=quality)
    return b.getvalue()


def scanned(pdf, seed, tilt=0.4, noise=10, dpi=200, dark=1.0, words=None):
    """Print, scan. words: a function that spoils a word; then the scanner's own (unseen) text goes over it."""
    if not PHOTOS:
        return None
    out, rng = [], random.Random(seed)
    for i, im in enumerate(pictures(pdf, dpi)):
        im = im.convert("L").rotate(tilt if i % 2 == 0 else -tilt, Image.BICUBIC, fillcolor=255)
        im = ImageChops.add(im, grain(im.size, noise, rng), 1, -128).filter(ImageFilter.GaussianBlur(0.6))
        out.append(ImageEnhance.Brightness(im).enhance(dark))
    scan = picture_pdf(out, dpi)
    if not words:
        return scan
    doc, layer = pdfium.PdfDocument(pdf), []
    for i in range(len(doc)):
        tp, h, texts = doc[i].get_textpage(), doc[i].get_height(), []
        for r in range(tp.count_rects()):
            l, b, rr, t = tp.get_rect(r)
            texts.append((l, h - b, max(4, (t - b) * 0.95), words(tp.get_text_bounded(l, b, rr, t).strip()), {"invisible": True}))
        layer.append(texts)
    return overlay(scan, layer)
