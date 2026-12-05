"""Turns the raw e-books rows into what My Board shows: who the student is, their week,
what's coming up, their quiz slots and their grades.

Kept apart from the views (board/me.py) so each step can be tested on its own.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from .models import ClassSlot, Course, EbookFile, ExamSlot, Post, StudentRecord

UPCOMING_DAYS = 45

# Columns that repeat what the page already says (name, code, group...) are not shown.
NOISE_HEADER = re.compile(
    r"(student\s*)?(name|code|id|no\.?|#|serial|group|section|grp|sec)|م|مسلسل|الاسم|اسم الطالب|"
    r"الكود|كود الطالب|المجموعة|مجموعة|جروب|السكشن|سكشن|column \d+",
    re.I,
)
GROUP_HEADER = re.compile(r"group|grp|المجموعة|مجموعة|جروب", re.I)
SECTION_HEADER = re.compile(r"section|sec|السكشن|سكشن", re.I)
SCORE_HEADER = re.compile(r"grade|score|mark|midterm|final|quiz|total|درج|مجموع|ميدترم", re.I)
OUT_OF = re.compile(r"[\(\[]\s*(\d+(?:\.\d+)?)\s*[\)\]]|(?:out of|from|/)\s*(\d+)", re.I)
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


def normalize_day(text):
    """"monday", "الاثنين", "Monday 2" -> "Mon"; anything else unchanged."""
    words = text.lower().split()
    for word in words:
        if word in DAY_LOOKUP:
            return DAY_LOOKUP[word]
    return text


def clean_cells(record):
    """[(header, value)] of a record without noise columns, Arabic the right way round."""
    pairs = [(unicodedata.normalize("NFKC", h), unicodedata.normalize("NFKC", v)) for h, v in record.cells]
    if arabic_is_reversed([v for _, v in pairs] + [h for h, _ in pairs]):
        pairs = [(unreverse(h), unreverse(v)) for h, v in pairs]
    shown = []
    for header, value in pairs:
        if value == record.student_code or NOISE_HEADER.fullmatch(header.strip()):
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
        .select_related("file__subject__level", "file__subject__program")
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
            items.append({
                "when": post.deadline, "all_day": False, "url": post.get_absolute_url(),
                "kind": "deadline" if post.is_assignment else "notice",
                "title": post.title, "detail": course,
                "short": post.title if len(post.title) <= 42 else post.title[:40] + "…",
            })
    for record in schedule_records:
        when = parse_when(record.cells_shown)
        if when and now - timedelta(hours=3) <= when <= until:
            items.append({
                "when": when, "all_day": when.hour == 0 and when.minute == 0, "kind": "quiz",
                "title": f"{record.file.title} · {record.file.subject.name}",
                "short": f"Quiz · {record.file.subject.name}",
                "room": next((v for h, v in record.cells_shown if re.search(r"lab|room|hall|قاعة|معمل", h, re.I)), ""),
                "detail": " · ".join(v for h, v in record.cells_shown if not DATE.search(v))[:120],
            })
    today = timezone.localdate()
    for item in items:
        item["days_left"] = (timezone.localtime(item["when"]).date() - today).days
    return sorted(items, key=lambda i: i["when"])


# ---------- grades ----------

def grade_of(record):
    """{"label", "score", "out_of"} from a grades row, or None if no number is found."""
    for header, value in record.cells_shown:
        if NUMBER.match(value) and (SCORE_HEADER.search(header) or OUT_OF.search(header)):
            limit = OUT_OF.search(header)
            out_of = (limit.group(1) or limit.group(2)) if limit else None
            return {"label": header, "score": value, "out_of": out_of}
    return None


# ---------- the whole page ----------

def build_page(code):
    profile = student_profile(code)
    schedules, grades, others = [], [], []
    for record in sorted(profile["records"], key=lambda r: r.file.found_at, reverse=True):
        record.cells_shown = clean_cells(record)
        kind = record.file.kind
        if kind == EbookFile.Kind.GRADES:
            record.grade = grade_of(record)
            grades.append(record)
        elif kind == EbookFile.Kind.SCHEDULE:
            schedules.append(record)
        else:
            others.append(record)

    # Newest schedule per subject up front; older ones (last month's quiz) folded away.
    latest, older, seen = [], [], set()
    for record in schedules:
        (older if record.file.subject_id in seen else latest).append(record)
        seen.add(record.file.subject_id)

    upcoming = coming_up(profile, schedules)
    return {
        "profile": profile,
        "grid": weekly_grid(profile, upcoming),
        "upcoming": upcoming,
        "schedules": latest,
        "older_schedules": older,
        "grades": grades,
        "lists": others,
    }
