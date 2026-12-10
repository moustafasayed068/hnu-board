"""My Board > Summaries: lecture explanations (PDF) the owner wrote, one file per lecture or part.

The PDFs live in `board/summary_files/<folder>/` and are committed to the repo, so a `git pull`
publishes new ones. They are not static files: only a logged-in student can open them, so they
are served through `summary_file` after the same login check as the rest of My Board.

To add a summary: drop the PDF in its subject folder, named "<Subject> - Lecture 3 Topic.pdf"
(or "Chapter 2 (Part 1) Topic"). Order and labels come from the file name. A new subject also
needs a line in SUBJECTS.
"""
import re
from functools import lru_cache
from pathlib import Path

from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_safe

FILES_DIR = Path(__file__).resolve().parent / "summary_files"

# (folder, URL slug, title shown on the page)
SUBJECTS = [
    ("RL", "rl", "Reinforcement Learning"),
    ("Spark", "spark", "Hadoop & Spark"),
    ("DW", "dw", "Data Wrangling"),
    ("KBM", "kbm", "Knowledge Base Management"),
    ("IM", "im", "Information Modeling"),
    ("PS", "ps", "Problem Solving"),
]

LABEL = re.compile(r"^(?P<unit>(?:Lectures?|Chapter)\s+[\d-]+)?\s*(?:\(Part\s+(?P<part>\d+)\))?\s*(?P<topic>.*)$")


def describe(path):
    """'Spark - Lecture 4 (Part 2) Key-Value Operations.pdf' -> label, topic and a sort key."""
    name = path.stem.split(" - ", 1)[1] if " - " in path.stem else path.stem
    match = LABEL.match(name)
    unit, part, topic = match["unit"], match["part"], match["topic"].strip()
    # "Lecture 6 Text Mining (Part 2)": the part can also come after the topic.
    tail = re.search(r"\s*\(Part\s+(\d+)\)$", topic)
    if tail and not part:
        part, topic = tail[1], topic[: tail.start()]
    label = " · ".join(filter(None, [unit, f"Part {part}" if part else None])) or "Extra"
    number = re.search(r"\d+", unit or "")
    order = (int(number[0]) if number else 999, int(part or 0), topic.lower())
    return {"label": label, "topic": topic or name, "order": order, "slug": slugify(path.stem),
            "size_kb": round(path.stat().st_size / 1024)}


@lru_cache(maxsize=1)
def catalog():
    """All subjects with their summaries, in lecture order. Read once per process."""
    subjects = []
    for folder, slug, title in SUBJECTS:
        files = [dict(describe(p), path=p) for p in (FILES_DIR / folder).glob("*.pdf")]
        if files:
            files.sort(key=lambda f: f["order"])
            subjects.append({"slug": slug, "title": title, "files": files})
    return subjects


def find(subject_slug, file_slug):
    for subject in catalog():
        if subject["slug"] == subject_slug:
            for item in subject["files"]:
                if item["slug"] == file_slug:
                    return item
    raise Http404


@require_safe
def summaries_page(request):
    from .me import logged_in_code, remember_next

    code = logged_in_code(request)
    if not code:
        remember_next(request, "summaries")
        return redirect("board:me_login")
    subjects = catalog()
    return render(request, "board/me_summaries.html", {
        "student_code": code, "subjects": subjects, "total": sum(len(s["files"]) for s in subjects),
    })


@require_safe
def summary_file(request, subject, slug):
    from .me import logged_in_code

    if not logged_in_code(request):
        return redirect("board:me_login")
    item = find(subject, slug)
    # Opens in the browser's PDF viewer; the download button there keeps the real file name.
    return FileResponse(item["path"].open("rb"), content_type="application/pdf",
                        filename=item["path"].name, as_attachment=False)
