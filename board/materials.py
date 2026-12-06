"""Materials: every lecture, section file, video and link of a student's subjects, with a
"done" tick per item so the page doubles as a study tracker (StudyMark).

The e-books worker lists these files (kind "material", or tables it read); students open
them straight from here. Grade and schedule files stay on My Board, not here.
"""
import math
import re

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
    if "docs.google.com" in url or "drive.google.com" in url:
        return "Google"
    extension = url.rsplit(".", 1)[-1] if "/storage/" in url else ""
    return {"pdf": "PDF", "ppt": "Slides", "pptx": "Slides", "doc": "Word", "docx": "Word",
            "xlsx": "Excel", "zip": "ZIP", "rar": "ZIP", "mp4": "Video", "ipynb": "Notebook",
            "py": "Code"}.get(extension, "Link")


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


def study_pace(remaining, final, today):
    """How many items a day to finish before the revision days, or None without a final date."""
    if not final or not remaining:
        return None
    study_days = max(1, (final.date - today).days - REVISION_DAYS)
    return math.ceil(remaining / study_days)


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
        todo = [f for section in sections for f in section["items"] if not f.done_at]
        pace = study_pace(len(todo), final, today)
        cards.append({
            "subject": subject,
            "title": names.get(subject.course.code) if subject.course_id else None,
            "sections": sections,
            "done": finished,
            "total": len(files),
            "percent": round(100 * finished / len(files)),
            "final": final,
            "practical": course_exams.get(ExamSlot.Kind.PRACTICAL),
            "days_left": (final.date - today).days if final else None,
            "pace": pace,
            "today": todo[:pace] if pace else todo[:1],
        })
    # Nearest final first; finished subjects and subjects without a date go last.
    cards.sort(key=lambda c: (c["percent"] == 100, c["final"] is None,
                              c["final"].date if c["final"] else None, (c["title"] or c["subject"].name).lower()))
    total = sum(c["total"] for c in cards)
    finished = sum(c["done"] for c in cards)
    return {
        "profile": profile,
        "cards": cards,
        "done": finished,
        "total": total,
        "percent": round(100 * finished / total) if total else 0,
    }
