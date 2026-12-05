"""Load a level's weekly timetable and exam dates from a JSON file (board/timetables/).

    python manage.py load_timetable board/timetables/ds_level4_fall2026.json

The file replaces every slot and exam of its level + program, so fix mistakes in the
file and load it again. Times are written the faculty's way: "8-10", "12-2", "2-4".
"""
import json
from datetime import date, time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from board.models import AcademicYear, ClassSlot, Course, EbookSubject, ExamSlot, Program

DAYS = {"sat": 0, "sun": 1, "mon": 2, "tue": 3, "wed": 4, "thu": 5}


def hour(value):
    """Faculty hours run 8 AM to 6 PM, so "2" means 14:00."""
    value = int(value)
    return time(value + 12 if value < 8 else value)


def time_range(text):
    start, end = text.split("-")
    return hour(start), hour(end)


class Command(BaseCommand):
    help = "Load a weekly timetable and exam dates from a JSON file."

    def add_arguments(self, parser):
        parser.add_argument("path")

    @transaction.atomic
    def handle(self, path, **options):
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        try:
            level = AcademicYear.objects.get(number=data["level"])
            program = Program.objects.get(slug=data["program"])
        except (AcademicYear.DoesNotExist, Program.DoesNotExist) as error:
            raise CommandError(f"Unknown level or program: {error}")

        labels = data.get("short_names", {})
        ClassSlot.objects.filter(level=level, program=program).delete()
        ExamSlot.objects.filter(level=level, program=program).delete()
        for slot in data.get("slots", []):
            starts, ends = time_range(slot["time"])
            ClassSlot.objects.create(
                level=level, program=program, group=slot["group"], section=slot.get("section"),
                course_code=slot["course"], label=labels.get(slot["course"], ""), day=DAYS[slot["day"]], starts=starts, ends=ends,
                room=slot.get("room", ""), teacher=slot.get("who", ""),
            )
        for exam in data.get("exams", []):
            starts, ends = time_range(exam["time"]) if exam.get("time") else (None, None)
            ExamSlot.objects.create(
                level=level, program=program, course_code=exam["course"], label=labels.get(exam["course"], ""),
                kind=exam["kind"],
                date=date.fromisoformat(exam["date"]), starts=starts, ends=ends, room=exam.get("room", ""),
            )
        # Platform subject names (Arabic, from e-books) -> board courses, for matching quiz
        # files with board posts. Subjects the worker hasn't seen yet are linked when it does.
        settings_links = 0
        for name, code in data.get("platform_names", {}).items():
            course = Course.objects.filter(code=code).first()
            settings_links += EbookSubject.objects.filter(name=name).update(course=course)
        self.stdout.write(self.style.SUCCESS(
            f"Loaded {len(data.get('slots', []))} timetable slots and {len(data.get('exams', []))} exams "
            f"for {level} · {program}."
        ))
