from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

# Blocks javascript:, data:, ftp: and anything else that is not a normal web link.
validate_http_url = URLValidator(schemes=["http", "https"])


def current_semester():
    """1 (fall) or 2 (spring). Set DJANGO_CURRENT_SEMESTER to override the calendar guess."""
    if settings.CURRENT_SEMESTER in ("1", "2"):
        return int(settings.CURRENT_SEMESTER)
    # ponytail: guessed from the month (Sep-Jan = 1, Feb-Aug = 2); summer term counts as 2.
    # Set the env var when the real term dates differ.
    return 1 if timezone.localdate().month in (9, 10, 11, 12, 1) else 2


class AcademicYear(models.Model):
    """A level (1-4). Students know these as "Level N"."""

    number = models.PositiveSmallIntegerField(unique=True)
    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["number"]
        verbose_name = "level"

    def __str__(self):
        return self.name


class Program(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True, help_text="Used in URLs: ?program=ds")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class CourseQuerySet(models.QuerySet):
    def offered_to(self, program):
        """Courses of this program, plus common courses (no programs set)."""
        return self.filter(Q(programs=program) | Q(programs__isnull=True))

    def current(self):
        """Courses taught this semester: the only ones students can pick."""
        return self.filter(semester=current_semester())


class Course(models.Model):
    class Semester(models.IntegerChoices):
        FIRST = 1, "First semester"
        SECOND = 2, "Second semester"

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=200)
    year = models.ForeignKey(
        AcademicYear, on_delete=models.PROTECT, related_name="courses", verbose_name="level"
    )
    semester = models.PositiveSmallIntegerField(choices=Semester.choices, default=Semester.FIRST)
    programs = models.ManyToManyField(
        Program,
        blank=True,
        related_name="courses",
        help_text="Leave empty for a common course shared by every program.",
    )

    objects = CourseQuerySet.as_manager()

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"


class PostQuerySet(models.QuerySet):
    def published(self):
        """Posts whose publication date has arrived."""
        return self.filter(published_at__lte=timezone.now())

    def visible_to(self, year, program):
        """Published posts a student of this level and program should see this semester."""
        # A subquery of course ids (not a join) so a shared course never duplicates a post.
        courses = Course.objects.current().offered_to(program).values("pk")
        return self.published().filter(
            Q(program=program) | Q(program__isnull=True),
            Q(course__isnull=True) | Q(course__in=courses),
            year=year,
        )


