"""Materials: every lecture, section file, video and link of a student's subjects, with a
"done" tick per item so the page doubles as a study tracker (StudyMark).

The e-books worker lists these files (kind "material", or tables it read); students open
them straight from here. Grade and schedule files stay on My Board, not here.
"""
import math
import re
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .models import EbookFile, EbookSubject, ExamSlot, StudyMark
from .my_board import short_names, student_profile

REVISION_DAYS = 3  # the plan aims to finish new material this many days before the final

SECTION_NAMES = {
    5: "Lectures & sections",
    2: "Interactive content",
    4: "Videos",
    1: "Books",
    3: "References",
}
SECTION_ORDER = list(SECTION_NAMES)  # lectures first: the plan suggests them before the rest


def link_type(url):
    """A short label for what the link opens."""
    url = url.lower().split("?")[0]
    if "youtu" in url:
        return "Video"
    if "docs.google.com/spreadsheets" in url or "forms.gle" in url or "docs.google.com/forms" in url:
        return "Form"  # registration sheets and submission forms
    if "docs.google.com" in url or "drive.google.com" in url:
        return "Google"
    extension = url.rsplit(".", 1)[-1] if "/storage/" in url else ""
    return {"pdf": "PDF", "ppt": "Slides", "pptx": "Slides", "doc": "Word", "docx": "Word",
            "xlsx": "Excel", "zip": "ZIP", "rar": "ZIP", "mp4": "Video", "ipynb": "Notebook",
            "py": "Code"}.get(extension, "Link")


# Things to study are files and recordings. Online-lecture links, forms, registration sheets,
# assignments and quizzes were for a date that has passed, so they stay off the plan.
STUDY_TYPES = {"PDF", "Slides", "Word", "Video", "Notebook", "Code", "ZIP", "Google"}
NOT_STUDY_TITLE = re.compile(
    r"assign|registration|register|task|quiz|online|zoom|meet|teams|\blink|form|deadline|submi|"
    r"grade|idea|team|تسليم|تكليف|تسجيل|رابط|لينك|كويز|اسايمنت|درجات",
    re.I,
)


def is_study_item(file):
    return file.link_type in STUDY_TYPES and not NOT_STUDY_TITLE.search(file.title)


def natural_key(title):
    """'Lecture 2' before 'Lecture 10'."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", title)]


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

    files_by_subject = {}
    for file in visible_files(subjects).select_related("subject"):
        file.done_at = done.get(file.pk)
        file.link_type = link_type(file.url)
        if is_study_item(file):
            files_by_subject.setdefault(file.subject_id, []).append(file)

    cards = []
    for subject in subjects:
        files = files_by_subject.get(subject.pk, [])
        if not files:
            continue
        sections = []
        numbers = {f.section for f in files}
        for number in sorted(numbers, key=lambda n: SECTION_ORDER.index(n) if n in SECTION_ORDER else 99):
            items = sorted((f for f in files if f.section == number), key=lambda f: natural_key(f.title))
            sections.append({"name": SECTION_NAMES.get(number, "Other"), "items": items})
        finished = sum(1 for f in files if f.done_at)
        course_exams = exams.get(subject.course.code, {}) if subject.course_id else {}
        final = course_exams.get(ExamSlot.Kind.FINAL)
        cards.append({
            "subject": subject,
            "title": names.get(subject.course.code) if subject.course_id else None,
            "sections": sections,
            "todo": [f for section in sections for f in section["items"] if not f.done_at],
            "done": finished,
            "total": len(files),
            "percent": round(100 * finished / len(files)),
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
        card["done_today"] = [f for s in card["sections"] for f in s["items"]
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
        "today_list": today_list,
        "today_done": len(done_today),
        "done": finished,
        "total": total,
        "percent": round(100 * finished / total) if total else 0,
    }
