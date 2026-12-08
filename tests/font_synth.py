"""フォントの判定を試す、作り物の PDF を直接書く（PyMuPDF では決められない、フォント名・FontDescriptor の Flags・
Widths・Type3・Type0（Identity-H）・ToUnicode を自由に決める）。本文は単語の一覧から作る英文。
"""

from __future__ import annotations

import random
import zlib
from dataclasses import dataclass, field

_WORD_LIST = (
    "the of and to in we that is for this with on are as by be our model data from results method which can "
    "these an at it each two not also using between more than field energy measurement analysis approach "
    "observed shows when system values sample function signal large small paper section present large time "
    "where both under higher lower used given first second figure table effect structure process distribution "
    "temperature pressure surface layer obtained compared previous study shown however therefore although "
    "important estimate parameter experimental theoretical simulation approximately consistent different"
)
WORDS = _WORD_LIST.split()


def prose(rng: random.Random, n_words: int) -> str:
    out, cap = [], True
    for i in range(n_words):
        w = rng.choice(WORDS)
        out.append(w.capitalize() if cap else w)
        cap = False
        if i % 11 == 10 and i < n_words - 1:
            out[-1] += "."
            cap = True
    return " ".join(out) + "."


# ---- フォント ---------------------------------------------------------------------


@dataclass
class Font:
    name: bytes  # BaseFont（生のバイト。PDF の名前として #xx でエスケープする）
    kind: str = "Type1"  # Type1 / TrueType / Type3 / Type0
    flags: int | None = 34  # FontDescriptor の Flags（None なら FontDescriptor を付けない）。34 = Serif|Nonsymbolic
    widths: str = "prop"  # prop（文字ごとに異なる）/ mono（すべて同じ）/ none（Widths を付けない）/ const500
    tounicode: bool = True
    italic_angle: int = 0
    type3_image: bool = False  # Type3 の字形を画像マスクで描く（pdfTeX のビットマップフォントに近い）
    codes: dict[str, int] = field(default_factory=dict)  # 文字 → コード（使った順に割り当てる）

    def code(self, ch: str) -> int:
        if ch not in self.codes:
            self.codes[ch] = len(self.codes) + (1 if self.kind == "Type0" else 33)
            if self.kind != "Type0" and self.codes[ch] > 255:
                raise ValueError("too many distinct chars for a simple font")
        return self.codes[ch]

    def width(self, ch: str) -> int:
        if self.widths == "none" and self.kind == "Type0":
            return 1000
        if self.widths in ("mono", "none"):
            return 600
        if self.widths == "const500":
            return 500
        if ch in "iljt.,;:'!|":
            return 280
        if ch in "mwMW":
            return 830
        if ch.isupper():
            return 680
        if ch == " ":
            return 250
        return 500 + (ord(ch) * 37) % 90


def pdf_name(raw: bytes) -> bytes:
    out = b"/"
    for c in raw:
        if 0x21 <= c <= 0x7E and chr(c) not in "#()<>[]{}/%":
            out += bytes([c])
        else:
            out += b"#%02X" % c
    return out


# ---- 文書 -------------------------------------------------------------------------

Run = tuple[str, str]  # (フォントのキー, 文字列)


@dataclass
class Para:
    runs: list[Run]
    size: float = 10.0
    center: bool = False


class Writer:
    def __init__(self) -> None:
        self.objs: list[bytes] = []

    def add(self, body: bytes) -> int:
        self.objs.append(body)
        return len(self.objs)

    def reserve(self) -> int:
        return self.add(b"")

    def set(self, num: int, body: bytes) -> None:
        self.objs[num - 1] = body

    def stream(self, data: bytes, extra: bytes = b"") -> int:
        z = zlib.compress(data)
        return self.add(b"<< /Length %d /Filter /FlateDecode %s >>\nstream\n" % (len(z), extra) + z + b"\nendstream")

    def bytes(self, root: int) -> bytes:
        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offs = []
        for i, o in enumerate(self.objs, 1):
            offs.append(len(out))
            out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
        x = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(self.objs) + 1)
        for off in offs:
            out += b"%010d 00000 n \n" % off
        out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(self.objs) + 1, root, x)
        return bytes(out)


def _tounicode(font: Font) -> bytes:
    two = font.kind == "Type0"
    lines = [b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Adv def",
             b"1 begincodespacerange <%s> <%s> endcodespacerange" % ((b"0000", b"FFFF") if two else (b"00", b"FF"))]
    items = list(font.codes.items())
    for i in range(0, len(items), 100):
        chunk = items[i : i + 100]
        lines.append(b"%d beginbfchar" % len(chunk))
        for ch, code in chunk:
            u = ch.encode("utf-16-be").hex().upper().encode()
            lines.append(b"<%s> <%s>" % ((b"%04X" if two else b"%02X") % code, u))
        lines.append(b"endbfchar")
    lines.append(b"endcmap CMapName currentdict /CMap defineresource pop end end")
    return b"\n".join(lines)


