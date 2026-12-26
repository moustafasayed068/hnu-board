"""Turns the raw e-books rows into what My Board shows: who the student is, their week,
what's coming up, their quiz slots and their grades.

Kept apart from the views (board/me.py) so each step can be tested on its own.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from .grade_rules import FILE_RULES
from .models import ClassSlot, Course, EbookFile, ExamSlot, Post, StudentRecord

UPCOMING_DAYS = 45
FRESH_UNDATED_DAYS = 7  # a schedule we can't date stays up front this long after it appears

# Columns that repeat what the page already says (name, code, group...) are not shown.
NOISE_HEADER = re.compile(
    r"(student\s*)?(name|code|id|no\.?|#|serial|group|section|grp|sec)|م|مسلسل|الاسم|اسم الطالب|"
    r"الكود|كود الطالب|المجموعة|مجموعة|جروب|السكشن|سكشن|column \d+",
    re.I,
)
GROUP_HEADER = re.compile(r"group|grp|المجموعة|مجموعة|جروب", re.I)
SECTION_HEADER = re.compile(r"section|sec|السكشن|سكشن", re.I)
SCORE_HEADER = re.compile(r"grade|score|mark|midterm|final|quiz|total|درج|مجموع|ميدترم", re.I)
OUT_OF = re.compile(r"[\(\[]\s*(\d+(?:\.\d+)?)\s*[\)\]]|(?:out of|from|/)\s*(\d+(?:\.\d+)?)", re.I)
NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
DATE = re.compile(r"\b(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(20\d{2})\b")
TIME = re.compile(r"\b(\d{1,2}):(\d{2})\s*(AM|PM|ص|م)?", re.I)

DAY_NAMES = {
    "Sat": ("saturday", "sat", "السبت"),
    "Sun": ("sunday", "sun", "الأحد", "الاحد"),
    "Mon": ("monday", "mon", "الاثنين", "الإثنين"),
    "Tue": ("tuesday", "tue", "الثلاثاء", "الثلاثا"),
    "Wed": ("wednesday", "wed", "الأربعاء", "الاربعاء", "الاربع"),
    "Thu": ("thursday", "thu", "الخميس"),
    "Fri": ("friday", "fri", "الجمعة"),
}
DAY_LOOKUP = {name: short for short, names in DAY_NAMES.items() for name in names}
ARABIC = re.compile(r"[؀-ۿ]")
COMMON_WORDS = {
    "محمد", "احمد", "أحمد", "محمود", "مصطفى", "ابراهيم", "إبراهيم", "علي", "على", "حسن", "حسين",
    "سيد", "السيد", "عبد", "عمر", "يوسف", "خالد", "مريم", "فاطمة", "سارة", "منة", "نور", "اسلام",
    "الله", "عبدالله", "كريم", "ياسر", "طارق", "هشام", "عادل", "اشرف", "جمال", "سعيد", "اسماعيل",
    "ايمان", "إيمان", "تقى", "تقي", "رقية", "زياد", "اميرة", "ربا",
} | {name for names in DAY_NAMES.values() for name in names if ARABIC.search(name)}


# ---------- cleaning one row ----------

def arabic_is_reversed(texts):
    """True when the Arabic in these cells reads backwards (PDF visual order), e.g. "دمحم"."""
    words = [w for text in texts for w in text.split() if ARABIC.search(w)]
    backwards = sum(w.endswith("لا") or w[::-1] in COMMON_WORDS for w in words)
    forwards = sum(w.startswith("ال") or w in COMMON_WORDS for w in words)
    return backwards > forwards


def unreverse(text):
    if not ARABIC.search(text):
        return text  # Latin text and numbers are never stored backwards
    return " ".join(w[::-1] if ARABIC.search(w) else w for w in reversed(text.split()))


def fold_arabic(word):
    """One spelling for matching: no marks, tatweel or diacritics; أ/إ/آ -> ا, ة -> ه, ى -> ي, no final ء."""
    word = re.sub(r"[\u064b-\u065f\u0640\u200b-\u200f\u202a-\u202e]", "", word.lower())
    word = word.translate(str.maketrans("أإآةى", "اااهي"))
    return word.rstrip("ء") or word


FOLDED_DAYS = {fold_arabic(name): short for name, short in DAY_LOOKUP.items()}


def normalize_day(text):
    """"monday", "الاثنين", "الثلاثاء", "Monday 2" -> "Mon"; anything else unchanged."""
    for word in text.split():
        for spelling in ligature_spellings(fold_arabic(word.strip(".,:-"))):
            if spelling in FOLDED_DAYS:
                return FOLDED_DAYS[spelling]
    return text


def ligature_spellings(word):
    """The word, plus each "ال" swapped back to "لا": a lam-alef ligature expanded before the PDF's
    reversed Arabic was flipped comes out backwards ("الثالثاء" for "الثلاثاء")."""
    yield word
    for found in re.finditer("ال", word):
        yield word[:found.start()] + "لا" + word[found.end():]


def mapped_header(file, header):
    mapping = FILE_RULES.get(file.key, {}).get("headers", {})
    return mapping.get(header.strip(), header)


def clean_cells(record):
    """[(header, value)] of a record without noise columns, Arabic the right way round."""
    nfkc = lambda text: unicodedata.normalize("NFKC", text)  # noqa: E731
    pairs = [(nfkc(h), nfkc(v)) for h, v in record.effective_cells]
    if arabic_is_reversed([v for _, v in pairs] + [h for h, _ in pairs]):
        # Flip before NFKC: a lam-alef ligature (ﻻ) is one letter in visual order; expanded first,
        # it would come out backwards ("الثلاثاء" read as "الثالثاء").
        pairs = [(nfkc(unreverse(h)), nfkc(unreverse(v))) for h, v in record.effective_cells]
    shown = []
    for header, value in pairs:
        if value == record.student_code:
            continue
        if record.file_id and record.file.kind == EbookFile.Kind.GRADES:
            header = mapped_header(record.file, header)
        if not header or NOISE_HEADER.fullmatch(header.strip()):
            continue
        if re.search(r"day|اليوم", header, re.I) or normalize_day(value) != value:
            value = normalize_day(value)
        shown.append((header, value))
    return shown


# ---------- who the student is ----------

def student_profile(code):
    """Level, program, group and section, guessed from the files the code appears in."""
    records = list(
        StudentRecord.objects.filter(student_code=code, file__is_hidden=False)
        .select_related("file__subject__level", "file__subject__program", "file__subject__course")
    )
    places, groups, sections = Counter(), Counter(), Counter()
    for record in records:
        subject = record.file.subject
        if subject.level_id and subject.program_id:
            places[(subject.level, subject.program)] += 1
        for header, value in record.cells:
            value = value.strip()
            if not value.isdigit() or len(value) > 2 or "time" in header.lower():
                continue
            if GROUP_HEADER.search(header):
                groups[int(value)] += 1
            elif SECTION_HEADER.search(header):
                sections[int(value)] += 1
    level, program = places.most_common(1)[0][0] if places else (None, None)
    return {
        "records": records,
        "level": level,
        "program": program,
        "group": groups.most_common(1)[0][0] if groups else None,
        "section": sections.most_common(1)[0][0] if sections else None,
    }


# ---------- the week ----------

def course_names():
    return dict(Course.objects.values_list("code", "name"))


def short_names(profile):
    """Course code -> short label from the loaded timetable, falling back to the course name."""
    names = course_names()
    if profile["level"] and profile["program"]:
        names.update({code: label for code, label in ClassSlot.objects.filter(
            level=profile["level"], program=profile["program"]).exclude(label="")
            .values_list("course_code", "label")})
    return names


def week_start(today):
    """The Saturday that starts the teaching week shown. On Friday, the next week is shown."""
    since_saturday = (today.weekday() + 2) % 7  # Python Monday=0 -> Saturday=0
    if since_saturday == 6:  # Friday: the week is over
        return today + timedelta(days=1)
    return today - timedelta(days=since_saturday)


def weekly_grid(profile, events):
    """This week as rows of class times x columns of dated days.

    Lectures and sections come from the timetable (repeating every week); quizzes, exams and
    deadlines of this week are placed in the row of their time, or in the "Due" row on top
    when they have no time or fall outside class hours.
    """
    today = timezone.localdate()
    start = week_start(today)
    dates = [start + timedelta(days=i) for i in range(6)]  # Saturday..Thursday
    names = short_names(profile)

    slots = []
    if profile["level"] and profile["program"] and profile["group"]:
        slots = [s for s in ClassSlot.objects.filter(
            level=profile["level"], program=profile["program"], group=profile["group"])
            if s.section is None or s.section == profile["section"]]
    for slot in slots:
        slot.course_name = slot.label or names.get(slot.course_code, slot.course_code)

    week_events = [e for e in events if start <= timezone.localtime(e["when"]).date() <= dates[-1]]
    if not slots and not week_events:
        return None

    times = sorted({(s.starts, s.ends) for s in slots})
    in_rows = {}
    for event in week_events:
        local = timezone.localtime(event["when"])
        row = next((t for t in times if not event["all_day"] and t[0] <= local.time() < t[1]), None)
        in_rows.setdefault((row, local.date()), []).append(event)

    shown = [d for d in dates if d.weekday() != 5 or any(e for (r, day), e in in_rows.items() if day == d)
             or any(s.day == 0 for s in slots)]  # Saturday only when something is on it

    def day_number(d):
        return (d.weekday() + 2) % 7

    rows = []
    due = [{"date": d, "events": in_rows.get((None, d), []), "slots": [], "today": d == today} for d in shown]
    if any(cell["events"] for cell in due):
        rows.append({"label": "Due", "cells": due, "is_due": True})
    for starts, ends in times:
        cells = []
        for d in shown:
            cells.append({
                "date": d, "today": d == today,
                "slots": [s for s in slots if s.day == day_number(d) and s.starts == starts],
                "events": in_rows.get(((starts, ends), d), []),
            })
        rows.append({"label": f"{label_time(starts)}–{label_time(ends)}", "cells": cells})

    by_day = []  # the same week as one list per day, for phones; today first, past days last
    for index, d in enumerate(shown):
        cells = [row["cells"][index] for row in rows]
        items = [{"event": e, "at": time(0) if e["all_day"] else timezone.localtime(e["when"]).time()}
                 for c in cells for e in c["events"]]
        items += [{"slot": s, "at": s.starts} for c in cells for s in c["slots"]]
        items.sort(key=lambda item: item["at"])  # one timeline: classes and quizzes in time order
        by_day.append({"date": d, "today": d == today, "past": d < today, "items": items})
    by_day.sort(key=lambda day: (day["past"], day["date"]))
    return {
        "days": [{"date": d, "today": d == today, "past": d < today} for d in shown],
        "rows": rows,
        "by_day": by_day,
    }


def label_time(value):
    hour = value.hour if value.hour <= 12 else value.hour - 12
    return f"{hour}" if value.minute == 0 else f"{hour}:{value.minute:02d}"


# ---------- one quiz row in fixed columns ----------

SLOT_COLUMNS = [
    # (column, header words); the first matching header wins, in this order.
    ("day", re.compile(r"\bday\b|اليوم|^يوم", re.I)),
    ("time", re.compile(r"time|الوقت|الساعة|ميعاد|موعد", re.I)),
    ("place", re.compile(r"lab|room|hall|place|location|venue|معمل|قاعة|مكان", re.I)),
    ("ta", re.compile(r"\bta\b|proctor|instructor|assistant|eng\b|معيد|مشرف|مراقب|المحاضر", re.I)),
    ("round", re.compile(r"round|batch|team\s*(no|number|#)|slot|wave|دفعة|دور|فريق|تيم", re.I)),
]
ROOM_VALUE = re.compile(r"^(lab\s*\d+|[A-Z]\d{1,2}|hall\s*\w+|\d{3})(?:\s|$)", re.I)
NOT_SLOT_HEADER = re.compile(r"section time|lecture time|leader|student|اسم الطالب", re.I)


def short_time(value):
    """"14:00 - 14:15" -> "2:00 PM", "02:00 PM" -> "2:00 PM", "10:20" -> "10:20 AM"."""
    found = TIME.search(value)
    if not found:
        return value
    hour, minute, half = int(found.group(1)), int(found.group(2)), (found.group(3) or "").lower()
    if half in ("pm", "م") and hour < 12:
        hour += 12
    elif not half and 1 <= hour < 8:
        hour += 12  # "2:00" on a timetable means 2 PM
    if hour >= 24 or minute >= 60:
        return value
    return f"{hour % 12 or 12}:{minute:02d} {'PM' if hour >= 12 else 'AM'}"


def slot_columns(record):
    """The row as fixed columns: day, time, place, TA, round/team. "" where the file has none.
    Header words decide first; then values that look like a day, a time or a room fill the gaps
    (some files have no usable header row)."""
    columns = dict.fromkeys(name for name, _ in SLOT_COLUMNS) | {"day": ""}
    for header, value in record.cells_shown:
        if not value or NOT_SLOT_HEADER.search(header):
            continue
        for name, words in SLOT_COLUMNS:
            if not columns[name] and words.search(header):
                columns[name] = value
                break
    for header, value in record.cells_shown:
        if not value or NOT_SLOT_HEADER.search(header):
            continue
        if not columns["day"] and normalize_day(value) in WEEKDAY_NUMBER:
            columns["day"] = value
        if not columns["time"] and TIME.search(value):
            columns["time"] = value
        if not columns["place"] and (room := ROOM_VALUE.search(value.strip())):
            columns["place"] = room.group(1)  # "C5 1:00 PM 1:15 PM" -> "C5"
    if columns["time"]:
        columns["time"] = short_time(columns["time"])
    if columns["day"]:
        columns["day"] = normalize_day(columns["day"])
    return {name: value or "" for name, value in columns.items()}


# ---------- coming up ----------

def parse_when(cells):
    """A datetime from a row that has a full date in it (and maybe a time), else None."""
    text = " ".join(v for _, v in cells)
    found = DATE.search(text)
    if not found:
        return None
    day, month, year = map(int, found.groups())
    try:
        when = date(year, month, day)
    except ValueError:
        return None
    clock = TIME.search(text)
    hour_minute = time(0, 0)
    if clock:
        hour, minute = int(clock.group(1)), int(clock.group(2))
        suffix = (clock.group(3) or "").lower()
        if suffix in ("pm", "م") and hour < 12:
            hour += 12
        if hour < 24 and minute < 60:
            hour_minute = time(hour, minute)
    return timezone.make_aware(datetime.combine(when, hour_minute))


ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
MONTHS = {
    "jan": 1, "january": 1, "يناير": 1, "feb": 2, "february": 2, "فبراير": 2, "mar": 3, "march": 3, "مارس": 3,
    "apr": 4, "april": 4, "ابريل": 4, "أبريل": 4, "may": 5, "مايو": 5, "jun": 6, "june": 6, "يونيو": 6,
    "jul": 7, "july": 7, "يوليو": 7, "aug": 8, "august": 8, "اغسطس": 8, "أغسطس": 8, "sep": 9, "september": 9,
    "سبتمبر": 9, "oct": 10, "october": 10, "اكتوبر": 10, "أكتوبر": 10, "nov": 11, "november": 11, "نوفمبر": 11,
    "dec": 12, "december": 12, "ديسمبر": 12,
}
WEEKDAY_NUMBER = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3, "Fri": 4, "Sat": 5, "Sun": 6}
QUIZ_POST = re.compile(r"quiz|exam|discussion|كويز|امتحان|مناقش|ميدترم|midterm", re.I)


def dates_in(text, around):
    """Dates written in a post: 13/12, 13/12/2026, "13 ديسمبر", "December 13". Year guessed from `around`."""
    text = text.translate(ARABIC_DIGITS)
    found = []
    for day, month, year in re.findall(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*(\d{2,4}))?", text):
        found.append((int(day), int(month), int(year) if year else None))
    names = "|".join(sorted(MONTHS, key=len, reverse=True))
    for day, month in re.findall(rf"(?<!\d)(\d{{1,2}})\s*(?:th|st|nd|rd)?\s*(?:of\s+)?({names})\b", text, re.I):
        found.append((int(day), MONTHS[month.lower()], None))
    for month, day in re.findall(rf"\b({names})\s+(\d{{1,2}})(?!\d)", text, re.I):
        found.append((int(day), MONTHS[month.lower()], None))
    dates = []
    for day, month, year in found:
        year = year + 2000 if year and year < 100 else year
        for guess in ([year] if year else [around.year, around.year + 1, around.year - 1]):
            try:
                candidate = date(guess, month, day)
            except ValueError:
                continue
            if year or abs((candidate - around).days) < 200:
                dates.append(candidate)
                break
    return dates


def weekday_and_time(cells):
    """("Tue", time(14, 0)) from a row with a day column and a time like "14:00 - 14:15" or "12:00 PM"."""
    day = next((v for _, v in cells if v in WEEKDAY_NUMBER), None)
    clock = None
    for header, value in cells:
        found = TIME.search(value)
        if found and not re.search(r"section", header, re.I):
            hour, minute = int(found.group(1)), int(found.group(2))
            if (found.group(3) or "").lower() in ("pm", "م") and hour < 12:
                hour += 12
            elif not found.group(3) and hour < 8:
                hour += 12  # "2:00" on a timetable means 2 PM
            if hour < 24 and minute < 60:
                clock = time(hour, minute)
                break
    return day, clock


# What a schedule file is about, so it is only dated by board posts about the same thing.
TOPICS = [
    ("quiz", re.compile(r"quiz|كويز", re.I)),
    ("assignment", re.compile(r"assignment|تكليف|[اأ]سايمنت|task", re.I)),
    ("project", re.compile(r"project|phase|مشروع", re.I)),
    ("exam", re.compile(r"exam|midterm|امتحان|ميدترم", re.I)),
]
DISCUSSION = re.compile(r"discussion|مناقش", re.I)
ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "اول": 1, "الاول": 1, "ثاني": 2, "الثاني": 2, "ثالث": 3, "الثالث": 3, "رابع": 4, "الرابع": 4,
    "خامس": 5, "الخامس": 5,
}
POST_WINDOW_BEFORE = timedelta(days=7)   # files already up when the worker first ran were "found" days late
POST_WINDOW_AFTER = timedelta(days=14)   # later posts (a postponement) still count, but not forever


def topic_of(text):
    """("quiz", 2) for "Quiz 2 Timetable", ("assignment", 4) for "Fourth Assignment Discussion schedule".

    The topic is the first of quiz / assignment / project / exam named in the text; the number is the
    one written next to it (digit or ordinal word), or None.
    """
    folded = fold_arabic(text)
    for name, words in TOPICS:
        found = words.search(folded)
        if not found:
            continue
        near = folded[max(0, found.start() - 15):found.end() + 15]
        digit = re.search(r"(?<!\d)([1-9])(?!\d)", folded[found.end():found.end() + 4])
        if digit:
            return name, int(digit.group(1))
        for word in re.findall(r"[\w]+", near):
            if fold_arabic(word) in FOLDED_ORDINALS:
                return name, FOLDED_ORDINALS[fold_arabic(word)]
        return name, None
    return None, None


FOLDED_ORDINALS = {fold_arabic(word): number for word, number in ORDINALS.items()}


def about_same_thing(post_text, topic, number):
    """True if a board post talks about this file's topic and doesn't name a different number."""
    words = dict(TOPICS)[topic]
    if not words.search(fold_arabic(post_text)):
        return False
    post_topic, post_number = topic_of(post_text)
    return not (post_topic == topic and number and post_number and post_number != number)


def upload_number(file):
    """The platform's id in the file key ("storage:37565" -> 37565): a higher id was uploaded later."""
    found = re.search(r"\d+", file.key)
    return int(found.group()) if found else 0


