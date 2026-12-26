"""Files made to hurt a reader: too much memory, no end, broken, lying. All written here, none found."""

import io
import zlib

FONT = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"
TEXT = b"BT /F 12 Tf 72 700 Td (Total 42.50 for five good words) Tj ET"


def raw(objects: list[bytes]) -> bytes:
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    places = []
    for i, body in enumerate(objects, 1):
        places.append(out.tell())
        out.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    table = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % p for p in places))
    out.write(b"trailer <</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, table))
    return out.getvalue()


def stream(head: bytes, data: bytes) -> bytes:
    return b"<<" + head + b"/Length %d>>stream\n" % len(data) + data + b"\nendstream"


def one_page(content: bytes, size=b"0 0 612 792", more=b"", packed=b"", font=FONT) -> list[bytes]:
    return [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[" + size + b"]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>" + more + b">>>>",
        stream(packed, content),
        font,
    ]


def bomb(megabytes: int) -> bytes:
    pack = zlib.compressobj(9)
    return b"".join([pack.compress(b" " * (1 << 20)) for _ in range(megabytes)] + [pack.flush()])


def gigabyte() -> bytes:
    """2 kB that unpack to 1 GB: takes 2 GB of memory when nothing stops it."""
    return raw(one_page(zlib.compress(bomb(1024), 9), packed=b"/Filter[/FlateDecode/FlateDecode]"))


def nested() -> bytes:
    """Forms that draw forms, nine deep, ten each: takes 12 GB when nothing stops it."""
    objects = one_page(b"/X0 Do", more=b"/XObject<</X0 6 0 R>>")
    for i in range(9):
        inside = (b"/X%d Do " % (i + 1)) * 10 if i < 8 else TEXT
        objects.append(stream(b"/Type/XObject/Subtype/Form/BBox[0 0 612 792]/Resources<</Font<</F 5 0 R>>/XObject<</X%d %d 0 R>>>>" % (i + 1, 7 + i), inside))
    return raw(objects)


def many_letters(times: int) -> bytes:
    """Ten letters on one page, so many times."""
    return raw(one_page(zlib.compress(b"BT /F 1 Tf 1 0 0 1 10 700 Tm " + b"(abcdefghij) Tj " * times + b"ET", 9), packed=b"/Filter/FlateDecode"))


def good(content: bytes = TEXT, **how) -> bytes:
    return raw(one_page(content, **how))
