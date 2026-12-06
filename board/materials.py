"""Materials: every lecture, section file, video and link of a student's subjects, with a
"done" tick per item so the page doubles as a study tracker (StudyMark).

The e-books worker lists these files (kind "material", or tables it read); students open
them straight from here. Grade and schedule files stay on My Board, not here.
"""
import math
import re
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from .models import EbookFile, EbookSubject, ExamSlot, StudyMark
from .my_board import DAY_LOOKUP, TIME, WEEKDAY_NUMBER, dates_in, short_names, student_profile

REVISION_DAYS = 3  # the plan aims to finish new material this many days before the final

# Our own groups, from the item's title and type (the platform's sections are mixed up).
# The first rule that matches wins; Lectures and Sections are the plan, the rest are extras.
GROUPS = [
    ("Recordings", re.compile(r"record|video|تسجيل|فيديو", re.I), {"Video"}),
    ("Code", re.compile(r"\bcode\b|notebook|كود", re.I), {"Code", "Notebook"}),
    ("Sections", re.compile(r"\bsec(tion)?s?\b|\blab\b|tutorial|سكشن|سيكشن", re.I), set()),
    ("Lectures", re.compile(r"\blec(ture)?s?\b|chapter|\bch\b|\bweek|محاضر|الاسبوع|الأسبوع|شابتر", re.I), set()),
]
PLAN_GROUPS = ("Lectures", "Sections")
GROUP_ORDER = ["Lectures", "Sections", "Recordings", "Code", "References & extras"]
ARABIC_ORDINALS = {"الاول": 1, "الأول": 1, "الثاني": 2, "الثالث": 3, "الرابع": 4, "الخامس": 5, "السادس": 6,
                   "السابع": 7, "الثامن": 8, "التاسع": 9, "العاشر": 10, "الحادي": 11}


def group_of(file):
    for name, words, types in GROUPS:
        if file.link_type in types or words.search(file.title):
            return name
    return "References & extras"


def number_in(title):
    """The first number in a title ("Lecture 2 and 3" -> 2, "الاسبوع الثالث" -> 3), else None."""
    found = re.search(r"\d+", title)
    if found:
        return int(found.group())
    for word in title.split():
        if word in ARABIC_ORDINALS:
            return ARABIC_ORDINALS[word]
    return None


def link_type(url):
    """A short label for what the link opens."""
    url = url.lower().split("?")[0]
    if "youtu" in url:
        return "Video"
    if "docs.google.com/spreadsheets" in url or "forms.gle" in url or "docs.google.com/forms" in url:
        return "Form"  # registration sheets and submission forms
    if "drive.google.com/drive/folders" in url:
        return "Folder"
    if "docs.google.com" in url or "drive.google.com" in url:
        return "Google"
    extension = url.rsplit(".", 1)[-1] if "/storage/" in url else ""
    return {"pdf": "PDF", "ppt": "Slides", "pptx": "Slides", "doc": "Word", "docx": "Word",
            "xlsx": "Excel", "zip": "ZIP", "rar": "ZIP", "mp4": "Video", "ipynb": "Notebook",
            "py": "Code"}.get(extension, "Link")


# Things to study are files and recordings. Online-lecture links, forms, registration sheets,
# assignments and quizzes were for a date that has passed, so they stay off the plan.
STUDY_TYPES = {"PDF", "Slides", "Word", "Video", "Notebook", "Code", "ZIP", "Google", "Folder"}
NOT_STUDY_TITLE = re.compile(
    r"assign|registration|register|task|quiz|online|zoom|meet|teams|\blink|form|deadline|submi|"
    r"grade|idea|team|تسليم|تكليف|تسجيل|رابط|لينك|كويز|اسايمنت|درجات",
    re.I,
)


ONLINE_HOST = re.compile(r"zoom\.us|teams\.microsoft|teams\.live|meet\.google|webex", re.I)
ONLINE_TITLE = re.compile(r"online|zoom|teams|meet|اونلاين|أونلاين|أون لاين|محاضرة مباشرة", re.I)
PERMANENT = re.compile(r"permanent|دائم|ثابت|كل اسبوع|weekly", re.I)
TOMORROW = re.compile(r"tomorrow|بكر[ةه]|غدا|غداً", re.I)
TODAY_WORD = re.compile(r"\btoday\b|tonight|النهارد[ةه]|اليوم", re.I)


def is_online_session(file):
    return file.link_type == "Link" and bool(ONLINE_HOST.search(file.url) or ONLINE_TITLE.search(file.title))


SESSION_TIME = re.compile(
    r"(?<![\d/.])(\d{1,2})(?:[:.](\d{2}))?(?![\d/])\s*(AM|PM|ص|م)?(?![a-z])", re.I)
DAY_ENDS = time(16, 0)  # classes end at 4 PM: after that, today's online lectures are over
SESSION_LENGTH = timedelta(hours=2)