def is_newest_of_topic(file, topic):
    """True if no later schedule file of the same subject is about the same topic."""
    siblings = EbookFile.objects.filter(subject_id=file.subject_id, kind=EbookFile.Kind.SCHEDULE).exclude(pk=file.pk)
    mine = upload_number(file)
    return not any(upload_number(other) > mine and (topic_of(other.title)[0] or "quiz") == topic for other in siblings)


def match_board_post(record):
    """Give a dateless schedule row ("Tuesday, 14:00") its real date from the course's board post.

    Only posts about the same thing count: same topic as the file (a quiz file needs a post about a
    quiz, an assignment discussion a post about that assignment, not the project), published around
    the time the file was found, and not naming a different quiz/assignment number. Among those, the
    newest post that writes a date wins (e.g. "postponed to Sunday 13 December"); otherwise the
    oldest one, which is usually the post that announced the file. The event is on the first
    matching weekday on or after that date. Returns (datetime, post) or (None, None).
    """
    course = record.file.subject.course
    day, clock = weekday_and_time(record.cells_shown)
    topic, number = topic_of(record.file.title)
    if not (course and day):
        return None, None
    topic = topic or "quiz"
    found = record.file.found_at
    # A post that names no number ("the quiz is postponed") is about the newest file of this topic,
    # not about Quiz 1 whose file is still on the platform.
    newest = is_newest_of_topic(record.file, topic)
    posts = Post.objects.published().filter(
        course=course, published_at__gte=found - POST_WINDOW_BEFORE, published_at__lte=found + POST_WINDOW_AFTER,
    ).order_by("published_at")
    dated, undated = [], []
    for post in posts:
        text = f"{post.title} {post.body} {post.notes}"
        if not about_same_thing(text, topic, number):
            continue
        if not newest and topic_of(text)[1] != number:
            continue
        published = timezone.localtime(post.published_at).date()
        written = [d for d in dates_in(text, published) if d >= published - timedelta(days=1)]
        (dated if written else undated).append((post, min(written) if written else published))
    if not (dated or undated):
        return None, None
    post, anchor = dated[-1] if dated else undated[0]
    when = anchor + timedelta(days=(WEEKDAY_NUMBER[day] - anchor.weekday()) % 7)
    return timezone.make_aware(datetime.combine(when, clock or time(0, 0))), post


