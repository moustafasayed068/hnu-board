"""E-books import: the third write path outside Django Admin (see PLAN.md, "My Board").

ebooks-worker/ (GitHub Actions, once an hour) asks what the board already knows, reads only
what changed on e-books.hnu.edu.eg and posts the new files here. Same INGEST_TOKEN as the
WhatsApp import: with no token set, both URLs return 404.
"""
import json
import re

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .ingest import check_token
from .models import AcademicYear, Course, EbookFile, EbookSubject, Program, StudentRecord, validate_http_url

STUDENT_CODE = re.compile(r"^9\d{8}$")
MAX_FILES = 50
MAX_RECORDS = 5000  # per file
MAX_CELLS = 15


@require_GET
def ebooks_state(request):
    """Section counts per subject and the keys of every file already read."""
    if not check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    counts = {str(s.subject_id): s.counts for s in EbookSubject.objects.all()}
    known = list(EbookFile.objects.values_list("key", flat=True))
    # No material listed yet (first run after the Study plan was added): ask for a full scan once.
    full = bool(counts) and not EbookFile.objects.filter(kind=EbookFile.Kind.MATERIAL).exists()
    return JsonResponse({"counts": counts, "known": known, "full": full})


@csrf_exempt  # called by the worker, not a browser; the token replaces CSRF protection
@require_POST
def ebooks_ingest(request):
    """Save subjects (with their new counts) and new files with their student rows."""
    if not check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        data = json.loads(request.body)
        subjects = list(data.get("subjects") or [])
        files = list(data.get("files") or [])[:MAX_FILES]
    except (ValueError, TypeError):
        return JsonResponse({"error": "bad json"}, status=400)

    level = AcademicYear.objects.filter(number=data.get("level") or 0).first()
    program = Program.objects.filter(slug=data.get("program") or "").first()
    now = timezone.now()
    saved_files = saved_records = 0
    with transaction.atomic():
        for item in subjects:
            subject = subject_for(item.get("id"), item.get("name"), level, program)
            if subject:
                subject.counts = {str(k): int(v) for k, v in (item.get("counts") or {}).items()}
                subject.checked_at = now
                subject.save()
        for item in files:
            count = save_file(item, level, program)
            if count is not None:
                saved_files += 1
                saved_records += count
    return JsonResponse({"files": saved_files, "records": saved_records})


def platform_course(name):
    """The board course for a platform subject name, from "platform_names" in board/timetables/*.json."""
    from pathlib import Path

    for path in sorted((Path(__file__).parent / "timetables").glob("*.json")):
        code = json.loads(path.read_text(encoding="utf-8")).get("platform_names", {}).get(name)
        if code:
            return Course.objects.filter(code=code).first()
    return None


def subject_for(subject_id, name, level, program):
    """The subject row, created on first sight. Level and program come from the account."""
    try:
        subject_id = int(subject_id)
    except (TypeError, ValueError):
        return None
    subject, created = EbookSubject.objects.get_or_create(
        subject_id=subject_id, defaults={"name": str(name or subject_id)[:200]}
    )
    if name and subject.name != name:
        subject.name = str(name)[:200]
    if created or subject.level is None:
        subject.level, subject.program = level, program
    if subject.course_id is None and subject.name:
        subject.course = platform_course(subject.name)
    subject.save()
    return subject


def save_file(item, level, program):
    """Store one file and its rows. None when it is invalid or already stored."""
    key = str(item.get("key") or "")[:120]
    url = str(item.get("url") or "")
    if not key or EbookFile.objects.filter(key=key).exists():
        return None
    try:
        validate_http_url(url)
    except Exception:
        return None
    subject = subject_for(item.get("subject_id"), None, level, program)
    if subject is None:
        return None
    kind = item.get("kind") if item.get("kind") in EbookFile.Kind.values else EbookFile.Kind.LIST
    file = EbookFile.objects.create(
        key=key, subject=subject, section=int(item.get("section") or 0),
        title=str(item.get("title") or "File")[:200], url=url[:500], kind=kind,
        note=str(item.get("note") or "")[:1000],
    )
    records = []
    for record in (item.get("records") or [])[:MAX_RECORDS]:
        if not isinstance(record, dict):
            continue
        code = str(record.get("code") or "")
        if not STUDENT_CODE.match(code):
            continue
        cells = [
            [str(cell[0])[:120], str(cell[1])[:120]]
            for cell in (record.get("cells") or [])[:MAX_CELLS]
            if isinstance(cell, (list, tuple)) and len(cell) == 2
        ]
        records.append(StudentRecord(file=file, student_code=code, cells=cells))
    StudentRecord.objects.bulk_create(records)
    return len(records)
