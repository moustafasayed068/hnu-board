"""Add study items that are not on the e-books platform (e.g. a TA's Google Drive folders).

    python manage.py load_materials board/materials_extra/rl_sections_fall2026.json

The file names the platform subject_id, the section they belong under (5 = Lectures & sections)
and a list of {"title", "url"}. Loading it again updates titles and adds new items; nothing
is duplicated, and students' ticks are kept.
"""
import hashlib
import json

from django.core.management.base import BaseCommand, CommandError

from board.models import EbookFile, EbookSubject, validate_http_url


class Command(BaseCommand):
    help = "Add study items from a JSON file to a subject's Study plan."

    def add_arguments(self, parser):
        parser.add_argument("path")

    def handle(self, *args, path, **options):
        try:
            with open(path, encoding="utf-8") as file:
                data = json.load(file)
        except (OSError, ValueError) as error:
            raise CommandError(f"Can't read {path}: {error}")
        subject = EbookSubject.objects.filter(subject_id=data.get("subject_id")).first()
        if subject is None:
            raise CommandError(f"No subject {data.get('subject_id')}: run the e-books worker first.")
        added = updated = 0
        for item in data.get("items", []):
            validate_http_url(item["url"])
            key = "manual:" + hashlib.sha1(item["url"].encode()).hexdigest()[:24]
            _, created = EbookFile.objects.update_or_create(key=key, defaults={
                "subject": subject, "section": int(data.get("section", 5)), "title": item["title"][:200],
                "url": item["url"], "kind": EbookFile.Kind.MATERIAL,
            })
            added += created
            updated += not created
        self.stdout.write(self.style.SUCCESS(f"{subject.name}: {added} added, {updated} updated."))