def date_schedule(record):
    """Set record.when / record.when_source: a full date written in the row, else from a board post."""
    when, source = parse_when(record.cells_shown), None
    if when is None:
        when, source = match_board_post(record)
    record.when, record.when_source = when, source


def coming_up(profile, schedule_records):
    """Exams, assignment deadlines and dated schedule rows in the next weeks, soonest first."""
    now = timezone.now()
    until = now + timedelta(days=UPCOMING_DAYS)
    names = short_names(profile)
    items = []
    if profile["level"] and profile["program"]:
        exams = ExamSlot.objects.filter(level=profile["level"], program=profile["program"],
                                        date__gte=timezone.localdate(), date__lte=until.date())
        for exam in exams:
            starts = timezone.make_aware(datetime.combine(exam.date, exam.starts or time(0, 0)))
            items.append({
                "when": starts, "all_day": exam.starts is None, "kind": exam.kind,
                "title": f"{exam.get_kind_display()} · {exam.label or names.get(exam.course_code, exam.course_code)}",
                "short": f"{'Practical' if exam.kind == 'practical' else 'Final'} · {exam.label or exam.course_code}",
                "detail": " · ".join(filter(None, [
                    f"{label_time(exam.starts)}–{label_time(exam.ends)}" if exam.starts else "", exam.room,
                ])),
            })
        # Assignments and dated announcements (discussions, quiz notices) from the board itself.
        dated = (Post.objects.visible_to(profile["level"], profile["program"])
                 .filter(deadline__gte=now - timedelta(days=1), deadline__lte=until)
                 .select_related("course"))
        for post in dated:
            course = names.get(post.course.code, post.course.code) if post.course else ""
            when, all_day = post.deadline, False
            if not post.is_assignment:
                # A notice's deadline is often just when it stops mattering; the event itself is the
                # date written in it ("discussions on Thursday, December 10th").
                published = timezone.localtime(post.published_at).date()
                written = [d for d in dates_in(f"{post.title} {post.body}", published) if d >= published]
                if written:
                    when, all_day = timezone.make_aware(datetime.combine(min(written), time(0, 0))), True
            items.append({
                "when": when, "all_day": all_day, "url": post.get_absolute_url(),
                "kind": "deadline" if post.is_assignment else "notice",
                "title": post.title, "detail": course,
                "short": post.title if len(post.title) <= 42 else post.title[:40] + "…",
            })
    for record in schedule_records:
        if not hasattr(record, "when"):
            date_schedule(record)
        when = record.when
        if when and now - timedelta(hours=3) <= when <= until:
            subject = names.get(record.file.subject.course.code) if record.file.subject.course else None
            what = "Discussion" if DISCUSSION.search(record.file.title) else "Quiz"
            items.append({
                "when": when, "all_day": when.hour == 0 and when.minute == 0, "kind": "quiz",
                "title": f"{record.file.title} · {record.file.subject.name}",
                "short": f"{what} · {subject or record.file.subject.name}",
                "source": record.when_source,
                "room": next((v for h, v in record.cells_shown if re.search(r"lab|room|hall|قاعة|معمل", h, re.I)), ""),
                "detail": " · ".join(v for h, v in record.cells_shown if not DATE.search(v))[:120],
            })
    today = timezone.localdate()
    for item in items:
        item["days_left"] = (timezone.localtime(item["when"]).date() - today).days
    return sorted(items, key=lambda i: i["when"])