def session_time(text):
    """8:00 PM from "8:00 PM", "8 PM", "8:00 م", "20:00" or "8.30" (1-7 without AM/PM means PM, as on
    the timetable). None if no time is written."""
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    for hour, minute, half in SESSION_TIME.findall(text):
        if not minute and not half:
            continue  # a bare number ("Lecture 8") is not a time
        hour, minute = int(hour), int(minute or 0)
        if half.lower() in ("pm", "م") and hour < 12:
            hour += 12
        elif not half and 1 <= hour < 8:
            hour += 12
        if hour < 24 and minute < 60:
            return time(hour, minute)
    return None


def session_date(text, posted):
    """The day an online lecture is on, from its title and note, read from the day it was posted:
    a written date, "tomorrow"/"بكرة", "today", or a weekday name (the next one). None if nothing."""
    dates = dates_in(text, posted)
    if dates:
        return dates[0]
    if TOMORROW.search(text):
        return posted + timedelta(days=1)
    if TODAY_WORD.search(text):
        return posted
    for word in re.findall(r"[\w\u0600-\u06ff]+", text.lower()):
        short = DAY_LOOKUP.get(word) or DAY_LOOKUP.get("ال" + word)
        if short and len(word) > 3:
            return posted + timedelta(days=(WEEKDAY_NUMBER[short] - posted.weekday()) % 7)
    return None


def online_sessions(files, now):
    """Online lectures still to come, and permanent online links.

    A session is dropped once it is over: two hours after its time, or at 4 PM (end of the
    teaching day) when no time is written. With no day written, a link posted before 4 PM is
    for that day and one posted later is for the next day. Copies of the same session (same
    subject, day and time, posted twice) are shown once, the newest."""
    today, upcoming, permanent = now.date(), {}, []
    for file in sorted(files, key=lambda f: f.found_at, reverse=True):
        if not is_online_session(file):
            continue
        text = f"{file.title} {file.note}"
        if PERMANENT.search(text):
            permanent.append(file)
            continue
        posted = timezone.localtime(file.found_at)
        day = session_date(text, posted.date())
        file.day_known = day is not None
        if day is None:
            day = posted.date() + timedelta(days=1 if posted.time() >= DAY_ENDS else 0)
        file.session_day, file.session_time = day, session_time(text)
        if day < today:
            continue
        if day == today:
            if file.session_time:
                ends = timezone.make_aware(datetime.combine(day, file.session_time)) + SESSION_LENGTH
                if now >= ends:
                    continue
            elif now.time() >= DAY_ENDS:
                continue
        upcoming.setdefault((file.subject_id, day, file.session_time), file)
    # A timed link makes an untimed one for the same subject and day redundant.
    timed = {(subject, day) for subject, day, clock in upcoming if clock}
    sessions = [f for (subject, day, clock), f in upcoming.items() if clock or (subject, day) not in timed]
    for file in sessions:
        file.is_today = file.session_day == today
        file.is_tomorrow = file.session_day == today + timedelta(days=1)
    sessions.sort(key=lambda f: (f.session_day, f.session_time or time.max))
    return sessions, permanent


def is_study_item(file):
    return file.link_type in STUDY_TYPES and not NOT_STUDY_TITLE.search(file.title)