class Post(models.Model):
    """An assignment or an announcement. One table so the "All" feed is one query."""

    class Kind(models.TextChoices):
        ASSIGNMENT = "assignment", "Assignment"
        ANNOUNCEMENT = "announcement", "Announcement"

    DUE_SOON_WINDOW = timedelta(days=3)

    kind = models.CharField(max_length=12, choices=Kind.choices)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    year = models.ForeignKey(
        AcademicYear,
        on_delete=models.PROTECT,
        related_name="posts",
        verbose_name="level",
        blank=True,
        help_text="Taken from the course if left empty.",
    )
    program = models.ForeignKey(
        Program,
        on_delete=models.PROTECT,
        related_name="posts",
        null=True,
        blank=True,
        help_text="Leave empty to reach the whole level.",
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        related_name="posts",
        null=True,
        blank=True,
        help_text="Required for assignments.",
    )
    resource_url = models.URLField(blank=True, validators=[validate_http_url])
    submission_url = models.URLField(blank=True, validators=[validate_http_url])
    deadline = models.DateTimeField(null=True, blank=True, help_text="Required for assignments.")
    published_at = models.DateTimeField(
        default=timezone.now, help_text="A future date hides the post until then."
    )
    notes = models.TextField(blank=True, help_text="Extra instructions shown under the post.")
    # Set only by the WhatsApp import (board/ingest.py) so a message is never imported twice.
    source_id = models.CharField(max_length=200, unique=True, null=True, blank=True, editable=False)
    # Fingerprint of the original message text (board/ingest.py text_fingerprint), so the same
    # post arriving from WhatsApp and from a Telegram forward is published only once.
    text_hash = models.CharField(max_length=64, null=True, blank=True, editable=False, db_index=True)
    # Set by PostAdmin.save_model, never by a form. PROTECT: deactivate TAs, don't delete them.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="posts", editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PostQuerySet.as_manager()

    class Meta:
        ordering = ["-published_at"]
        indexes = [
            models.Index(fields=["year", "-published_at"]),  # Recent posts feed
            models.Index(fields=["year", "deadline"]),  # Due-soon list
        ]
        constraints = [
            models.CheckConstraint(
                condition=~Q(kind="assignment")
                | (Q(course__isnull=False) & Q(deadline__isnull=False)),
                name="assignment_needs_course_and_deadline",
            )
        ]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("board:post_detail", args=[self.pk])

    def clean(self):
        errors = {}
        if self.course_id:
            if not self.year_id:
                self.year = self.course.year
            elif self.year_id != self.course.year_id:
                errors["year"] = "This course belongs to a different level."
            course_programs = self.course.programs.all()
            if self.program_id and course_programs and self.program not in course_programs:
                errors["program"] = "This course is not offered to that program."
        elif not self.year_id:
            errors["year"] = "Choose a level, or a course to take the level from."

        if self.kind == self.Kind.ASSIGNMENT:
            if not self.course_id:
                errors["course"] = "An assignment needs a course."
            if not self.deadline:
                errors["deadline"] = "An assignment needs a deadline."
        if self.deadline and self.published_at and self.deadline < self.published_at:
            errors["deadline"] = "The deadline cannot be before the publication date."

        if errors:
            raise ValidationError(errors)

    @property
    def is_assignment(self):
        return self.kind == self.Kind.ASSIGNMENT

    @property
    def is_overdue(self):
        return self.deadline is not None and self.deadline < timezone.now()

    @property
    def is_due_soon(self):
        if self.deadline is None:
            return False
        now = timezone.now()
        return now <= self.deadline <= now + self.DUE_SOON_WINDOW

    @property
    def was_edited(self):
        """True if the post changed after it was created (shows "Updated ...")."""
        return self.updated_at - self.created_at > timedelta(minutes=1)


class SiteNotice(models.Model):
    """A "What's new" banner at the top of every page, e.g. a new feature or a site change.

    Only the newest active notice is shown. Students can close it; a new notice shows again.
    """

    text = models.CharField(max_length=300, help_text="One or two short sentences.")
    link = models.URLField(blank=True, validators=[validate_http_url], help_text="Optional \"Read more\" link.")
    is_active = models.BooleanField(default=True, help_text="Untick to hide it.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "site notice"

    def __str__(self):
        return self.text[:60]

    @classmethod
    def current(cls):
        return cls.objects.filter(is_active=True).first()


# --- My Board: files read from the e-books platform by ebooks-worker/ (see PLAN.md) ---


class EbookSubject(models.Model):
    """A subject on e-books.hnu.edu.eg, with how many items each section had at the last check."""

    subject_id = models.PositiveIntegerField(unique=True, help_text="The number in the platform's URL.")
    name = models.CharField(max_length=200)
    level = models.ForeignKey(AcademicYear, on_delete=models.SET_NULL, null=True, blank=True)
    program = models.ForeignKey(Program, on_delete=models.SET_NULL, null=True, blank=True)
    course = models.ForeignKey(
        "Course", on_delete=models.SET_NULL, null=True, blank=True,
        help_text="The board course this platform subject is, so quiz files can be matched with board posts.",
    )
    counts = models.JSONField(default=dict, blank=True, help_text='e.g. {"2": 6, "5": 29}')
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "e-books subject"

    def __str__(self):
        return self.name


class EbookFile(models.Model):
    """One file (PDF, Excel, Google Sheet) seen on the platform. Read once, never again."""

    class Kind(models.TextChoices):
        GRADES = "grades", "Grades"
        SCHEDULE = "schedule", "Schedule"
        LIST = "list", "Other list"
        MATERIAL = "material", "Material (slides, video, link)"

    key = models.CharField(max_length=120, unique=True, help_text="storage:<id>, gsheet:<id> or gdrive:<id>")
    subject = models.ForeignKey(EbookSubject, on_delete=models.CASCADE, related_name="files")
    section = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200)
    url = models.URLField(max_length=500, validators=[validate_http_url])
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.LIST)
    note = models.TextField(blank=True, help_text="The card's text on the platform (often the date of an online lecture).")
    is_hidden = models.BooleanField(default=False, help_text="Tick to hide it from students (wrong file, wrong data).")
    out_of = models.FloatField(
        null=True, blank=True, verbose_name="full mark",
        help_text="Grades files: the full mark of the score (e.g. 20), or of the file's whole total when it has "
                  "several columns (quiz + assignments + midterm), when the file doesn't show it. "
                  "Used for the subject totals on My Board.",
    )
    found_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-found_at"]
        verbose_name = "e-books file"

    def __str__(self):
        return self.title