# ---------- grades ----------

PART_HEADER = re.compile(
    r"grade|score|mark|mid[ -]?term|final|quiz|assignment|task|lab|project|practical|attendance|bonus|\b(?:q|a)\s*\d+\b|"
    r"درج|ميد|كويز|تكليف|حضور|مشروع|عملي|بونص|نهائي|فاينال|اسايمنت|\bmid\b|\bassign\b",
    re.I,
)
TOTAL_HEADER = re.compile(r"(?<![a-z])(?:total|sum|overall)(?![a-z])|مجموع|اجمالي|إجمالي", re.I)


def short_number(value):
    """17.33333333 -> "17.33", 2.50 -> "2.5", 29.0 -> "29"."""
    return f"{round(float(value), 2):g}"


def grade_of(record):
    """{"label", "score", "out_of", "parts", "headers"} from a grades row, or None if no number is found.

    A file with one score column gives that score. A file with several (Quiz1, Assignment 1-4,
    Midterm) gives their total, with each part listed, unless the file has its own Total column.
    `headers` are the columns the score is made of, so the class average uses the same sum.
    """
    # Explicit aggregate bonus columns supersede their week/assignment breakdown.
    has_assignment_bonus = any(re.search(r"assignments?\s+bonus", h, re.I)
                               for h, _ in record.cells_shown)
    numbers = [(h, v.strip()) for h, v in record.cells_shown
               if not (has_assignment_bonus and re.match(r"week\s*\d+", h, re.I))
               if NUMBER.fullmatch(v.strip()) and not re.search(r"submitted|submission count|عدد التسليم", h, re.I)]
    ungraded = [h for h, v in record.cells_shown
                if part_key(h) and v.strip().upper() in {"N/A", "NA", "NOT GRADED"}]
    totals = [(h, v) for h, v in numbers if TOTAL_HEADER.search(h) and not part_key(h)]
    if len(totals) > 1:
        return None
    total = totals[0] if totals else None
    parts = [(h, v) for h, v in numbers if PART_HEADER.search(h) or OUT_OF.search(h) or part_key(h)]
    # A category subtotal replaces the numbered columns it summarizes.
    for kind in ("quiz", "assignment"):
        subgroup = [p for p in parts if part_key(p[0]) == (kind, "")
                    and (TOTAL_HEADER.search(p[0]) or PLURAL.search(p[0]))]
        if len(subgroup) > 1:
            return None
        if subgroup:
            parts = [p for p in parts if p == subgroup[0] or (part_key(p[0]) or ("",))[0] != kind]
    if total:
        parts = [(h, v) for h, v in parts if not (TOTAL_HEADER.search(h) and not part_key(h))]
        chosen, headers = total, [total[0]]
    elif len(parts) >= 2:
        score = sum(float(v) for _, v in parts)
        return {
            "ungraded": ungraded, "label": "Total", "score": short_number(score), "out_of": None, "headers": [h for h, _ in parts],
            "parts": [{"label": h, "score": short_number(v)} for h, v in parts],
        }
    elif parts:
        chosen, headers, parts = parts[0], [parts[0][0]], []
    else:
        return None
    limit = OUT_OF.search(chosen[0])
    return {
        "ungraded": ungraded, "published": bool(total), "label": chosen[0], "score": short_number(chosen[1]),
        "out_of": (limit.group(1) or limit.group(2)) if limit else None, "headers": headers,
        "parts": [{"label": h, "score": short_number(v)} for h, v in parts],
    }