def natural_key(title):
    """'Lecture 2' before 'Lecture 10'; 'الاسبوع الثاني' before 'الاسبوع الثالث'."""
    number = number_in(title)
    return (number is None, number or 0, [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", title)])


def student_subjects(code, profile):
    """The subjects of the student's level and program, plus any subject whose files hold their code."""
    where = Q(files__records__student_code=code)
    if profile["level"] and profile["program"]:
        where |= Q(level=profile["level"], program=profile["program"])
    return EbookSubject.objects.filter(where).distinct()


def visible_files(subjects):
    return EbookFile.objects.filter(subject__in=subjects, is_hidden=False).exclude(
        kind__in=[EbookFile.Kind.GRADES, EbookFile.Kind.SCHEDULE]
    )


def can_mark(code, file_id):
    """True if this file is on the student's Materials page."""
    subjects = student_subjects(code, student_profile(code))
    return visible_files(subjects).filter(pk=file_id).exists()


def next_exams(profile, today):
    """Course code -> {"final": ExamSlot, "practical": ExamSlot}, upcoming only."""
    exams = {}
    if profile["level"] and profile["program"]:
        for exam in ExamSlot.objects.filter(level=profile["level"], program=profile["program"], date__gte=today):
            exams.setdefault(exam.course_code, {}).setdefault(exam.kind, exam)
    return exams


def daily_goal(subjects, today):
    """The fewest items a day that finish every subject REVISION_DAYS before its final, studying the
    subject with the nearest final first. subjects: [(final date, items left)], nearest first."""
    goal, items = 0, 0
    for final_date, left in subjects:
        items += left
        days = max(1, (final_date - today).days - REVISION_DAYS)
        goal = max(goal, math.ceil(items / days))
    return goal


def todays_items(cards, goal, done_today):
    """goal items for today, from the subject with the nearest final onwards; ticked ones stay listed."""
    picked, room = [], max(0, goal - len(done_today))
    for card in cards:
        if not card["final"]:
            continue
        for file in card["todo"]:
            if room == 0:
                break
            file.subject_title = card["title"] or card["subject"].name
            picked.append(file)
            room -= 1
    return done_today + picked


def materials_page(code):
    profile = student_profile(code)
    subjects = list(student_subjects(code, profile))
    done = dict(StudyMark.objects.filter(student_code=code).values_list("file_id", "done_at"))
    names = short_names(profile)
    today = timezone.localdate()
    exams = next_exams(profile, today)

    files_by_subject, links = {}, []
    for file in visible_files(subjects).select_related("subject", "subject__course"):
        file.done_at = done.get(file.pk)
        file.link_type = link_type(file.url)
        file.subject_title = names.get(file.subject.course.code) if file.subject.course_id else None
        file.subject_title = file.subject_title or file.subject.name
        if is_study_item(file):
            files_by_subject.setdefault(file.subject_id, []).append(file)
        elif is_online_session(file):
            links.append(file)
    upcoming_online, permanent_online = online_sessions(links, timezone.localtime())

    cards = []
    for subject in subjects:
        files = files_by_subject.get(subject.pk, [])
        if not files:
            continue
        groups = {}
        for file in files:
            file.group = group_of(file)
            groups.setdefault(file.group, []).append(file)
        sections = [{"name": name, "items": sorted(groups[name], key=lambda f: natural_key(f.title)),
                     "extra": name not in PLAN_GROUPS} for name in GROUP_ORDER if name in groups]
        planned_files = [f for f in files if f.group in PLAN_GROUPS]
        # Study in step: lecture 1, section 1, lecture 2, section 2...
        todo = sorted((f for f in planned_files if not f.done_at),
                      key=lambda f: (natural_key(f.title)[:2], f.group != "Lectures"))
        finished = sum(1 for f in planned_files if f.done_at)
        course_exams = exams.get(subject.course.code, {}) if subject.course_id else {}
        final = course_exams.get(ExamSlot.Kind.FINAL)
        cards.append({
            "subject": subject,
            "title": names.get(subject.course.code) if subject.course_id else None,
            "sections": sections,
            "todo": todo,
            "done": finished,
            "total": len(planned_files),
            "percent": round(100 * finished / len(planned_files)) if planned_files else 0,
            "final": final,
            "finish_by": final.date - timedelta(days=REVISION_DAYS) if final else None,
            "practical": course_exams.get(ExamSlot.Kind.PRACTICAL),
            "days_left": (final.date - today).days if final else None,
        })
    # Nearest final first; finished subjects and subjects without a date go last.
    cards.sort(key=lambda c: (c["percent"] == 100, c["final"] is None,
                              c["final"].date if c["final"] else None, (c["title"] or c["subject"].name).lower()))

    done_today = []
    for card in cards:
        card["done_today"] = [f for s in card["sections"] if not s["extra"] for f in s["items"]
                              if f.done_at and timezone.localdate(f.done_at) == today]
        for file in card["done_today"]:
            file.subject_title = card["title"] or card["subject"].name
        done_today += card["done_today"]
    # The goal is worked out from what was left this morning, so ticking items doesn't lower it.
    planned = [c for c in cards if c["final"] and (c["todo"] or c["done_today"])]
    goal = daily_goal([(c["final"].date, len(c["todo"]) + len(c["done_today"])) for c in planned], today)
    today_list = todays_items(cards, goal, done_today)

    total = sum(c["total"] for c in cards)
    finished = sum(c["done"] for c in cards)
    return {
        "profile": profile,
        "cards": cards,
        "goal": goal,
        "online": upcoming_online,
        "permanent_online": permanent_online,
        "today_list": today_list,
        "today_done": len(done_today),
        "done": finished,
        "total": total,
        "percent": round(100 * finished / total) if total else 0,
    }


def online_for(code):
    """Just the online-lecture part, for the My Board page."""
    profile = student_profile(code)
    names = short_names(profile)
    links = []
    for file in visible_files(student_subjects(code, profile)).select_related("subject", "subject__course"):
        file.link_type = link_type(file.url)
        if is_online_session(file):
            file.subject_title = (names.get(file.subject.course.code) if file.subject.course_id else None) or file.subject.name
            links.append(file)
    upcoming, permanent = online_sessions(links, timezone.localtime())
    return {"online": upcoming, "permanent_online": permanent}
