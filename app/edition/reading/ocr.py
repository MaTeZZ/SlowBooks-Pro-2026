"""The words of a page that is a picture, through the text reader this
computer has: the one in Windows or macOS (upstream's bridge to them), else
Tesseract when a person installed it.

What comes out is a machine's guess at ink. It is never a proof: that is the
sum on the page (fields.py) and the person who looks.
"""

import logging
import os
import re
import subprocess

from app.edition.reading import Word, words as w

log = logging.getLogger("slowbooks.edition.reading")

NAMES = {"winrt": "windows", "vision": "apple", "tesseract": "tesseract"}
ENOUGH = 12  # words' worth: such a page lies the right way up
SECONDS = 60
OLD_WINDOWS = 2600  # the longest side an older Windows takes
_KNOWN = re.compile(
    r"^(sub-?total|total|tax|date|amount|balance|cash|card|receipt|invoice|description|qty|due|the|and|thank|you"
    r"|\$?\d[\d,]*\.\d\d-?|\d\d/\d\d/\d{2,4})$", re.I,
)


def recognize(png: bytes, engine: str | None = None) -> tuple[str, list[Word]]:
    """(windows|apple|tesseract|none, words in the picture's own points)"""
    try:
        from app.services import ocr_engines

        found = ocr_engines.get_engine(engine)
        if not found.available():
            return "none", []
        name = NAMES.get(found.name, found.name)
        words = _tesseract(png) if name == "tesseract" else _built_in(found, png)
        return name, w.mend(words)
    except Exception:  # a page nothing could read goes to the person; the file's other pages still count
        log.exception("The text reader failed on a page")
        return "none", []


def at(jpeg: bytes, place, engine: str | None = None) -> str:
    """What stands at `place` (left, top, right, bottom in shares of the page),
    read by itself: for a word that has to be right, a second look."""
    import io

    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(jpeg)) as im:  # drawn by our own process
        im = im.convert("L")
        x0, y0, x1, y1 = (v * side for v, side in zip(place, (*im.size, *im.size)))
        high = max(y1 - y0, 1)
        box = [int(v) for v in (max(x0 - high, 0), max(y0 - 0.6 * high, 0), min(x1 + high, im.width), min(y1 + 0.6 * high, im.height))]
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            return ""
        piece = im.crop(box)
        piece = piece.resize((max(1, round(piece.width * 80 / piece.height)), 80), Image.LANCZOS)
        out = io.BytesIO()
        ImageOps.expand(ImageOps.autocontrast(piece), 40, 255).save(out, "PNG", compress_level=1)
    return " ".join(word.text for word in recognize(out.getvalue(), engine)[1])


def _built_in(engine, png: bytes) -> list[Word]:
    try:
        found = engine.recognize(png).words
        k = 1.0
    except Exception:
        smaller, k = _smaller(png)
        if k == 1:
            raise
        found = engine.recognize(smaller).words
    return [part for b in found for part in _split(b.text, b.left * k, b.top * k, b.width * k, b.height * k)]


def _smaller(png: bytes) -> tuple[bytes, float]:
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(png))  # our own process made this picture
    k = max(im.size) / OLD_WINDOWS
    if k <= 1:
        return png, 1
    out = io.BytesIO()
    im.resize((int(im.width / k), int(im.height / k)), Image.LANCZOS).save(out, "PNG", compress_level=1)
    return out.getvalue(), k


def _split(text: str, left: float, top: float, width: float, height: float) -> list[Word]:
    """macOS gives a whole line as one box. Its words' places are shared out evenly."""
    n = max(len(text), 1)
    return [Word(m[0], left + width * m.start() / n, top, left + width * m.end() / n, top + height) for m in re.finditer(r"\S+", text or "")]


def _tesseract(png: bytes) -> list[Word]:
    """Not through upstream's call: it reads the page as columns and loses the
    amounts at the right of a photo. Read as one block of lines they stay."""
    from app.services import ocr_service

    done = subprocess.run(
        [ocr_service.tesseract_cmd() or "tesseract", "stdin", "stdout", "--psm", "6", "-l", ocr_service.ocr_language() or "eng", "tsv"],
        input=png, capture_output=True, timeout=SECONDS, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        # its threads wait for each other in a loop: on a busy computer one line took 23 s, with one thread 0.1 s
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    if done.returncode:
        raise OSError(f"tesseract ended with {done.returncode}")
    _, found = ocr_service._parse_tesseract_tsv(done.stdout.decode("utf-8", "replace"))
    return [Word(b["text"], b["left"], b["top"], b["left"] + b["width"], b["top"] + b["height"]) for b in found]


def worth(words: list[Word]) -> float:
    """How much sense the words make: a page on its side gives letters, not words."""
    points = 0
    for word in words:
        points += len(re.findall(r"[A-Za-z]{3,}|\d+\.\d\d", word.text)) and (3 if _KNOWN.match(word.text) else 0)
    return points