def class_stats(record, grade):
    """How the student's score compares with everyone in the same file: average, rank, top %.

    Everyone's score is built from the same columns as the student's (one column, or the sum of
    the parts). Only totals are shown, never another student's score.
    """
    if not grade or grade.get("ungraded"):
        return None
    wanted = [unicodedata.normalize("NFKC", h) for h in grade.get("headers") or [grade["label"]]]
    scores = []
    for cells in StudentRecord.objects.filter(file_id=record.file_id).values_list("cells", "reparsed_cells"):
        cells = cells[1] if cells[1] is not None else cells[0]
        row = {}
        for header, value in cells:  # the stored header, and the same header the right way round
            header = unicodedata.normalize("NFKC", header)
            for name in (header, unreverse(header)):
                row[mapped_header(record.file, name)] = value.strip()
        values = [row.get(h, "") for h in wanted]
        if all(NUMBER.fullmatch(v) for v in values):
            scores.append(sum(float(v) for v in values if NUMBER.match(v)))
    if len(scores) < 5:
        return None
    mine = float(grade["score"])
    higher = sum(round(score, 2) > mine for score in scores)  # the shown score is rounded to 2 places
    out_of = float(grade["out_of"]) if grade["out_of"] else max(scores)
    average = sum(scores) / len(scores)
    return {
        "average": round(average, 1),
        "count": len(scores),
        "rank": higher + 1,
        "top_percent": max(1, round(100 * (higher + 1) / len(scores))),
        "above_average": mine >= average,
        "mine_pos": min(100, round(100 * mine / out_of)) if out_of else 0,
        "average_pos": min(100, round(100 * average / out_of)) if out_of else 0,
    }


