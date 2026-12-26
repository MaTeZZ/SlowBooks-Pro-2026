"""Photos and scans, made ready for a text reader. Only the reader's own process runs this (worker.py).

A phone photo lies on a table, a little turned and unevenly lit, and every
text reader does better on a straight, evenly lit sheet: of 107 amounts in
the made-up photos one found 43 as photographed and 99 after this.
"""

import io

from PIL import Image, ImageFilter, ImageOps, ImageStat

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


def jpeg(im: Image.Image, width: int, turned: float) -> bytes:
    """What the person sees: turned like the page's words, and no wider than asked."""
    if turned % 360:
        im = im.rotate(turned, Image.BICUBIC, expand=True, fillcolor="white")
    if im.width > width:
        im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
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
