import re
from pathlib import Path

from django.core import mail
from django.test import override_settings
from django.urls import reverse

from board.models import EbookFile, EbookSubject, StudentRecord
from board.summaries import catalog, describe

from .base import BoardTestCase

CODE = "931230306"
EMAIL = "Mostafa.Ammar.1230306@cit.hnu.edu.eg"


class DescribeTests(BoardTestCase):
    def label(self, name):
        path = Path(__file__).parent / "fake.pdf"
        path.write_bytes(b"%PDF")
        try:
            renamed = path.rename(path.with_name(name))
            info = describe(renamed)
        finally:
            for p in path.parent.glob("*.pdf"):
                p.unlink()
        return info["label"], info["topic"]

    def test_labels_and_topics_come_from_the_name(self):
        self.assertEqual(self.label("Spark - Lecture 4 (Part 2) Key-Value Operations.pdf"),
                         ("Lecture 4 · Part 2", "Key-Value Operations"))
        self.assertEqual(self.label("Data Wrangling - Lecture 6 Text Mining (Part 2).pdf"),
                         ("Lecture 6 · Part 2", "Text Mining"))
        self.assertEqual(self.label("Problem Solving - Chapter 1 Business Communication.pdf"),
                         ("Chapter 1", "Business Communication"))
        self.assertEqual(self.label("Spark Course - Apache NiFi.pdf"), ("Extra", "Apache NiFi"))

    def test_lectures_are_in_number_order(self):
        spark = next(s for s in catalog() if s["slug"] == "spark")
        labels = [f["label"] for f in spark["files"]]
        self.assertLess(labels.index("Lecture 1"), labels.index("Lectures 2-3 · Part 1"))
        self.assertLess(labels.index("Lecture 8 · Part 2"), labels.index("Lecture 10 · Part 1"))


class SummariesPageTests(BoardTestCase):
    def log_in(self):
        session = self.client.session
        session["my_board_code"] = CODE
        session.save()

    def first_file_url(self):
        subject = catalog()[0]
        return reverse("board:me_summary_file", args=[subject["slug"], subject["files"][0]["slug"]])

    def test_page_and_files_need_login(self):
        self.assertRedirects(self.client.get(reverse("board:me_summaries")), reverse("board:me_login"),
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get(self.first_file_url()), reverse("board:me_login"),
                             fetch_redirect_response=False)

    def test_logged_in_student_sees_every_subject_and_opens_a_pdf(self):
        self.log_in()
        page = self.client.get(reverse("board:me_summaries"))
        for subject in catalog():
            self.assertContains(page, subject["title"].replace("&", "&amp;"))
        response = self.client.get(self.first_file_url())
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF"))

    def test_unknown_or_sneaky_names_are_404(self):
        self.log_in()
        self.assertEqual(self.client.get(reverse("board:me_summary_file", args=["rl", "nope"])).status_code, 404)
        self.assertEqual(self.client.get("/me/summaries/rl/..%2F..%2Fsettings.pdf").status_code, 404)


class PromoCardTests(BoardTestCase):
    def test_visitors_see_the_card_on_public_pages(self):
        page = self.client.get(reverse("board:list"))
        self.assertContains(page, "data-promo=")
        self.assertContains(page, f'{reverse("board:me_login")}?next=summaries')

    def test_not_for_logged_in_students_or_my_board_pages(self):
        self.assertNotContains(self.client.get(reverse("board:me_login")), "data-promo=")
        session = self.client.session
        session["my_board_code"] = CODE
        session.save()
        self.assertNotContains(self.client.get(reverse("board:list")), "data-promo=")


@override_settings(MY_BOARD_ENABLED=True, STUDENT_EMAIL_DOMAIN="cit.hnu.edu.eg",
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class LoginReturnsToSummariesTests(BoardTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        subject = EbookSubject.objects.create(subject_id=1, name="RL")
        file = EbookFile.objects.create(key="storage:1", subject=subject, section=5, title="Grades",
                                        url="https://e-books.hnu.edu.eg/storage/1/a.pdf", kind="grades")
        StudentRecord.objects.create(file=file, student_code=CODE, cells=[["ID", CODE]])

    def test_card_link_leads_back_to_summaries_after_login(self):
        self.client.get(reverse("board:me_login") + "?next=summaries")
        self.client.post(reverse("board:me_login"), {"student_code": CODE, "email": EMAIL})
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(reverse("board:me_verify"), {"code": code})
        self.assertRedirects(response, reverse("board:me_summaries"))

    def test_unknown_next_is_ignored(self):
        self.client.get(reverse("board:me_login") + "?next=https://evil.example")
        self.client.post(reverse("board:me_login"), {"student_code": CODE, "email": EMAIL})
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        self.assertRedirects(self.client.post(reverse("board:me_verify"), {"code": code}), reverse("board:me"))