# ---------- subject totals ----------

PLURAL = re.compile(r"quizzes|assignments|كويزات|تكليفات", re.I)
COURSEWORK = re.compile(r"class[ _-]*work|course[ _-]*work|[أا]عمال السنة|[أا]عمال السنه", re.I)

PART_KINDS = [
    ("bonus", re.compile(r"bonus|بونص", re.I)),
    ("midterm", re.compile(r"mid|ميد", re.I)),
    ("final", re.compile(r"final|فاينال|نهائي", re.I)),
    ("quiz", re.compile(r"quiz|كويز|\bq(?=\s*\d)", re.I)),
    ("assignment", re.compile(r"assignment|assign|تكليف|اسايمنت|\ba(?=\s*\d)", re.I)),
    ("attendance", re.compile(r"attendance|حضور", re.I)),
    ("task", re.compile(r"task", re.I)),
    ("project", re.compile(r"project|مشروع", re.I)),
    ("lab", re.compile(r"lab|practical|عملي", re.I)),
]


def part_key(*texts):
    """What a score is, so the same quiz in two files is counted once: ("quiz", "1"), ("midterm", ""), or None.

    The number is the first one in the text that isn't a full mark: "Quiz1 (5)" -> ("quiz", "1").
    """
    text = " ".join(t for t in texts if t)
    for kind, pattern in PART_KINDS:
        found = pattern.search(text)
        if found:
            rest = OUT_OF.sub(" ", text[found.end():])
            number = re.match(r"\s*[-_#]?\s*(\d{1,2})\b", rest)
            return (kind, str(int(number.group(1))) if number else "")
    return None


def full_mark(header):
    limit = OUT_OF.search(header or "")
    return float(limit.group(1) or limit.group(2)) if limit else None


def column_scores(file, header):
    """Everyone's score in one column of a file (the stored header, either way round)."""
    header = unicodedata.normalize("NFKC", header)
    scores = []
    for cells in StudentRecord.objects.filter(file=file).values_list("cells", "reparsed_cells"):
        cells = cells[1] if cells[1] is not None else cells[0]
        for h, value in cells:
            h = unicodedata.normalize("NFKC", h)
            if header in (mapped_header(file, h), mapped_header(file, unreverse(h))) and NUMBER.match(value.strip()):
                scores.append(float(value))
                break
    return scores


