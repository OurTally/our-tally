"""Made-up forms: what is on the paper, and a PDF or JPEG of it drawn at run time. Nothing here is a real person or place."""
import hashlib
import random
from dataclasses import dataclass, field

import cv2
import pypdfium2

COUNTY, CONSTITUENCY, WARD = "901", "902", "9003"
COUNTS = ("registered", "rejected", "objected", "disputed", "valid")
CENTRE = "Mfano Primary School"
NAMES = ["Amber Falcon", "Bruno Kettle", "Cedar Winslow", "Dahlia Quartz", "Ember Junction", "Fergus Lantern", "Ginger Voyage",
         "Hazel Umbrella", "Indigo Marble", "Jasper Yonder", "Kelvin Orchard", "Lavender Pike", "Maple Drizzle",
         "Nectar Bishop", "Opal Hexagon", "Pepper Zephyr"]


@dataclass
class Paper:
    """One file. `cells` is the text in each box, exactly as a careful person would type it; "" is an empty box."""

    code: str  # the station's 15 digits, or "" for the ward form
    cells: dict[str, str]
    rows: list[tuple[str, dict[str, str]]] = field(default_factory=list)  # the ward form's stations, then ("total", …)
    media_type: str = "application/pdf"
    data: bytes = b""
    sha: str = ""

    def finish(self, data: bytes) -> "Paper":
        self.data, self.sha = data, hashlib.sha256(data).hexdigest()
        return self

    @property
    def url(self) -> str:
        c = self.code or f"{COUNTY}{CONSTITUENCY}{WARD}00000"
        kind, ending = ("A" if self.code else "B"), ("PDF" if self.media_type == "application/pdf" else "JPG")
        name = f"F36{kind}-{c[:3]}-{c[3:6]}-{c[6:10]}-{c[10:13]}-{c[13:]}.{ending}"
        return f"https://forms.iebc.or.ke/result_forms/live/made-up/3/{kind}/{name}"


def number(text: str) -> int | None:
    return int(text) if text.isdigit() else None


def station_code(n: int) -> str:
    """Station n, counted from 0: three streams in each centre."""
    return f"{COUNTY}{CONSTITUENCY}{WARD}{n // 3 + 1:03}{n % 3 + 1:02}"


def cells(rng: random.Random, candidates: int, registered: int) -> dict[str, str]:
    """Numbers that add up. Some are written with leading zeros, as on real forms."""
    votes = [rng.choice((0, rng.randint(1, 9), rng.randint(10, 30))) for _ in range(candidates)]
    total = sum(votes)
    out = {f"candidate_{i}": rng.choice((f"{v}", f"{v:03}")) for i, v in enumerate(votes, 1)}
    return out | {"total": f"{total}", "registered": f"{registered}", "rejected": f"{rng.randint(0, 9)}",
                  "objected": "0", "disputed": "0", "valid": f"{total}"}


# Drawing ----------------------------------------------------------------------------------------------------
def _text(x: float, y: float, size: float, text: str, bold: bool = False) -> str:
    return f"BT /{'B' if bold else 'R'} {size} Tf {x} {y} Td ({text}) Tj ET"


def _line(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"{x0} {y0} m {x1} {y1} l S"


def _pdf(width: int, height: int, marks: list[str]) -> bytes:
    """The smallest PDF that holds one page of text and lines."""
    body = "\n".join(marks).encode()
    fonts = "/R 4 0 R /B 5 0 R"
    parts = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
             f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] /Contents 6 0 R /Resources << /Font << {fonts} >> >> >>".encode(),
             b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
             b"<< /Length %d >>\nstream\n%s\nendstream" % (len(body), body)]
    out, places = b"%PDF-1.4\n", []
    for n, part in enumerate(parts, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, part)
    table = b"".join(b"%010d 00000 n \n" % p for p in places)
    return out + b"xref\n0 7\n0000000000 65535 f \n%strailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (table, len(out))


def _table(marks: list[str], top: float, step: float, right: float, rows: list[tuple[str, str]]) -> None:
    """Upright lines only: with a full grid, OCR reads our small synthetic tables as a drawing."""
    for n, (label, written) in enumerate(rows):
        y = top - step * (n + 1)
        marks += [_text(48, y + step * 0.32, 10, label), _text(330, y + step * 0.25, 15, written, True)]
    marks += [_line(x, top, x, top - step * len(rows)) for x in (40, 310, right)]


def station_form(paper: Paper, as_jpeg: bool = False) -> Paper:
    names = NAMES[: sum(f.startswith("candidate_") for f in paper.cells)]
    marks = [_text(150, 800, 13, "MADE-UP FORM FOR TESTS - FORM 36A", True), _text(48, 776, 10, f"Polling station {CENTRE}"),
             _text(330, 776, 10, "Code"), _text(362, 776, 10, paper.code), _text(48, 758, 10, "Declaration of results")]
    votes = [(f"{n}. {name}", paper.cells[f"candidate_{n}"]) for n, name in enumerate(names, 1)]
    _table(marks, 740, 24, 420, [*votes, ("Total", paper.cells["total"])])
    labels = ("1. Registered voters", "2. Rejected ballot papers", "3. Rejection objected to", "4. Disputed votes", "5. Valid votes cast")
    _table(marks, 700 - 24 * (len(names) + 1), 22, 420, [(a, paper.cells[f]) for a, f in zip(labels, COUNTS, strict=True)])
    data = _pdf(595, 842, marks)
    if as_jpeg:
        page = pypdfium2.PdfDocument(data)[0].render(scale=2.2).to_numpy()
        data, paper.media_type = cv2.imencode(".jpg", page)[1].tobytes(), "image/jpeg"
    return paper.finish(data)


def small_photo(paper: Paper) -> Paper:
    """A photo too small for software to use, so people must read all of it."""
    picture = cv2.imdecode(cv2.imencode(".png", pypdfium2.PdfDocument(station_form(paper).data)[0].render(scale=0.5).to_numpy())[1], 1)
    paper.media_type = "image/jpeg"
    return paper.finish(cv2.imencode(".jpg", picture)[1].tobytes())


def ward_form(stations: list[Paper], changes: dict[tuple[str, str], str] | None = None) -> Paper:
    """The ward form: one printed row for each station form, "0" where a box was empty, and column totals that add up."""
    fields = [f for f in stations[0].cells if f not in ("total", "objected", "disputed")]
    rows = [(p.code, {f: str(number(p.cells[f]) or 0) for f in fields}) for p in sorted(stations, key=lambda p: p.code)]
    for (code, name), text in (changes or {}).items():
        dict(rows)[code][name] = text
    for _, row in rows:
        row["valid"] = str(sum(int(v) for f, v in row.items() if f.startswith("candidate_")))
    rows.append(("total", {f: str(sum(int(row[f]) for _, row in rows)) for f in fields}))
    marks = [_text(300, 560, 13, "MADE-UP FORM FOR TESTS - FORM 36B", True)]
    for n, (code, row) in enumerate([("Code", {f: f.replace("candidate_", "C")[:5] for f in fields}), *rows]):
        y = 530 - n * 13
        marks.append(_text(30, y, 8, code))
        marks += [_text(125 + 36 * k, y, 8, row[f]) for k, f in enumerate(fields)]
    return Paper("", {}, rows).finish(_pdf(842, 595, marks))
