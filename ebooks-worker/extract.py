"""Find the rows about each student in a grades or schedule file.

TAs upload the same kind of table in many shapes: PDFs printed from Excel, .xlsx files and
Google Sheets. Instead of one parser per TA, every file becomes a list of table rows, and
any row holding a student code (93xxxxxxx) is kept with the column headers above it:

    {"code": "931230306", "cells": [["ID", "931230306"], ["Score[20]", "17.33"]]}
"""
import csv
import io
import re
import unicodedata

CODE = re.compile(r"(?<!\d)(9\d{8})(?!\d)")
MAX_CELL = 120  # characters kept per cell
MAX_COLUMNS = 15

GRADE_WORDS = re.compile(r"grade|mark|score|result|درج|نتيج", re.I)
SCHEDULE_WORDS = re.compile(
    r"schedule|time\s*table|timetable|time|day|date|room|lab|hall|batch|round|proctor|"
    r"موعد|مواعيد|ميعاد|جدول|القاعة|المعمل|اليوم|التوقيت",
    re.I,
)


def clean(value):
    """A cell as short, single-line text. 931230306.0 from Excel becomes 931230306."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = " ".join(str(value).translate(dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))).split())
    return text[:MAX_CELL]


def find_code(row):
    for cell in row:
        match = CODE.search(cell)
        if match:
            return match.group(1)
    return None


HEADER_WORDS = re.compile(
    r"#|\b(name|code|id|group|section|time|day|date|room|lab|hall|ta|proctor|batch|round|grade|score|"
    r"marks?|midterm|final|quiz|total|bonus|team|leader|member|start|end|"
    r"اسم|الاسم|كود|الكود|مجموعة|المجموعة|سكشن|جروب|موعد|ميعاد|اليوم|التاريخ|القاعة|المعمل|المعيد|درجة|الدرجة|مسلسل)\b",
    re.I,
)


def is_header(row):
    """Column titles: no student code, at least two text cells, one of them a usual title word.

    The title-word check stops a data row whose code didn't come out (a split PDF line) from
    being taken as the header and shifting every column after it.
    """
    filled = [c for c in row if c]
    return (
        len(filled) >= 2
        and not find_code(row)
        and sum(not c.replace(".", "").isdigit() for c in filled) >= 2
        and any(HEADER_WORDS.search(c) for c in filled)
    )


def records_from_rows(rows):
    """Rows of cells -> one record per student code in a row.

    The header is the last header-looking row seen before the data row, so a table that
    repeats its titles on every printed page keeps working. A row naming several students
    (a team registration) gives each of them the record. Exact repeats are dropped.
    """
    records, header, seen = [], [], set()
    for raw in rows:
        row = [clean(c) for c in raw][:MAX_COLUMNS]
        if not any(row):
            continue
        codes = list(dict.fromkeys(m for cell in row for m in CODE.findall(cell)))
        if not codes:
            if is_header(row):
                header = row
            continue
        cells = []
        for i, value in enumerate(row):
            if not value:
                continue
            title = header[i] if i < len(header) and header[i] else f"Column {i + 1}"
            cells.append([title, value])
        for code in codes:
            fingerprint = (code, tuple(map(tuple, cells)))
            if fingerprint not in seen:
                seen.add(fingerprint)
                records.append({"code": code, "cells": cells})
    return best_per_code(records)


def best_per_code(records):
    """One record per student per file: the one with the most filled cells.

    A badly printed PDF can split or blur a row into several near-copies; the fullest copy is
    the real row. Order of first appearance is kept.
    """
    best = {}
    for record in records:
        kept = best.get(record["code"])
        if kept is None or len(record["cells"]) > len(kept["cells"]):
            best[record["code"]] = record
    return list(best.values())


def rows_from_xlsx(data):
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    for sheet in book.worksheets:
        for row in sheet.iter_rows(values_only=True):
            yield list(row)


def rows_from_csv(data):
    text = data.decode("utf-8-sig", errors="replace")
    yield from csv.reader(io.StringIO(text))


ARABIC = re.compile(r"[\u0600-\u06FF]")
# Frequent words in names and timetables, used to tell normal from reversed Arabic.
COMMON_WORDS = {
    "محمد", "احمد", "أحمد", "محمود", "مصطفى", "ابراهيم", "إبراهيم", "علي", "على", "حسن", "حسين",
    "سيد", "السيد", "عبد", "عمر", "يوسف", "خالد", "مريم", "فاطمة", "سارة", "منة", "نور", "اسلام",
    "الله", "عبدالله", "كريم", "ياسر", "طارق", "هشام", "عادل", "اشرف", "جمال", "سعيد", "اسماعيل",
    "السبت", "الأحد", "الاحد", "الاثنين", "الثلاثاء", "الأربعاء", "الاربعاء", "الخميس",
    "ايمان", "إيمان", "تقى", "تقي", "رقية", "زياد", "اميرة", "ربا", "مهندس", "دكتور",
}


def fix_arabic(text):
    """Undo the reversed (visual-order) Arabic that some PDFs give back, e.g. "ءاثلاثلا".

    Reversed words end in "لا" instead of starting with "ال"; when they win, the word
    order and the letters of each Arabic word are flipped back. Latin text and numbers keep
    their order. Typed-in Arabic (Excel, Sheets) is never touched.
    """
    text = unicodedata.normalize("NFKC", text)  # presentation forms -> normal letters
    if not ARABIC.search(text):
        return text
    words = text.split()
    reversed_score = (
        sum(w.endswith("لا") or w[::-1] in COMMON_WORDS for w in words)
        - sum(w.startswith("ال") or w in COMMON_WORDS for w in words)
    )
    if reversed_score <= 0:
        return text
    return " ".join(w[::-1] if ARABIC.search(w) else w for w in reversed(words))


PDF_TIME_LIMIT = 90  # seconds per file; an odd PDF is cut short instead of hanging the run


def group_lines(words, tolerance=3):
    """Words whose tops are within `tolerance` points of each other form one line."""
    lines, current, last_top = [], [], None
    for word in sorted(words, key=lambda w: w["top"]):
        if last_top is not None and word["top"] - last_top > tolerance:
            lines.append(current)
            current = []
        current.append(word)
        last_top = word["top"]
    if current:
        lines.append(current)
    return lines


def fix_arabic_rows(rows):
    """PDFs give Arabic in visual (reversed) order, usually for the whole file. Decide once per
    file from every Arabic word in it, then flip all cells, so short cells like "فسوى" are
    fixed too, not just long names."""
    words = [w for row in rows for cell in row if cell for w in str(cell).split() if ARABIC.search(w)]
    backwards = sum(w.endswith("لا") or w[::-1] in COMMON_WORDS for w in words)
    forwards = sum(w.startswith("ال") or w in COMMON_WORDS for w in words)
    if backwards <= forwards:
        return rows
    flip = lambda text: " ".join(w[::-1] if ARABIC.search(w) else w for w in reversed(text.split()))
    return [[flip(str(c)) if c and ARABIC.search(str(c)) else c for c in row] for row in rows]


MARK_LINE = re.compile(r"^(?:out of|from|/)\s*\d+(?:\.\d+)?$", re.I)


def pdf_header(lines, index):
    """Merge adjacent split headings when a numeric-limit line confirms the extra columns.

    The code/name line anchors the header. The previous line may contain the
    grade column names and the next line their limits. Do not use page titles.
    """
    base = lines[index]
    if index == 0 or index + 1 >= len(lines):
        return base
    prev, after = lines[index - 1], lines[index + 1]
    if not after or not all(MARK_LINE.fullmatch(clean(w["text"])) for w in after):
        return base
    if min(w["top"] for w in after) - min(w["top"] for w in prev) > 45:
        return base
    def center(w):
        return (w["x0"] + w["x1"]) / 2
    extra = []
    for suffix in after:
        name = min(prev, key=lambda w: abs(center(w) - center(suffix)))
        if abs(center(name) - center(suffix)) > 12 or any(abs(center(w) - center(suffix)) < 16 for w in base):
            return base
        extra.append({**name, "text": clean(name["text"]) + " " + clean(suffix["text"])})
    if len({center(w) for w in extra}) != len(after):
        return base
    return sorted([*base, *extra], key=lambda w: w["x0"])


def rows_from_pdf(data):
    """Table rows from a PDF, read from word positions (fast even for 2 MB timetables).

    pdfplumber's extract_tables() can take minutes on a big Excel printout, so each page is
    read as words instead: words on the same line form a row, and in a row with a student
    code each word goes under the header column nearest to it. Empty cells then stay empty
    instead of shifting the next values one column left.
    """
    import time

    import pdfplumber

    started = time.monotonic()
    header_centers, found_code = [], False
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for number, page in enumerate(pdf.pages[:60], 1):
            if time.monotonic() - started > PDF_TIME_LIMIT:
                print(f"    ! stopped after {number - 1} pages (time limit)")
                return
            if number > 3 and not found_code:
                return  # slides, chapters and books: no student code in the first pages
            # keep_blank_chars keeps "Quiz Time" or "02:00 PM" as one cell; cells are split
            # where the gap between letters is wider than a space.
            # Some PDFs draw each letter several times (fake bold): keep one copy.
            page = page.dedupe_chars()
            words = page.extract_words(keep_blank_chars=True, x_tolerance=1.5, use_text_flow=False)
            lines = [sorted(line, key=lambda w: w["x0"]) for line in group_lines(words)]
            for index, line in enumerate(lines):
                line.sort(key=lambda w: w["x0"])
                texts = [unicodedata.normalize("NFKC", w["text"].strip()) for w in line]
                has_code = find_code(texts) is not None
                found_code = found_code or has_code
                if not has_code or not header_centers:
                    if is_header(texts):
                        line = pdf_header(lines, index)
                        texts = [clean(unicodedata.normalize("NFKC", w["text"])) for w in line]
                        # A bonus note in the document defines the assignment total as bonus.
                        # Week columns are its breakdown, not additional grades.
                        note = " ".join(clean(w["text"]) for l in lines[:index] for w in l)
                        if re.search(r"assignments?\s+bonus\s+out of", note, re.I):
                            texts = [re.sub(r"^Assignments?\s+(out of)", r"Assignments Bonus \1", t, flags=re.I)
                                     for t in texts]
                        header_centers = [(w["x0"] + w["x1"]) / 2 for w in line]
                    yield texts
                    continue
                row = [""] * len(header_centers)
                for word, text in zip(line, texts):
                    center = (word["x0"] + word["x1"]) / 2
                    column = min(range(len(header_centers)), key=lambda i: abs(header_centers[i] - center))
                    row[column] = f"{row[column]} {text}".strip()
                yield row


def file_type(data, content_type, name):
    name, content_type = name.lower(), (content_type or "").lower()
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:2] == b"PK" and (name.endswith((".xlsx", ".xlsm")) or "spreadsheet" in content_type
                              or "excel" in content_type or "gsheet" in name):
        return "xlsx"
    if name.endswith(".csv") or "text/csv" in content_type:
        return "csv"
    return None


def extract_records(data, content_type="", name=""):
    """All student records in a file. Unknown or broken files give an empty list."""
    kind = file_type(data, content_type, name)
    readers = {"pdf": rows_from_pdf, "xlsx": rows_from_xlsx, "csv": rows_from_csv}
    if kind is None:
        return []
    try:
        rows = list(readers[kind](data))
        if kind == "pdf":
            rows = fix_arabic_rows(rows)
        return records_from_rows(rows)
    except Exception as error:  # a damaged upload must not stop the whole run
        print(f"  ! could not read {name}: {error}")
        return []


def classify(title, records):
    """"grades", "schedule" or "list": decides where the file shows on the student's page."""
    headers = " ".join(h for r in records[:5] for h, _ in r["cells"])
    grade_headers = re.compile(r"\(\d+\)|\[\d+\]|grade|score|mark|midterm|final|درج", re.I)
    if re.search(r"regist|team|تسجيل|فريق", title, re.I):
        return "list"
    if GRADE_WORDS.search(title):
        return "grades"
    if SCHEDULE_WORDS.search(title):
        return "schedule"
    if grade_headers.search(headers):
        return "grades"
    if SCHEDULE_WORDS.search(headers):
        return "schedule"
    return "list"


def worth_reading(key, url):
    """Skip files that never hold student tables (slides, code, videos, archives...)."""
    if not key.startswith("storage:"):
        return True  # Google Sheets and Drive files: download and look
    return url.lower().rsplit(".", 1)[-1] in {"pdf", "xlsx", "xlsm", "csv"}