def _font_obj(w: Writer, font: Font) -> int:
    codes = sorted(font.codes.items(), key=lambda kv: kv[1])
    tu = b""
    if font.tounicode:
        tu = b"/ToUnicode %d 0 R" % w.stream(_tounicode(font))
    name = pdf_name(font.name)
    desc = b""
    if font.flags is not None:
        d = w.add(
            b"<< /Type /FontDescriptor /FontName %s /Flags %d /FontBBox [-100 -250 1000 900] /ItalicAngle %d "
            b"/Ascent 900 /Descent -250 /CapHeight 700 /StemV 80 >>" % (name, font.flags, font.italic_angle)
        )
        desc = b"/FontDescriptor %d 0 R" % d
    if font.kind == "Type0":
        # widths="none" なら /W を付けず、すべての字が /DW（既定 1000）の送り幅になる
        wids = b"" if font.widths == "none" else b"/W [%s]" % b" ".join(b"%d [%d]" % (c, font.width(ch)) for ch, c in codes)
        cid = w.add(
            b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont %s /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
            b"/Supplement 0 >> %s %s /CIDToGIDMap /Identity >>" % (name, desc, wids)
        )
        return w.add(
            b"<< /Type /Font /Subtype /Type0 /BaseFont %s /Encoding /Identity-H /DescendantFonts [%d 0 R] %s >>"
            % (name, cid, tu)
        )
    first, last = 32, max([c for _, c in codes] + [33])
    by_code = {c: ch for ch, c in codes}
    widths = b""
    if font.widths != "none":
        widths = b"/FirstChar %d /LastChar %d /Widths [%s]" % (
            first, last, b" ".join(b"%d" % font.width(by_code.get(c, " ")) for c in range(first, last + 1))
        )
    if font.kind == "Type3":
        procs, diffs = [], []
        for ch, c in codes:
            wd = font.width(ch)
            if font.type3_image:
                g = w.stream(b"%d 0 0 0 %d 700 d1 q %d 0 0 700 50 0 cm BI /IM true /W 8 /H 8 /BPC 1 ID "
                             % (wd, wd, max(wd - 100, 50)) + bytes([0x81, 0x42, 0x24, 0x18, 0x18, 0x24, 0x42, 0x81])
                             + b" EI Q")
            else:
                g = w.stream(b"%d 0 d0 50 0 %d 600 re f" % (wd, max(wd - 100, 50)))
            procs.append(b"/g%d %d 0 R" % (c, g))
            diffs.append(b"%d /g%d" % (c, c))
        return w.add(
            b"<< /Type /Font /Subtype /Type3 /Name %s /FontBBox [0 0 1000 1000] /FontMatrix [0.001 0 0 0.001 0 0] "
            b"/CharProcs << %s >> /Encoding << /Type /Encoding /Differences [%s] >> %s %s %s /Resources << >> >>"
            % (name, b" ".join(procs), b" ".join(diffs), widths, desc, tu)
        )
    return w.add(b"<< /Type /Font /Subtype /%s /BaseFont %s %s %s %s >>" % (font.kind.encode(), name, widths, desc, tu))


def build_pdf(fonts: dict[str, Font], pages: list[list[Para]]) -> bytes:
    w = Writer()
    page_streams = []
    for paras in pages:
        ops = [b"BT"]
        y = 740.0
        for para in paras:
            # 語に分けて折り返す（フォントの切り替えは語の途中でもよい）
            tokens: list[tuple[str, str]] = []
            for key, text in para.runs:
                parts = text.split(" ")
                for i, p in enumerate(parts):
                    if p:
                        tokens.append((key, p))
                    if i < len(parts) - 1:
                        tokens.append((key, " "))
            lines: list[list[tuple[str, str]]] = [[]]
            x = 0.0
            for key, tok in tokens:
                tw = sum(fonts[key].width(c) for c in tok) * para.size / 1000
                if tok != " " and x + tw > 468 and lines[-1]:
                    lines.append([])
                    x = 0.0
                if tok == " " and not lines[-1]:
                    continue
                lines[-1].append((key, tok))
                x += tw
            for line in lines:
                lw = sum(fonts[k].width(c) for k, t in line for c in t) * para.size / 1000
                x0 = 72 + ((468 - lw) / 2 if para.center else 0)
                ops.append(b"1 0 0 1 %.2f %.2f Tm" % (x0, y))
                cur = None
                for key, tok in line:
                    if key != cur:
                        ops.append(b"/%s %.1f Tf" % (key.encode(), para.size))
                        cur = key
                    f = fonts[key]
                    fmt = "%04X" if f.kind == "Type0" else "%02X"
                    ops.append(b"<%s> Tj" % "".join(fmt % f.code(c) for c in tok).encode())
                y -= para.size * 1.25
            y -= para.size * 0.9
            if y < 60:
                raise ValueError("page overflow")
        ops.append(b"ET")
        page_streams.append(b"\n".join(ops))
    font_refs = {k: _font_obj(w, f) for k, f in fonts.items()}
    res = b"<< /Font << %s >> >>" % b" ".join(b"/%s %d 0 R" % (k.encode(), n) for k, n in font_refs.items())
    pages_num = w.reserve()
    kids = []
    for s in page_streams:
        c = w.stream(s)
        kids.append(w.add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Resources %s /Contents %d 0 R >>"
                          % (pages_num, res, c)))
    w.set(pages_num, b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids)))
    root = w.add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_num)
    return w.bytes(root)
