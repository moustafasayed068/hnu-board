"""Apply reviewed PDF extraction to an existing grade file, preserving its original rows."""
import json
import re
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from board.models import EbookFile, StudentRecord

# Source files examined independently. Refuse a different revision or incomplete export.
VERIFIED_SOURCES = {
    "storage:38574": (
        "e4385551efcef86b9d55b9d196ba3b1266d1cc601f4e0bfc3d1143c83e21f2fc",
        466, {"Quiz out of 5", "Week 1 out of 1", "Week 2 out of 1", "Assignments Bonus out of 2"},
    ),
    "storage:38473": (
        "03d24c7c68e09275bee920797f4a1770d33e44c341cf9fa7f15dc281c066b4b7",
        418, {"Class Work (40)"},
    ),
}


class Command(BaseCommand):
    help = "Dry-run by default. --apply stores corrected cells separately from original cells."

    def add_arguments(self, parser):
        parser.add_argument("export", type=Path)
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        payload = json.loads(options["export"].read_text(encoding="utf-8"))
        key = payload.get("key")
        if key not in VERIFIED_SOURCES:
            raise CommandError("File has no verified repair rule")
        digest, expected, required = VERIFIED_SOURCES[key]
        rows = payload.get("records", [])
        if payload.get("sha256") != digest or len(rows) != expected:
            raise CommandError("Source hash or row count mismatch")
        corrections = {}
        for row in rows:
            code, cells = row["code"], row["cells"]
            if not re.fullmatch(r"9\d{8}", code) or code in corrections:
                raise CommandError("Invalid or duplicate student code")
            if not isinstance(cells, list) or any(
                not isinstance(c, list) or len(c) != 2 or not all(isinstance(v, str) for v in c)
                for c in cells
            ):
                raise CommandError("Malformed cells")
            by_header = dict(cells)
            if len(by_header) != len(cells) or not required.issubset(by_header):
                raise CommandError("Incomplete or repeated headers")
            for h in required:
                value = by_header[h]
                if value == "N/A" and h == "Quiz out of 5":
                    continue
                if not re.fullmatch(r"\d+(?:\.\d+)?", value):
                    raise CommandError("Invalid grade cell")
                cap = int(re.search(r"(\d+)\)?$", h).group(1))
                if not 0 <= float(value) <= cap:
                    raise CommandError("Grade outside source limits")
            if key == "storage:38574" and (
                float(by_header["Week 1 out of 1"]) + float(by_header["Week 2 out of 1"])
                != float(by_header["Assignments Bonus out of 2"])
            ):
                raise CommandError("Bonus breakdown does not reconcile")
            corrections[code] = cells
        file = EbookFile.objects.select_for_update().filter(key=key, kind=EbookFile.Kind.GRADES).first()
        if file is None:
            raise CommandError("Existing grade file not found")
        existing = list(StudentRecord.objects.select_for_update().filter(file=file))
        if len(existing) != expected or {r.student_code for r in existing} != set(corrections):
            raise CommandError("Stored and extracted student sets differ; no rows changed")
        changed = []
        for row in existing:
            cells = corrections[row.student_code]
            if row.reparsed_cells is not None and row.reparsed_cells != cells:
                raise CommandError("Different prior repair exists; no rows changed")
            if row.reparsed_cells != cells:
                row.reparsed_cells = cells
                changed.append(row)
        if options["apply"]:
            StudentRecord.objects.bulk_update(changed, ["reparsed_cells"])
        self.stdout.write(f"{'Applied' if options['apply'] else 'Dry run'}: {len(changed)} corrected layers; {len(existing)} original rows preserved.")
