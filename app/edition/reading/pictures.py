"""Photos and scans, made ready for a text reader. Only the reader's own process runs this (worker.py).

A phone photo lies on a table, a little turned and unevenly lit, and every
text reader does better on a straight, evenly lit sheet: of 107 amounts in
the made-up photos one found 43 as photographed and 99 after this.
"""

import io

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat

from app.edition.reading import Page, Unreadable

FORMATS = ("JPEG", "PNG", "WEBP", "TIFF", "GIF", "BMP")
SIDE = 3600  # the longest side worth reading
PIXELS = 120_000_000
Image.MAX_IMAGE_PIXELS = PIXELS
HEIC = (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1")


class Pictures:
    """A photo, or the pages of a fax saved as TIFF."""

    def __init__(self, data: bytes):
        if data[4:8] == b"ftyp" and data[8:12] in HEIC:
            raise Unreadable("heic")
        self.data = data
        try:
            self.file = Image.open(io.BytesIO(data), formats=FORMATS)
        except Image.DecompressionBombError:
            raise Unreadable("too_big") from None
        except Exception:  # Pillow's readers raise nearly anything on a broken file
            raise Unreadable("damaged") from None
        if self.file.width * self.file.height > PIXELS:
            raise Unreadable("too_big")
        # a GIF's further pictures are a film, not pages
        self.count = getattr(self.file, "n_frames", 1) if self.file.format == "TIFF" else 1

    def picture(self, i: int, mode: str = "L", side: int = SIDE) -> Image.Image:
        """Page i, upright as the phone noted it, on white where it is see-through."""
        im = self.file
        try:
            if self.count > 1:
                im.seek(i)
                if im.width * im.height > PIXELS:
                    raise Unreadable("too_big")
            im.draft(mode, (side, side))  # a JPEG is then opened at half size or less
            im = ImageOps.exif_transpose(im)
            if im.mode.startswith("I"):  # 16 bits a point; a plain convert would make it all white
                im = im.convert("I").point(lambda p: p / 256)
            elif im.mode in ("RGBA", "LA", "P", "PA"):
                im = im.convert("RGBA")
                white = Image.new("RGBA", im.size, "white")
                white.alpha_composite(im)
                im = white
            im = im.convert(mode)
        except (Unreadable, MemoryError):
            raise
        except Exception:
            raise Unreadable("damaged") from None
        if max(im.size) > side:
            im.thumbnail((side, side), Image.LANCZOS)
        return im

    def read(self, i: int):
        """The page, still without words, and its picture for the text reader."""
        im = self.picture(i)
        return Page(i + 1, *im.size, "picture"), im, 1.0

    def marks(self, page: Page) -> list[list[bytes]]:
        """What may be stamped on it, each in a few ways."""
        im = Pictures(self.data).picture(page.n - 1, "RGB", 1800)  # opened anew: a JPEG once read in grey stays grey
        return marks(im.rotate(page.turned, Image.BICUBIC, expand=True, fillcolor="white") if page.turned % 360 else im)


def flatten(im: Image.Image) -> Image.Image:
    """Even out shadow and dark: ink is what is darker than the paper round
    it, measured against that paper's own light. Pillow cannot divide one
    picture by another, so it goes in 16 steps of light."""
    small = im.resize((max(1, im.width // 8), max(1, im.height // 8)), Image.BILINEAR)
    paper = small.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(6)).resize(im.size, Image.BILINEAR)
    out = Image.new("L", im.size, 255)
    for low in range(0, 256, 16):
        band = paper.point([255 if low <= p < low + 16 else 0 for p in range(256)])
        if band.getbbox():
            light = low + 8
            out.paste(im.point([min(255, p * 255 // light) for p in range(256)]), (0, 0), band)
    return ImageOps.autocontrast(out, cutoff=(0.5, 40))


def tilt(flat: Image.Image, most: int = 12) -> float:
    """Degrees to turn so that the lines lie flat: there the rows of the page
    differ most, line after gap after line."""
    s = flat.copy()
    s.thumbnail((700, 700))
    s = ImageOps.invert(s).point([255 if p > 110 else 0 for p in range(256)])
    edge = int(min(s.size) * 0.06)
    s = s.crop((edge, edge, s.width - edge, s.height - edge))

    def sharp(angle):
        rows = s.rotate(angle, Image.BILINEAR).resize((1, s.height), Image.BOX).tobytes()
        return sum((a - b) ** 2 for a, b in zip(rows, rows[1:]))

    best = max(range(-most, most + 1), key=sharp)
    return max((best + q / 4 for q in range(-3, 4)), key=sharp)


def sheet(im: Image.Image) -> tuple[int, int, int, int]:
    """Where the bright sheet lies in a photo: rows and columns that are
    mostly bright. The whole picture when there is no clear edge."""
    whole = (0, 0, *im.size)
    s = im.copy()
    s.thumbnail((200, 200))
    s = s.filter(ImageFilter.MedianFilter(5))
    low, high = s.getextrema()
    s = s.point([255 if p > (low + high) / 2 else 0 for p in range(256)])
    cols = [i for i, v in enumerate(s.resize((s.width, 1), Image.BOX).tobytes()) if v > 90]
    rows = [i for i, v in enumerate(s.resize((1, s.height), Image.BOX).tobytes()) if v > 90]
    if not cols or not rows or (cols[-1] - cols[0]) * (rows[-1] - rows[0]) < 0.04 * s.width * s.height:
        return whole
    k = im.width / s.width
    return (int(cols[0] * k), int(rows[0] * k), min(im.width, int((cols[-1] + 1) * k)), min(im.height, int((rows[-1] + 1) * k)))


def ready(im: Image.Image, quarter: int = 0):
    """The picture for the text reader: (picture, turned, size, (scale, left, top)).

    turned and size are the whole page's, laid straight; a place in the
    picture is at place * scale + (left, top) on that page."""
    edge = int(ImageStat.Stat(im.crop((0, 0, im.width, min(20, im.height)))).mean[0])

    def turn(angle):
        return im.rotate(angle, Image.BICUBIC, expand=True, fillcolor=edge) if angle else im

    page = turn(quarter)
    # looked for on the sheet alone: the table's grain would hide it
    turned = quarter + tilt(flatten(page.crop(sheet(page))))
    page = turn(turned)
    box = sheet(page)
    flat = flatten(page.crop(box))
    scale = 1.0
    if max(flat.size) < 1800:
        scale = max(flat.size) / 1800
        flat = flat.resize((max(1, round(flat.width / scale)), max(1, round(flat.height / scale))), Image.LANCZOS)
    return flat, turned, page.size, (scale, box[0], box[1])


def marks(im: Image.Image) -> list[list[bytes]]:
    """The coloured ink of a photo or scan by itself and the thick strokes by themselves, piece by piece and laid
    straight: a PAID stamped over the lines, at an angle and in a frame, is no word to a text reader that reads the page."""
    im = im.crop(sheet(im.convert("L")))
    return _pieces(_coloured(im), 4) + _pieces(_thick(im), 3)


def _thick(im: Image.Image) -> Image.Image:
    """White where the strokes are too thick for the lines of a page, as a stamp's are."""
    im = im.convert("L")
    dark = flatten(im).point([255 if p < 150 else 0 for p in range(256)])
    wide = max(3, round(max(im.size) / 360)) | 1  # 5 points of 1,800: 10 point type has 2, a stamp 7 and more
    return ImageChops.darker(dark, dark.filter(ImageFilter.MinFilter(wide)).filter(ImageFilter.MaxFilter(wide + 2)))


def _pieces(ink: Image.Image, most: int) -> list[list[bytes]]:
    # pieces are looked for on a coarse grid, where the letters of one stamp touch
    k = max(ink.size) / 160
    grid = ink.resize((max(1, round(ink.width / k)), max(1, round(ink.height / k))), Image.BOX).point([255 if p > 25 else 0 for p in range(256)]).filter(ImageFilter.MaxFilter(3))
    w, h, left = *grid.size, {i for i, v in enumerate(grid.tobytes()) if v}
    boxes = []
    while left:
        todo, piece = [left.pop()], []
        while todo:
            i = todo.pop()
            piece.append(i)
            near = {i + d for d in (-w - 1, -w, -w + 1, -1, 1, w - 1, w, w + 1)} & left
            left -= near
            todo += near
        xs, ys = [i % w for i in piece], [i // w for i in piece]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs) + 1, max(ys) + 1
        # not a table's edge in the photo, a line of coloured words or the whole sheet
        if x0 > 0 and y0 > 0 and x1 < w and y1 < h and max(x1 - x0, y1 - y0) > 0.08 * w and min(x1 - x0, y1 - y0) > 3 and (x1 - x0) * (y1 - y0) < 0.4 * w * h:
            boxes.append((len(piece), (int(x0 * k), int(y0 * k), int(x1 * k), int(y1 * k))))
    return [straight(ImageOps.invert(ink.crop(box))) for _, box in sorted(boxes, reverse=True)[:most]]


def _coloured(im: Image.Image) -> Image.Image:
    """White where the ink has a colour, black elsewhere; measured against the paper's own tint."""
    r, g, b = im.convert("RGB").split()
    much = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b), ImageChops.darker(ImageChops.darker(r, g), b))
    least = ImageStat.Stat(much).median[0] + 45
    return much.point([255 if p > least else 0 for p in range(256)])


def stamped(im: Image.Image) -> list[bytes]:
    """A picture on a page of text, for the text reader: its colour alone when it has some, for words may lie under it."""
    ink = _coloured(im)
    return straight(ImageOps.invert(ink) if ImageStat.Stat(ink).mean[0] > 8 else im.convert("L"))


def straight(im: Image.Image) -> list[bytes]:
    """Dark ink on white, turned until it lies flat, and as large as a text reader likes it. Without the frame round it,
    and with it too: what is taken for a frame's side can be a P's."""
    side = int((im.width**2 + im.height**2) ** 0.5) + 4
    whole = Image.new("L", (side, side), 255)
    whole.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
    ink = ImageOps.invert(whole.rotate(tilt(whole, 45), Image.BICUBIC, fillcolor=255)).point([255 if p > 110 else 0 for p in range(256)])
    out = []
    for _ in range(3):  # a frame may have two lines
        if not (box := ink.getbbox()) or box[2] - box[0] < 12 or box[3] - box[1] < 8:
            break
        ink = ink.crop(box)
        w, h = ink.size
        k = min(60 / h, 1800 / w)
        out.append(png(ImageOps.expand(ImageOps.invert(ink.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)), 40, 255)))
        rows, cols = ink.resize((1, h), Image.BOX).tobytes(), ink.resize((w, 1), Image.BOX).tobytes()
        lines = [y for y, v in enumerate(rows) if v > 140 and not 0.2 * h < y < 0.8 * h], [x for x, v in enumerate(cols) if v > 190 and not 0.12 * w < x < 0.88 * w]
        if not any(lines):
            break
        for y in lines[0]:
            ink.paste(0, (0, y, w, y + 1))
        for x in lines[1]:
            ink.paste(0, (x, 0, x + 1, h))
    return out


def jpeg(im: Image.Image, width: int, turned: float) -> bytes:
    """What the person sees: turned like the page's words, and no wider than asked."""
    if turned % 360:
        im = im.rotate(turned, Image.BICUBIC, expand=True, fillcolor="white")
    if im.width > width:
        im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def piece(im: Image.Image, place, turned: float) -> Image.Image:
    """The part of a page at `place`: (left, top, right, bottom) in shares of
    the page as it is shown, laid straight."""
    if turned % 360:
        im = im.rotate(turned, Image.BICUBIC, expand=True, fillcolor="white")
    if not place:
        return im
    x0, y0, x1, y1 = (min(max(v, 0.0), 1.0) for v in place)
    return im.crop((int(x0 * im.width), int(y0 * im.height), max(int(x1 * im.width), int(x0 * im.width) + 1), max(int(y1 * im.height), int(y0 * im.height) + 1)))


def kept(images: list[Image.Image]) -> bytes:
    """Pictures as a file to keep: a JPEG, or a PDF of several."""
    out = io.BytesIO()
    if len(images) == 1:
        images[0].save(out, "JPEG", quality=88)
    else:
        images[0].save(out, "PDF", save_all=True, append_images=images[1:], resolution=200, quality=88)
    return out.getvalue()


def on_white(im: Image.Image, edge: int) -> bytes:
    """A piece of a page with paper round it: text readers lose what touches the edge. White letters on a dark band are made dark."""
    im = im.convert("L")
    if ImageStat.Stat(im).median[0] < 128:
        im = ImageOps.invert(im)
    return png(ImageOps.expand(ImageOps.autocontrast(im), edge, 255))


def png(im: Image.Image) -> bytes:
    out = io.BytesIO()
    im.save(out, "PNG", compress_level=1)
    return out.getvalue()