class StudentRecord(models.Model):
    """One table row about one student, e.g. [["ID", "931230306"], ["Score[20]", "17.33"]]."""

    file = models.ForeignKey(EbookFile, on_delete=models.CASCADE, related_name="records")
    student_code = models.CharField(max_length=9, db_index=True)
    cells = models.JSONField(default=list)
    # A reviewed re-import is a separate layer; the original cells remain unchanged.
    reparsed_cells = models.JSONField(null=True, blank=True, editable=False)

    @property
    def effective_cells(self):
        return self.reparsed_cells if self.reparsed_cells is not None else self.cells

    class Meta:
        ordering = ["file", "pk"]

    def __str__(self):
        return f"{self.student_code} in {self.file}"


class StudyMark(models.Model):
    """A student ticked "done" on one lecture or file on their Materials page."""

    student_code = models.CharField(max_length=9, db_index=True)
    file = models.ForeignKey(EbookFile, on_delete=models.CASCADE, related_name="study_marks")
    done_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["student_code", "file"], name="one_mark_per_file")]

    def __str__(self):
        return f"{self.student_code} done {self.file}"


class LoginCode(models.Model):
    """A one-time code emailed to a student's university address to open their My Board page."""

    student_code = models.CharField(max_length=9, db_index=True)
    email = models.EmailField()
    code_hash = models.CharField(max_length=64, blank=True)
    covered = models.BooleanField(
        default=True, help_text="False: no file holds this code yet, so no email was sent (level not covered)."
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    used = models.BooleanField(default=False)
    cleared = models.BooleanField(
        default=False, help_text="Reset by an admin: no longer counts toward the limits, and can't be used to log in."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.student_code} at {self.created_at:%Y-%m-%d %H:%M}"

    @property
    def status(self):
        if not self.covered:
            return "not covered"
        if self.used:
            return "logged in"
        return "reset" if self.cleared else "code sent"


class ClassSlot(models.Model):
    """One weekly lecture or section in the faculty timetable (load_timetable command)."""

    class Day(models.IntegerChoices):
        SAT = 0, "Sat"
        SUN = 1, "Sun"
        MON = 2, "Mon"
        TUE = 3, "Tue"
        WED = 4, "Wed"
        THU = 5, "Thu"

    level = models.ForeignKey(AcademicYear, on_delete=models.CASCADE)
    program = models.ForeignKey(Program, on_delete=models.CASCADE)
    group = models.PositiveSmallIntegerField()
    section = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Empty = a lecture for the whole group.")
    course_code = models.CharField(max_length=20)
    label = models.CharField(max_length=40, blank=True, help_text="Short course name shown in the grid.")
    day = models.PositiveSmallIntegerField(choices=Day.choices)
    starts = models.TimeField()
    ends = models.TimeField()
    room = models.CharField(max_length=40, blank=True)
    teacher = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["day", "starts"]
        verbose_name = "timetable slot"

    def __str__(self):
        return f"{self.course_code} {self.get_day_display()} {self.starts:%H:%M}"

    @property
    def is_lecture(self):
        return self.section is None


class ExamSlot(models.Model):
    """A practical or final exam for a level + program (load_timetable command)."""

    class Kind(models.TextChoices):
        PRACTICAL = "practical", "Practical exam"
        FINAL = "final", "Final exam"

    level = models.ForeignKey(AcademicYear, on_delete=models.CASCADE)
    program = models.ForeignKey(Program, on_delete=models.CASCADE)
    course_code = models.CharField(max_length=20)
    label = models.CharField(max_length=40, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    date = models.DateField()
    starts = models.TimeField(null=True, blank=True)
    ends = models.TimeField(null=True, blank=True)
    room = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["date", "starts"]
        verbose_name = "exam"

    def __str__(self):
        return f"{self.get_kind_display()} {self.course_code} {self.date}"