def share_above(file, header, score, limit):
    """How many in the file scored above `limit`, as a share (0-1). The student's own score counts too."""
    scores = column_scores(file, header) or [score]
    return sum(s > limit for s in scores) / len(scores)


# A few scores above the usual mark are misread cells or bonus marks, not a bigger full mark.
OUTLIERS = 0.05


def midterm_mark(file, header, score):
    """A midterm's full mark when no file says it: the whole year's midterms are out of 20 or 30, so if
    more than a few in the file got over 20 it is out of 30, else out of 20 (owner's rule, Dec 2026).
    """
    return 30.0 if share_above(file, header, score, 20) > OUTLIERS else 20.0


SMALL_MARK = 2.5  # quizzes and assignments with no full mark anywhere (owner, Dec 2026)


def small_mark(file, header, score):
    """2.5 for a quiz or assignment that doesn't say its full mark, unless more than a few got over 2.5."""
    if score > SMALL_MARK:
        return None
    return SMALL_MARK if share_above(file, header, score, SMALL_MARK) <= OUTLIERS else None


def score_items(record):
    """The scores one grades file gives, one item per part: {"key", "label", "score", "out_of"}.

    Keep components even when a published total has units or a localized label.
    The merge step reconciles their scores with the published value.
    A midterm with no full mark anywhere gets 20 or 30 from `midterm_mark`; a quiz or assignment 2.5.
    """
    grade = record.grade
    if not grade:
        return []
    if grade["parts"]:
        items = [{"key": part_key(p["label"]), "label": p["label"], "score": float(p["score"]),
                  "out_of": full_mark(p["label"]), "header": p["label"], "file": record.file}
                 for p in grade["parts"]]
    else:
        out_of = record.file.out_of or (float(grade["out_of"]) if grade["out_of"] else None)
        key = part_key(grade["label"]) or part_key(record.file.title)
        if not part_key(grade["label"]) and sum(bool(p.search(record.file.title)) for _, p in PART_KINDS) > 1:
            key = None
        items = [{"key": key, "label": record.file.title, "score": float(grade["score"]), "out_of": out_of,
                  "header": grade["label"], "file": record.file}]
    for item in items:
        item["explicit"] = bool(item["out_of"])
        kind = item["key"][0] if item["key"] else None
        if item["out_of"]:
            continue
        if kind == "midterm":
            item["out_of"] = midterm_mark(record.file, item["header"], item["score"])
        elif kind in ("quiz", "assignment") and not PLURAL.search(item["header"]):
            item["out_of"] = small_mark(record.file, item["header"], item["score"])
    return items


KIND_NAMES = {"quiz": "Quizzes", "midterm": "Midterm", "final": "Final", "assignment": "Assignments",
              "project": "Project", "lab": "Labs", "coursework": "Coursework", "bonus": "Bonus", "attendance": "Attendance", "task": "Tasks"}


def totals_by_kind(items):
    """The subject's parts grouped by kind: Quizzes 10 / 12, Midterm 24 / ?, Assignments 9.5 / ?.

    Each kind has its own full mark, added up from its parts; it is None if one part's mark is unknown.
    Parts of a file whose whole-total mark was typed in the admin have no mark of their own, so their
    kind's mark is unknown unless every part says its own.
    """
    kinds = {}
    for item in items:
        name = KIND_NAMES.get(item["key"][0], "Other") if item["key"] else "Other"
        kind = kinds.setdefault(name, {"name": name, "score": 0.0, "out_of": 0.0, "known": True})
        kind["score"] += item["score"]
        if item["out_of"]:
            kind["out_of"] += item["out_of"]
        else:
            kind["known"] = False
    order = list(KIND_NAMES.values()) + ["Other"]
    return [
        {"name": k["name"], "score": short_number(k["score"]),
         "out_of": short_number(k["out_of"]) if k["known"] else None,
         "percent": round(100 * k["score"] / k["out_of"]) if k["known"] and k["out_of"] else None}
        for k in sorted(kinds.values(), key=lambda k: order.index(k["name"]))
    ]


def subject_totals(grades):
    """Merge newest first. The per-file rows remain available for audit."""
    groups = defaultdict(list)
    for record in grades:
        subject = record.file.subject
        groups[("course", subject.course_id) if subject.course_id else ("subject", subject.pk)].append(record)
    return [merge_grades(records) for records in groups.values()]


def merge_grades(records):
    items, limits, blocked, warnings = {}, [], set(), []
    coursework = {"midterm", "quiz", "assignment", "bonus", "attendance", "task", "project", "lab"}
    superseded, pending = set(), {}
    for record in records:
        file, grade = record.file, record.grade
        if file.key in superseded:
            continue
        if not grade:
            warnings.append("Unreadable grade: " + file.title)
            continue
        rules = FILE_RULES.get(file.key, {})
        scope = rules.get("scope")
        # Only an explicitly reviewed replacement with readable scores suppresses an older file.
        if set(rules.get("required_headers", ())).issubset(h for h, _ in record.cells_shown):
            superseded.update(rules.get("supersedes", []))
        for header in grade.get("ungraded", []):
            key = part_key(header)
            if key and key not in items:
                pending[key] = header
        parts = score_items(record)
        mark = file.out_of or full_mark(grade["label"])
        combined = grade.get("published") or COURSEWORK.search(file.title)
        if scope == "separate" and not grade["parts"] and not parts[0]["key"]:
            parts[0]["key"] = ("independent", file.key)
        if not grade["parts"] and (scope == "coursework" or
                                    (scope != "separate" and combined and not parts[0]["key"])):
            if scope != "coursework" and len(records) > 1:
                warnings.append("Confirm which assessments are included in " + file.title)
            # Never distribute a single published score among guessed components.
            parts[0].update(key=("coursework", ""), out_of=mark)
            if any(k[0] in coursework for k in items):
                warnings.append("Check later changes against " + file.title)
            blocked.update(coursework)
        keys = set()
        for part in parts:
            key = part["key"]
            if not key:
                key = ("other", " ".join(part["label"].casefold().split()))
                if len(records) > 1 and scope != "separate":
                    warnings.append("Unclassified assessment: " + part["label"])
            kind, number = key
            if key in pending:
                continue
            if kind in blocked:
                if number and (kind, "") in items:
                    aggregate = items[kind, ""]
                    if not (PLURAL.search(aggregate["header"]) or TOTAL_HEADER.search(aggregate["header"])
                            or PLURAL.search(aggregate["file"].title)):
                        warnings.append("Check unnumbered assessment in " + aggregate["file"].title)
                continue
            if key in keys:
                warnings.append("Repeated column in " + file.title)
                continue
            keys.add(key)
            if key in items:
                old = items[key]
                if part["explicit"] and not old["explicit"]:
                    old.update(out_of=part["out_of"], explicit=True)
                continue
            if kind in ("quiz", "assignment") and not number:
                if any(k[0] == kind for k in items):
                    warnings.append("Check overlapping scores in " + file.title)
                    continue
                blocked.add(kind)
            items[key] = part
        if grade["parts"] and keys and all(k in items for k in keys):
            if all(items[k]["file"] != file for k in keys):
                if mark and len(keys) == len(parts):
                    limits.append((keys, mark))
                continue
            if grade.get("published") and len(keys) != len(parts):
                warnings.append("Check subtotal coverage in " + file.title)
            elif grade.get("published"):
                # Weighted, capped or rounded totals take precedence over raw parts.
                raw = sum(p["score"] for p in parts)
                if short_number(raw) != grade["score"]:
                    if any(items[k]["file"] != file for k in keys):
                        warnings.append("Check revised scores against " + file.title)
                    else:
                        for k in keys:
                            items[k]["covered_score"] = True
                        items[("published", file.pk)] = dict(
                            key=None, label=file.title, score=float(grade["score"]),
                            out_of=None, file=file, explicit=False, adjustment=True)
            if mark and len(keys) == len(parts):
                limits.append((keys, mark))

    # A published full mark may include a cap or bonus. Apply it once,
    # only when its full set of components is still represented.
    covered, known = set(), 0
    for keys, mark in limits:
        if keys.issubset(items) and not keys.intersection(covered):
            covered.update(keys)
            known += mark
    missing = []
    for key, part in items.items():
        if key not in covered and not part.get("adjustment"):
            if key[0] == "bonus":
                continue
            if part["out_of"]:
                known += part["out_of"]
            else:
                missing.append(part["label"])
    shown = [p for p in items.values() if not p.get("covered_score")]
    score = sum(p["score"] for p in shown)
    if not shown:
        warnings.append("No readable scores yet.")
    limit = known if not missing and not warnings else None
    if limit and score > limit and not any(k[0] == "bonus" for k in items):
        warnings.append("Score exceeds the full mark. Check the source files.")
        limit = None
    return {
        "name": records[0].file.subject.name, "pending": list(pending.values()), "warnings": list(dict.fromkeys(warnings)),
        "score": short_number(score), "out_of": short_number(limit) if limit else None,
        "percent": round(100 * score / limit) if limit else None,
        "known_out_of": short_number(known), "missing": missing,
        "kinds": totals_by_kind(shown),
        "items": [{"label": i["label"], "score": short_number(i["score"]),
                   "out_of": short_number(i["out_of"]) if i["out_of"] else None} for i in shown],
    }


# ---------- the whole page ----------

def build_page(code):
    profile = student_profile(code)
    schedules, grades, others = [], [], []
    def newest_first(record):  # files read in the same run: the higher platform id is the newer upload
        number = re.search(r"\d+", record.file.key)
        return (record.file.found_at.date(), int(number.group()) if number else 0)

    for record in sorted(profile["records"], key=newest_first, reverse=True):
        record.cells_shown = clean_cells(record)
        kind = record.file.kind
        if kind == EbookFile.Kind.GRADES:
            record.grade = grade_of(record)
            record.stats = class_stats(record, record.grade)
            grades.append(record)
        elif kind == EbookFile.Kind.SCHEDULE:
            schedules.append(record)
        else:
            others.append(record)

    # Up front: every schedule whose date is still coming (a quiz and a discussion of the same
    # subject can both be next week), plus fresh files we couldn't date. Past ones are folded away.
    now = timezone.now()
    latest, older = [], []
    for record in schedules:
        date_schedule(record)
        if record.when:
            coming = record.when >= now - timedelta(hours=3)
        else:
            coming = record.file.found_at >= now - timedelta(days=FRESH_UNDATED_DAYS)
        (latest if coming else older).append(record)

    names = short_names(profile)
    for record in schedules:
        record.slot = slot_columns(record)
        course = record.file.subject.course
        record.subject_title = (names.get(course.code) if course else None) or record.file.subject.name
    upcoming = coming_up(profile, latest)
    return {
        "profile": profile,
        "grid": weekly_grid(profile, upcoming),
        "upcoming": upcoming,
        "schedules": latest,
        "older_schedules": older,
        "grades": grades,
        "totals": subject_totals(grades),
        "lists": others,
    }
