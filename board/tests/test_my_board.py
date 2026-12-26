import io
import json
import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from board.models import EbookFile, EbookSubject, LoginCode, StudentRecord

from .base import BoardTestCase

TOKEN = "test-token"
CODE = "931230306"
EMAIL = "Mostafa.Ammar.1230306@cit.hnu.edu.eg"


def grades_file(key="storage:37219", code=CODE, score="17.33"):
    return {
        "key": key, "subject_id": 67451, "section": 5, "title": "Midterm Grades",
        "url": f"https://e-books.hnu.edu.eg/storage/{key.split(':')[1]}/Midterm-Grades.pdf",
        "kind": "grades",
        "records": [
            {"code": code, "cells": [["ID", code], ["Score[20]", score]]},
            {"code": "931230307", "cells": [["ID", "931230307"], ["Score[20]", "12"]]},
        ],
    }


@override_settings(INGEST_TOKEN=TOKEN)
class EbooksIngestTests(BoardTestCase):
    def post(self, payload, token=TOKEN):
        return self.client.post(reverse("board:ebooks_ingest"), json.dumps(payload),
                                content_type="application/json", headers={"X-Ingest-Token": token})

    def test_wrong_token_is_rejected(self):
        self.assertEqual(self.post({"files": [grades_file()]}, token="nope").status_code, 403)
        self.assertEqual(self.client.get(reverse("board:ebooks_state")).status_code, 403)
        self.assertFalse(EbookFile.objects.exists())

    def test_state_asks_for_a_full_scan_until_materials_exist(self):
        state = lambda: self.client.get(reverse("board:ebooks_state"), headers={"X-Ingest-Token": TOKEN}).json()
        self.assertFalse(state()["full"])  # nothing stored yet: a normal run reads everything anyway
        self.post({"subjects": [{"id": 1, "name": "RL", "counts": {"5": 1}}], "files": [grades_file()]})
        self.assertTrue(state()["full"])
        self.post({"files": [{"key": "link:1", "subject_id": 1, "section": 4, "title": "Video",
                              "url": "https://youtu.be/abc", "kind": "material", "records": []}]})
        self.assertFalse(state()["full"])

    @override_settings(INGEST_TOKEN="")
    def test_switched_off_without_token(self):
        self.assertEqual(self.post({}, token="").status_code, 404)

    def test_saves_subjects_files_and_rows(self):
        payload = {"level": 3, "program": "ds", "files": [grades_file()],
                   "subjects": [{"id": 67451, "name": "تعزيز التعلم", "counts": {"5": 29, "2": 6}}]}
        response = self.post(payload)
        self.assertEqual(response.json(), {"files": 1, "records": 2})
        subject = EbookSubject.objects.get(subject_id=67451)
        self.assertEqual((subject.name, subject.level, subject.program), ("تعزيز التعلم", self.level3, self.ds))
        self.assertEqual(subject.counts, {"5": 29, "2": 6})
        self.assertEqual(StudentRecord.objects.get(student_code=CODE).cells[1], ["Score[20]", "17.33"])

        state = self.client.get(reverse("board:ebooks_state"), headers={"X-Ingest-Token": TOKEN}).json()
        self.assertEqual(state, {"counts": {"67451": {"5": 29, "2": 6}}, "known": ["storage:37219"], "full": True})

    def test_same_file_is_saved_once(self):
        self.post({"files": [grades_file()]})
        self.assertEqual(self.post({"files": [grades_file()]}).json(), {"files": 0, "records": 0})
        self.assertEqual(StudentRecord.objects.count(), 2)

    def test_bad_rows_and_links_are_dropped(self):
        bad_link = {**grades_file("storage:2"), "url": "javascript:alert(1)"}
        bad_rows = grades_file("storage:3")
        bad_rows["records"] += [{"code": "12345", "cells": []}, "oops", {"code": CODE, "cells": ["x", [1]]}]
        result = self.post({"files": [bad_link, bad_rows]}).json()
        self.assertEqual(result, {"files": 1, "records": 3})
        self.assertEqual(StudentRecord.objects.filter(cells=[]).count(), 1)


@override_settings(MY_BOARD_ENABLED=True, STUDENT_EMAIL_DOMAIN="cit.hnu.edu.eg",
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MyBoardTests(BoardTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        subject = EbookSubject.objects.create(subject_id=67451, name="Reinforcement Learning")
        grades = EbookFile.objects.create(key="storage:1", subject=subject, section=5,
                                          title="Midterm Grades", url="https://e-books.hnu.edu.eg/storage/1/a.pdf",
                                          kind="grades")
        quiz = EbookFile.objects.create(key="storage:2", subject=subject, section=5,
                                        title="Quiz 2 timetable", url="https://e-books.hnu.edu.eg/storage/2/b.pdf",
                                        kind="schedule")
        StudentRecord.objects.create(file=grades, student_code=CODE, cells=[["ID", CODE], ["Score[20]", "17.33"]])
        StudentRecord.objects.create(file=grades, student_code="931230307", cells=[["ID", "931230307"], ["Score[20]", "12"]])
        StudentRecord.objects.create(file=quiz, student_code=CODE, cells=[["Quiz Time", "14:00 - 14:15"], ["Day", "Tuesday"]])

    def login(self, code=CODE, email=EMAIL):
        return self.client.post(reverse("board:me_login"), {"student_code": code, "email": email})

    def emailed_code(self):
        return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)

    def test_page_needs_login(self):
        self.assertRedirects(self.client.get(reverse("board:me")), reverse("board:me_login"))

    def test_full_login_shows_only_my_rows(self):
        response = self.login()
        self.assertRedirects(response, reverse("board:me_verify"))
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        response = self.client.post(reverse("board:me_verify"), {"code": self.emailed_code()})
        self.assertRedirects(response, reverse("board:me"))
        page = self.client.get(reverse("board:me"))
        self.assertContains(page, "17.33")
        self.assertContains(page, "2:00 PM")
        self.assertNotContains(page, "931230307")
        self.assertNotContains(page, ">12<")

    def test_email_must_belong_to_the_code(self):
        for email in ["someone.1230307@cit.hnu.edu.eg", "Mostafa.Ammar.1230306@gmail.com", "x1230306@cit.hnu.edu.eg.evil.com"]:
            response = self.login(email=email)
            self.assertEqual(response.status_code, 200, email)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(MY_BOARD_EXTRA_EMAILS={CODE: "friend@gmail.com"})
    def test_owner_can_allow_one_outside_email(self):
        self.assertRedirects(self.login(email="Friend@Gmail.com"), reverse("board:me_verify"))
        self.assertEqual(mail.outbox[0].to, ["Friend@Gmail.com"])
        self.login(code="931230307", email="friend@gmail.com")  # only for that code
        self.assertEqual(len(mail.outbox), 1)

    def test_code_not_in_any_file_gets_the_contact_message(self):
        response = self.login(code="931250999", email="a.b.1250999@cit.hnu.edu.eg")
        self.assertContains(response, "isn't on My Board yet")
        self.assertEqual(len(mail.outbox), 0)

    def test_wrong_code_counts_attempts_then_expires(self):
        self.login()
        right = self.emailed_code()
        wrong = "000000" if right != "000000" else "111111"
        for _ in range(5):
            self.client.post(reverse("board:me_verify"), {"code": wrong})
        response = self.client.post(reverse("board:me_verify"), {"code": right})
        self.assertContains(response, "expired")
        self.assertRedirects(self.client.get(reverse("board:me")), reverse("board:me_login"))

    def test_old_code_is_refused(self):
        self.login()
        LoginCode.objects.update(created_at=timezone.now() - timedelta(minutes=11))
        response = self.client.post(reverse("board:me_verify"), {"code": self.emailed_code()})
        self.assertContains(response, "expired")

    def test_codes_per_hour_are_limited(self):
        for _ in range(4):
            self.client.get(reverse("board:me_login"))
            response = self.login()
        self.assertContains(response, "Too many codes")
        self.assertEqual(len(mail.outbox), 3)

    def test_admin_reset_unblocks_the_student(self):
        for _ in range(3):
            self.client.get(reverse("board:me_login"))
            self.login()
        self.assertContains(self.login(), "Too many codes")
        old_code = self.emailed_code()
        admin = get_user_model().objects.create_superuser("boss_reset", password="pw")
        self.client.force_login(admin)
        changelist = reverse("admin:board_logincode_changelist")
        response = self.client.post(changelist, {
            "action": "reset_login_limits",
            "_selected_action": [LoginCode.objects.filter(student_code=CODE).first().pk],
        }, follow=True)
        self.assertContains(response, "Reset 3 code(s) for 1 student(s)")
        self.assertEqual(LoginCode.objects.filter(student_code=CODE, cleared=True).count(), 3)
        self.assertEqual(LoginCode.objects.first().status, "reset")
        self.client.logout()
        # The old code can't be used any more, but a new one can be asked for and works.
        self.assertRedirects(self.login(), reverse("board:me_verify"))
        self.assertEqual(len(mail.outbox), 4)
        self.assertNotEqual(self.emailed_code(), old_code)
        self.client.post(reverse("board:me_verify"), {"code": self.emailed_code()})
        self.assertEqual(self.client.session.get("my_board_code"), CODE)

    def test_hidden_file_is_not_shown(self):
        EbookFile.objects.filter(kind="grades").update(is_hidden=True)
        self.login()
        self.client.post(reverse("board:me_verify"), {"code": self.emailed_code()})
        self.assertNotContains(self.client.get(reverse("board:me")), "17.33")

    def test_logout(self):
        self.login()
        self.client.post(reverse("board:me_verify"), {"code": self.emailed_code()})
        self.client.post(reverse("board:me_logout"))
        self.assertRedirects(self.client.get(reverse("board:me")), reverse("board:me_login"))

    @override_settings(MY_BOARD_ENABLED=False)
    def test_switched_off_without_email_server(self):
        response = self.login()
        self.assertContains(response, "switched off")
        self.assertEqual(len(mail.outbox), 0)

    def test_ta_cannot_see_student_data_in_admin(self):
        self.client.force_login(self.ta)
        self.assertEqual(self.client.get("/manage/board/ebookfile/").status_code, 403)
        self.assertEqual(self.client.get("/manage/board/logincode/").status_code, 403)

    def test_owner_sees_who_logged_in_and_uncovered_tries(self):
        from django.contrib.auth.models import User

        StudentRecord.objects.create(file=EbookFile.objects.first(), student_code=CODE,
                                     cells=[["Student Name", "Mostafa Ammar"], ["ID", CODE]])
        self.login()
        self.client.post(reverse("board:me_verify"), {"code": self.emailed_code()})
        self.client.post(reverse("board:me_logout"))
        self.login(code="931250999", email="a.b.1250999@cit.hnu.edu.eg")
        self.login(code="931250999", email="a.b.1250999@cit.hnu.edu.eg")
        self.assertEqual(LoginCode.objects.filter(covered=False).count(), 1)  # one row per student

        self.client.force_login(User.objects.create_superuser("boss", password="pw"))
        page = self.client.get("/manage/board/logincode/")
        self.assertContains(page, "1 students logged in, 1 from levels not covered yet")
        self.assertContains(page, "Mostafa Ammar")
        self.assertContains(page, "not covered")


@override_settings(MY_BOARD_ENABLED=True)
class MyBoardPageTests(BoardTestCase):
    """The page itself: profile, week grid, coming up, quiz slots and grades."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from datetime import date, time

        from board.models import AcademicYear, ClassSlot, ExamSlot

        cls.level4 = AcademicYear.objects.create(number=4, name="Level 4")
        subject = EbookSubject.objects.create(subject_id=1, name="تعزيز التعلم", level=cls.level4, program=cls.ds)
        quiz = EbookFile.objects.create(key="storage:10", subject=subject, section=5, title="Quiz 2 Timetable",
                                        url="https://e-books.hnu.edu.eg/storage/10/q.pdf", kind="schedule")
        grades = EbookFile.objects.create(key="storage:11", subject=subject, section=5, title="Midterm Grades",
                                          url="https://e-books.hnu.edu.eg/storage/11/g.pdf", kind="grades")
        StudentRecord.objects.create(file=quiz, student_code=CODE, cells=[
            ["TA", "TA. Eman"], ["Quiz Time", "14:00 - 14:15"], ["Day", "ءاثالثلا"[::-1][::-1]],
            ["Section", "2"], ["Group", "2"], ["Student Name", "رامع ديس كلاملادبع ديس ىفطصم"], ["Student Code", CODE],
        ])
        StudentRecord.objects.create(file=grades, student_code=CODE, cells=[["ID", CODE], ["Score[20]", "17.33"]])
        ClassSlot.objects.create(level=cls.level4, program=cls.ds, group=2, section=None, course_code="DSC 411",
                                 day=5, starts=time(10), ends=time(12), room="A5", teacher="د. غادة ضاحي")
        ClassSlot.objects.create(level=cls.level4, program=cls.ds, group=2, section=2, course_code="DSC 411",
                                 day=4, starts=time(10), ends=time(12), room="B3", teacher="م. أحمد محمد")
        ClassSlot.objects.create(level=cls.level4, program=cls.ds, group=2, section=1, course_code="DSC 411",
                                 day=4, starts=time(8), ends=time(10), room="B3", teacher="other section")
        ClassSlot.objects.create(level=cls.level4, program=cls.ds, group=1, section=None, course_code="DSC 411",
                                 day=1, starts=time(8), ends=time(10), room="Z9", teacher="other group")
        ExamSlot.objects.create(level=cls.level4, program=cls.ds, course_code="DSC 411", kind="final",
                                date=timezone.localdate() + timedelta(days=5), starts=time(15), ends=time(17))

    def setUp(self):
        session = self.client.session
        session["my_board_code"] = CODE
        session.save()

    def test_profile_comes_from_the_files(self):
        from board.my_board import student_profile
        profile = student_profile(CODE)
        self.assertEqual((profile["level"], profile["program"], profile["group"], profile["section"]),
                         (self.level4, self.ds, 2, 2))

    def test_week_has_my_group_and_section_only(self):
        page = self.client.get(reverse("board:me"))
        self.assertContains(page, "د. غادة ضاحي")
        self.assertContains(page, "م. أحمد محمد")
        self.assertNotContains(page, "other section")
        self.assertNotContains(page, "other group")
        self.assertContains(page, "Group 2")

    def test_grade_card_shows_score_out_of(self):
        page = self.client.get(reverse("board:me"))
        self.assertContains(page, "17.33")
        self.assertContains(page, "<small> / 20</small>", html=False)

    def test_exam_and_deadline_in_coming_up(self):
        self.make_assignment("RL Assignment 4", minutes=60 * 24 * 3, course=Course_411(self))
        page = self.client.get(reverse("board:me"))
        self.assertContains(page, "Final exam")
        self.assertContains(page, "RL Assignment 4")

    def test_noise_columns_hidden_and_arabic_fixed(self):
        page = self.client.get(reverse("board:me"))
        self.assertNotContains(page, "رامع")  # name hidden
        self.assertNotContains(page, "Student Name")
        self.assertContains(page, "2:00 PM")


def Course_411(test):
    from board.models import Course
    course = Course.objects.create(code="DSC 411", name="Reinforcement Learning", year=test.level4)
    course.programs.add(test.ds)
    return course


class CleaningTests(BoardTestCase):
    def test_reversed_row_is_flipped_and_days_normalized(self):
        from board.my_board import clean_cells
        record = StudentRecord(student_code=CODE, cells=[
            ["TA", "فسوي"], ["Day", "ءاثالثلا"], ["Student Name", "رامع ديس ىفطصم"], ["#", "252"]])
        record.cells = [[h, v] for h, v in record.cells]
        record.cells[1][1] = "الثلاثاء"[::-1]
        self.assertEqual(clean_cells(record), [("TA", "يوسف"), ("Day", "Tue")])


class LigatureTests(BoardTestCase):
    def test_reversed_lam_alef_ligature_reads_as_tuesday(self):
        """PDFs give "الثلاثاء" as "ءاثﻼثلا": the ligature must be flipped before it is expanded."""
        from board.my_board import clean_cells
        record = StudentRecord(student_code=CODE, cells=[
            ["Day", "ءاثﻼثلا"], ["Student Name", "رامع ديس كلاملادبع ديس ىفطصم"], ["Section", "2"]])
        self.assertIn(("Day", "Tue"), clean_cells(record))

    def test_day_already_stored_with_the_ligature_backwards(self):
        """The worker stored some rows already expanded: "الثالثاء" must still read as Tuesday."""
        from board.my_board import normalize_day
        self.assertEqual(normalize_day("الثالثاء"), "Tue")
        self.assertEqual(normalize_day("الثلاثاء"), "Tue")
        self.assertEqual(normalize_day("Batch 1"), "Batch 1")


class BoardPostMatchTests(BoardTestCase):
    """A quiz file says only "Tuesday 14:00"; the course's board post says when the week is."""

    def test_weekday_gets_its_date_from_the_board_post(self):
        from datetime import datetime
        from unittest.mock import patch

        # The fixture names 13 December and must be published near that date.
        fixed = timezone.make_aware(datetime(2026, 12, 12, 12))
        clock = patch("django.utils.timezone.now", return_value=fixed)
        clock.start()
        self.addCleanup(clock.stop)

        from board.my_board import build_page
        from board.models import AcademicYear

        level4 = AcademicYear.objects.create(number=4, name="Level 4")
        subject = EbookSubject.objects.create(subject_id=5, name="تعزيز التعلم", level=level4, program=self.ds,
                                              course=self.ds_only)
        quiz = EbookFile.objects.create(key="storage:20", subject=subject, section=5, title="Quiz 2 Timetable",
                                        url="https://e-books.hnu.edu.eg/storage/20/q.pdf", kind="schedule")
        StudentRecord.objects.create(file=quiz, student_code=CODE, cells=[
            ["Quiz Time", "14:00 - 14:15"], ["Day", "الثلاثاء"], ["Student Code", CODE]])
        tz = timezone.get_current_timezone()
        post = self.make_post("RL - تأجيل موعد الكويز", course=self.ds_only,
                              body="تم تأجيل موعد الكويز ليُعقد ابتداءً من يوم الأحد الموافق 13 ديسمبر.",
                              published_at=timezone.now() - timedelta(days=1))
        page = build_page(CODE)
        record = page["schedules"][0]
        today = timezone.localdate()
        anchor = date_after(today, 12, 13)
        expected = anchor + timedelta(days=(1 - anchor.weekday()) % 7)  # first Tuesday from the 13th
        self.assertEqual(timezone.localtime(record.when).date(), expected)
        self.assertEqual(timezone.localtime(record.when).hour, 14)
        self.assertEqual(record.when_source, post)

    def make_rl_file(self, title, day, found_days_ago, key="storage:21"):
        from board.models import AcademicYear
        level4, _ = AcademicYear.objects.get_or_create(number=4, defaults={"name": "Level 4"})
        subject, _ = EbookSubject.objects.get_or_create(
            subject_id=5, defaults={"name": "تعزيز التعلم", "level": level4, "program": self.ds, "course": self.ds_only})
        file = EbookFile.objects.create(key=key, subject=subject, section=5, title=title,
                                        url=f"https://e-books.hnu.edu.eg/{key}/f.pdf", kind="schedule")
        EbookFile.objects.filter(pk=file.pk).update(found_at=timezone.now() - timedelta(days=found_days_ago))
        StudentRecord.objects.create(file=file, student_code=CODE, cells=[
            ["Time", "11:15 AM"], ["Day", day], ["Student Code", CODE]])
        return file

    def test_finished_discussion_is_not_moved_to_next_week(self):
        """A later post about something else (grades, the project) must not re-date an old schedule."""
        from board.my_board import build_page
        self.make_rl_file("Fourth Assignment Discussion schedule", "Thursday", found_days_ago=8)
        announced = self.make_post("إعلان هام – مادة Reinforcement Learning", course=self.ds_only,
                                   body="تم إتاحة جدول مناقشات Assignment 4 على المنصة.",
                                   published_at=timezone.now() - timedelta(days=8))
        self.make_post("درجات مادة Reinforcement Learning", course=self.ds_only,
                       body="تم إعلان الدرجات ورابط فورم الشكاوى، ومناقشات المشروع Phase 3 غدًا.",
                       published_at=timezone.now() - timedelta(hours=5),
                       deadline=timezone.now() + timedelta(days=3))
        page = build_page(CODE)
        self.assertEqual(page["schedules"], [])
        record = page["older_schedules"][0]
        self.assertEqual(record.when_source, announced)
        self.assertLess(record.when, timezone.now())
        self.assertFalse(any(item["kind"] == "quiz" for item in page["upcoming"]))

    def test_quiz_ignores_posts_about_another_quiz(self):
        from board.my_board import build_page
        self.make_rl_file("Quiz 2 Timetable", "Tuesday", found_days_ago=2)
        self.make_post("مواعيد الكويز الأول", course=self.ds_only, body="الكويز الأول يوم 1/12/2026",
                       published_at=timezone.now() - timedelta(days=1))
        right = self.make_post("الكويز الثاني", course=self.ds_only, body="الكويز الثاني الأسبوع القادم",
                               published_at=timezone.now() - timedelta(days=2))
        record = build_page(CODE)["schedules"][0]
        self.assertEqual(record.when_source, right)

    def test_unnumbered_postponement_dates_only_the_newest_quiz_file(self):
        from board.my_board import build_page
        old = self.make_rl_file("Quiz 1 Timetable", "Tuesday", found_days_ago=5, key="storage:35702")
        new = self.make_rl_file("Quiz 2 Timetable", "Tuesday", found_days_ago=5, key="storage:37565")
        postponed = self.make_post("RL - تأجيل موعد الكويز", course=self.ds_only,
                                   body="تم تأجيل موعد الكويز ليُعقد ابتداءً من يوم الأحد الموافق 13 ديسمبر.",
                                   published_at=timezone.now() - timedelta(days=4))
        page = build_page(CODE)
        records = {r.file_id: r for r in page["schedules"] + page["older_schedules"]}
        self.assertEqual(records[new.pk].when_source, postponed)
        self.assertIsNone(records[old.pk].when_source)

    def test_topic_of_file_titles(self):
        from board.my_board import topic_of
        self.assertEqual(topic_of("Quiz 2 Timetable"), ("quiz", 2))
        self.assertEqual(topic_of("Fourth Assignment Discussion schedule"), ("assignment", 4))
        self.assertEqual(topic_of("مواعيد كويز 2"), ("quiz", 2))
        self.assertEqual(topic_of("نحيطكم علمًا بأن الكويز الثاني لمادة RL"), ("quiz", 2))
        self.assertEqual(topic_of("Discussion Timetable"), (None, None))

    def test_dates_in_arabic_and_english(self):
        from datetime import date

        from board.my_board import dates_in
        around = date(2026, 12, 3)
        self.assertEqual(dates_in("يوم الأحد الموافق 13 ديسمبر", around), [date(2026, 12, 13)])
        self.assertEqual(dates_in("on Thursday, December 10th", around), [date(2026, 12, 10)])
        self.assertEqual(dates_in("19/12/2026", around), [date(2026, 12, 19)])
        self.assertEqual(dates_in("الأحد ١٣/١٢", around), [date(2026, 12, 13)])


def date_after(today, month, day):
    """The next (month, day) on or after about now, as the post's year guess would pick it."""
    from datetime import date
    for year in (today.year, today.year + 1, today.year - 1):
        candidate = date(year, month, day)
        if abs((candidate - today).days) < 200:
            return candidate


class GradeTotalTests(BoardTestCase):
    def test_file_with_several_parts_shows_their_total(self):
        from board.my_board import build_page
        from board.models import AcademicYear
        level4 = AcademicYear.objects.create(number=4, name="Level 4")
        subject = EbookSubject.objects.create(subject_id=7, name="تعزيز التعلم", level=level4, program=self.ds)
        file = EbookFile.objects.create(key="storage:40", subject=subject, section=5, title="RL grades",
                                        url="https://e-books.hnu.edu.eg/storage/40/g.pdf", kind="grades")
        headers = ["Quiz1", "Assignment 4", "Assignment 1", "Midterm", "Group", "Student Code"]
        StudentRecord.objects.create(file=file, student_code=CODE,
                                     cells=[list(p) for p in zip(headers, ["2.25", "2", "2.5", "17.33333333", "2", CODE])])
        for n in range(6):
            code = f"93123000{n}"
            StudentRecord.objects.create(file=file, student_code=code,
                                         cells=[list(p) for p in zip(headers, ["1", "2", "2", "15", "1", code])])
        record = build_page(CODE)["grades"][0]
        self.assertEqual(record.grade["score"], "24.08")
        self.assertEqual([p["label"] for p in record.grade["parts"]], ["Quiz1", "Assignment 4", "Assignment 1", "Midterm"])
        self.assertEqual(record.stats["average"], round((24.08333333 + 6 * 20) / 7, 1))
        self.assertEqual(record.stats["rank"], 1)


class SubjectTotalTests(BoardTestCase):
    """The "Subject totals" cards: every grades file of a subject added up, each part counted once."""

    def setUp(self):
        from board.models import AcademicYear
        self.level4 = AcademicYear.objects.create(number=4, name="Level 4")
        self.n = 100

    def add_file(self, subject, title, headers, values, out_of=None):
        self.n += 1
        file = EbookFile.objects.create(key=f"storage:{self.n}", subject=subject, section=5, title=title,
                                        url=f"https://e-books.hnu.edu.eg/storage/{self.n}/g.pdf", kind="grades",
                                        out_of=out_of)
        StudentRecord.objects.create(file=file, student_code=CODE, cells=[["ID", CODE]] + [list(p) for p in zip(headers, values)])
        return file

    def totals(self):
        from board.my_board import build_page
        return {t["name"]: t for t in build_page(CODE)["totals"]}

    def test_midterm_in_two_files_is_counted_once_with_its_full_mark(self):
        rl = EbookSubject.objects.create(subject_id=7, name="تعزيز التعلم", level=self.level4, program=self.ds)
        self.add_file(rl, "Midterm Grades", ["Score[20]"], ["17.33"])
        self.add_file(rl, "RL grades", ["Quiz1 (5)", "Assignment 1 (2.5)", "Midterm"], ["2.25", "2.5", "17.33"])
        total = self.totals()["تعزيز التعلم"]
        self.assertEqual(total["score"], "22.08")  # 2.25 + 2.5 + 17.33, not 17.33 twice
        self.assertEqual(total["out_of"], "27.5")  # 5 + 2.5 + 20 (the 20 comes from the midterm file)
        self.assertEqual(total["percent"], 80)
        self.assertEqual(total["missing"], [])

    def test_quizzes_and_assignments_without_a_mark_are_out_of_2_5(self):
        rl = EbookSubject.objects.create(subject_id=7, name="تعزيز التعلم", level=self.level4, program=self.ds)
        self.add_file(rl, "RL grades", ["Quiz1", "Assignment 1", "Assignment 2", "Midterm"], ["2.25", "2.5", "2", "17.33"])
        total = self.totals()["تعزيز التعلم"]
        self.assertEqual((total["score"], total["out_of"], total["missing"]), ("24.08", "27.5", []))

    def test_no_2_5_when_someone_got_more(self):
        dw = EbookSubject.objects.create(subject_id=11, name="DW", level=self.level4, program=self.ds)
        file = self.add_file(dw, "Quiz 1 Grades", ["Grade"], ["2"])
        StudentRecord.objects.create(file=file, student_code="931230307", cells=[["ID", "931230307"], ["Grade", "8"]])
        self.assertEqual(self.totals()["DW"]["missing"], ["Quiz 1 Grades"])

    def test_one_odd_score_does_not_change_the_mark(self):
        rl = EbookSubject.objects.create(subject_id=12, name="RL2", level=self.level4, program=self.ds)
        file = self.add_file(rl, "RL grades", ["Quiz1", "Assignment 1"], ["2.25", "2"])
        for n in range(30):  # one misread 25 among 31 students
            code = f"9312301{n:02d}"
            StudentRecord.objects.create(file=file, student_code=code,
                                         cells=[["ID", code], ["Quiz1", "25" if n == 0 else "2"], ["Assignment 1", "2.5"]])
        self.assertEqual(self.totals()["RL2"]["out_of"], "5")

    def test_full_mark_typed_for_a_file_with_several_parts_covers_its_total(self):
        rl = EbookSubject.objects.create(subject_id=7, name="تعزيز التعلم", level=self.level4, program=self.ds)
        file = self.add_file(rl, "RL grades", ["Quiz1", "Assignment 1", "Midterm"], ["2.25", "2.5", "17.33"])
        file.out_of = 30
        file.save()
        total = self.totals()["تعزيز التعلم"]
        self.assertEqual((total["score"], total["out_of"], total["missing"]), ("22.08", "30", []))

    def test_quiz_file_and_quizzes_file_and_unknown_full_mark(self):
        kbm = EbookSubject.objects.create(subject_id=8, name="KBM", level=self.level4, program=self.ds)
        self.add_file(kbm, "Quiz 1 & 2 Grades", ["Quiz2 (7)", "Quiz1 (5)"], ["6", "4"])
        self.add_file(kbm, "Quiz1 grades with TA", ["Score (5)"], ["4"])
        self.add_file(kbm, "Midterm Grades", ["Grade"], ["24"])  # above 20: out of 30
        total = self.totals()["KBM"]
        self.assertEqual((total["score"], total["out_of"], total["missing"]), ("34", "42", []))
        self.assertEqual(total["kinds"], [
            {"name": "Quizzes", "score": "10", "out_of": "12", "percent": 83},
            {"name": "Midterm", "score": "24", "out_of": "30", "percent": 80},
        ])

    def test_midterm_mark_comes_from_the_highest_score_in_the_file(self):
        dw = EbookSubject.objects.create(subject_id=10, name="DW", level=self.level4, program=self.ds)
        file = self.add_file(dw, "Midterm Grades", ["Grade"], ["17"])
        self.assertEqual(self.totals()["DW"]["out_of"], "20")
        StudentRecord.objects.create(file=file, student_code="931230307", cells=[["ID", "931230307"], ["Grade", "26"]])
        self.assertEqual(self.totals()["DW"]["out_of"], "30")  # someone got 26, so 17 is out of 30
        file.out_of = 40  # the admin's full mark wins
        file.save()
        self.assertEqual(self.totals()["DW"]["out_of"], "40")

    def test_published_total_includes_bonus_and_has_its_own_cap(self):
        subject = EbookSubject.objects.create(subject_id=17, name="Combined")
        self.add_file(subject, "Midterm", ["Score[30]"], ["23"])
        self.add_file(subject, "Quiz grades", ["Quiz1 (5)", "Quiz2 (7)"], ["3", "6"])
        self.add_file(subject, "أعمال السنة", ["Bonus", "Quiz2 (7)", "Quiz1 (5)", "Midterm (30)",
                                            "Total (40)"], ["1", "6", "3", "23", "33"])
        before = list(StudentRecord.objects.values())
        result = self.totals()["Combined"]
        self.assertEqual((result["score"], result["out_of"], result["warnings"]), ("33", "40", []))
        self.assertEqual(result, self.totals()["Combined"])
        self.assertEqual(before, list(StudentRecord.objects.values()))

    def test_latest_correction_wins_even_if_zero(self):
        subject = EbookSubject.objects.create(subject_id=18, name="Updates")
        self.add_file(subject, "Results", ["Quiz 1 (5)", "Midterm (30)"], ["4", "18"])
        self.add_file(subject, "Midterm", ["Score"], ["0"])
        t = self.totals()["Updates"]
        self.assertEqual((t["score"], t["out_of"]), ("4", "35"))

    def test_partial_files_keep_unrepeated_parts(self):
        subject = EbookSubject.objects.create(subject_id=19, name="Partial")
        self.add_file(subject, "Results", ["Quiz1 (5)", "Assignment 3 (5)", "Midterm (20)"], ["3", "4", "15"])
        self.add_file(subject, "Update", ["Q01 (5)", "Quiz2 (5)", "Midterm (20)"], ["4", "3", "15"])
        t = self.totals()["Partial"]
        self.assertEqual((t["score"], t["out_of"]), ("26", "35"))

    def test_subtotal_replaces_numbered_quizzes(self):
        subject = EbookSubject.objects.create(subject_id=20, name="Category")
        self.add_file(subject, "Quiz 1", ["Score (5)"], ["3"])
        self.add_file(subject, "Quiz 2", ["Score (5)"], ["4"])
        self.add_file(subject, "Results", ["Quizzes (10)", "Midterm (20)"], ["7", "17"])
        t = self.totals()["Category"]
        self.assertEqual((t["score"], t["out_of"]), ("24", "30"))

    def test_unconfirmed_classwork_never_added_to_midterm(self):
        from unittest.mock import patch
        subject = EbookSubject.objects.create(subject_id=21, name="Scope")
        self.add_file(subject, "Midterm", ["Grade (20)"], ["16"])
        f = self.add_file(subject, "Classwork", ["Grade (40)"], ["36"])
        self.assertTrue(self.totals()["Scope"]["warnings"])
        for scope, expected in [("coursework", ("36", "40")), ("separate", ("52", "60"))]:
            with patch.dict("board.my_board.FILE_RULES", {f.key: {"scope": scope}}):
                t = self.totals()["Scope"]
                self.assertEqual((t["score"], t["out_of"]), expected)
                self.assertFalse(t["warnings"])

    def test_unreadable_and_custom_header(self):
        from unittest.mock import patch
        subject = EbookSubject.objects.create(subject_id=22, name="Irregular")
        self.add_file(subject, "Midterm", ["Grade (30)"], ["23"])
        f = self.add_file(subject, "Updated", ["Submitted (2)", "Column 4"], ["4", "3"])
        self.assertTrue(self.totals()["Irregular"]["warnings"])
        with patch.dict("board.my_board.FILE_RULES", {f.key: {"headers": {"Column 4": "Quiz 1 (5)"}}}):
            t = self.totals()["Irregular"]
            self.assertEqual((t["score"], t["out_of"], t["warnings"]), ("26", "35", []))

    def test_weighted_total_and_independent_final(self):
        subject = EbookSubject.objects.create(subject_id=23, name="Weighted")
        self.add_file(subject, "Midterm", ["Grade (30)"], ["23"])
        self.add_file(subject, "Results", ["Midterm", "Quiz1", "إجمالي (35)"], ["23", "5", "27"])
        self.add_file(subject, "Final", ["Grade (50)"], ["42"])
        t = self.totals()["Weighted"]
        self.assertEqual((t["score"], t["out_of"]), ("69", "85"))

    def test_three_releases_with_project_and_localized_total(self):
        subject = EbookSubject.objects.create(subject_id=24, name="Releases")
        self.add_file(subject, "Midterm", ["Score (20)"], ["16"])
        self.add_file(subject, "Results", ["Midterm", "Quiz1 (5)", "TOTAL [25]"], ["16", "4", "20"])
        self.add_file(subject, "Update", ["المجموع (35)", "مشروع (10)", "كويز ١ (5)", "ميدترم"],
                      ["29", "9", "4", "16"])
        t = self.totals()["Releases"]
        self.assertEqual((t["score"], t["out_of"], t["warnings"]), ("29", "35", []))

    def test_ambiguous_files_keep_links_but_hide_misleading_total(self):
        subject = EbookSubject.objects.create(subject_id=25, name="Uncertain")
        self.add_file(subject, "Midterm", ["Score (20)"], ["16"])
        self.add_file(subject, "Grade update", ["Total (25)"], ["20"])
        self.add_file(subject, "Grade update", ["Total (35)"], ["29"])
        session = self.client.session
        session["my_board_code"] = CODE
        session.save()
        response = self.client.get(reverse("board:me"))
        self.assertContains(response, "Needs review")
        self.assertNotContains(response, "65<small>")
        self.assertContains(response, 'class="mb-grade"', count=3)
        self.assertEqual(StudentRecord.objects.count(), 3)

    def test_updated_assignment_bonus_and_midterm(self):
        subject = EbookSubject.objects.create(subject_id=88, name="DW")
        self.add_file(subject, "Midterm Grades", ["Grade (30)"], ["22"])
        old = self.add_file(subject, "Quiz 1 + Assignments Grades", ["Submitted (2)"], ["4 2"])
        old.key = "storage:38300"
        old.save()
        updated = self.add_file(subject, "After Update", ["Quiz out of 5", "Week 1 out of 1",
                                "Week 2 out of 1", "Assignments Bonus out of 2"], ["3","0","1","1"])
        updated.key = "storage:38574"
        updated.save()
        t = self.totals()["DW"]
        self.assertEqual((t["score"], t["out_of"], t["warnings"]), ("26","35",[]))
        self.assertEqual(StudentRecord.objects.filter(file=old).count(), 1)

        row = StudentRecord.objects.get(file=updated)
        original = row.cells
        row.reparsed_cells = [[h, "N/A" if h == "Quiz out of 5" else v] for h,v in original]
        row.save(update_fields=["reparsed_cells"])
        t = self.totals()["DW"]
        self.assertEqual((t["score"], t["out_of"]), ("23","30"))
        self.assertEqual(t["pending"], ["Quiz out of 5"])
        row.refresh_from_db()
        self.assertEqual(row.cells, original)
        row.reparsed_cells = [[h, "0" if h == "Quiz out of 5" else v] for h,v in original]
        row.save(update_fields=["reparsed_cells"])
        t = self.totals()["DW"]
        self.assertEqual((t["score"],t["out_of"],t["pending"]), ("23","35",[]))

    def test_reviewed_classwork_total_replaces_midterm(self):
        subject = EbookSubject.objects.create(subject_id=89, name="PS")
        self.add_file(subject, "Midterm Grades", ["Score[20]"], ["15"])
        latest = self.add_file(subject, "Classwork Grades", ["Class Work (40)"], ["37"])
        latest.key = "storage:38473"
        latest.save()
        self.add_file(subject, "Final", ["Score (60)"], ["45"])
        t = self.totals()["PS"]
        self.assertEqual((t["score"], t["out_of"], t["warnings"]), ("82","100",[]))

    def test_repair_command_dry_run_idempotent_and_preserves_original(self):
        from django.core.management import call_command, CommandError
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        from pathlib import Path
        subject = EbookSubject.objects.create(subject_id=90, name="DW")
        f = self.add_file(subject, "Data Wrangling Grades", ["Column 1"], ["unreadable"])
        f.key = "storage:38574"
        f.save()
        cells = [["Quiz out of 5","3"],["Week 1 out of 1","0"],["Week 2 out of 1","1"],["Assignments Bonus out of 2","1"]]
        before = StudentRecord.objects.get(file=f).cells
        with TemporaryDirectory() as directory, patch.dict(
            "board.management.commands.repair_grade_file.VERIFIED_SOURCES",
            {f.key:("fixture",1,{h for h,v in cells})}
        ):
            p = Path(directory) / "fixture.json"
            p.write_text(json.dumps({"key":f.key,"sha256":"fixture","records":[{"code":CODE,"cells":cells}]}))
            call_command("repair_grade_file",str(p))
            self.assertIsNone(StudentRecord.objects.get(file=f).reparsed_cells)
            call_command("repair_grade_file",str(p),"--apply")
            self.assertEqual(StudentRecord.objects.get(file=f).cells,before)
            self.assertEqual(StudentRecord.objects.get(file=f).reparsed_cells,cells)
            call_command("repair_grade_file",str(p),"--apply")
            p.write_text(json.dumps({"key":f.key,"sha256":"fixture","records":[{"code":"900000000","cells":cells}]}))
            with self.assertRaises(CommandError):
                call_command("repair_grade_file",str(p),"--apply")
            self.assertEqual(StudentRecord.objects.count(),1)
            self.assertEqual(StudentRecord.objects.get(file=f).reparsed_cells,cells)

    def test_page_shows_the_totals_section(self):
        from django.contrib.sessions.backends.db import SessionStore
        ds = EbookSubject.objects.create(subject_id=9, name="Data Wrangling", level=self.level4, program=self.ds)
        self.add_file(ds, "Midterm Grades", ["Score[30]"], ["28"])
        session = SessionStore()
        session["my_board_code"] = CODE
        session.create()
        self.client.cookies["sessionid"] = session.session_key
        page = self.client.get(reverse("board:me"))
        self.assertContains(page, "Subject totals")
        self.assertContains(page, "28<small> / 30</small>", html=False)


class ClassStatsTests(BoardTestCase):
    def test_rank_and_average_without_other_scores(self):
        from board.my_board import class_stats
        subject = EbookSubject.objects.create(subject_id=9, name="RL")
        file = EbookFile.objects.create(key="storage:30", subject=subject, section=5, title="Midterm Grades",
                                        url="https://e-books.hnu.edu.eg/storage/30/g.pdf", kind="grades")
        for i, score in enumerate([10, 12, 14, 16, 18, 20]):
            StudentRecord.objects.create(file=file, student_code=f"93123000{i}", cells=[["Score[20]", str(score)]])
        record = StudentRecord.objects.get(student_code="931230004")  # 18
        stats = class_stats(record, {"label": "Score[20]", "score": "18", "out_of": "20"})
        self.assertEqual((stats["rank"], stats["count"], stats["average"], stats["top_percent"]), (2, 6, 15.0, 33))
        self.assertTrue(stats["above_average"])


class StudyPlanTests(BoardTestCase):
    """/me/materials/: lectures and links of the student's subjects, with a done tick and a daily pace."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from board.models import AcademicYear, Course, ExamSlot

        cls.level4 = AcademicYear.objects.get_or_create(number=4, defaults={"name": "Level 4"})[0]
        course = Course.objects.create(code="DSC 411", name="Reinforcement Learning", year=cls.level4, semester=1)
        mine = EbookSubject.objects.create(subject_id=1, name="تعزيز التعلم", level=cls.level4, program=cls.ds,
                                           course=course)
        other = EbookSubject.objects.create(subject_id=2, name="Other program", program=None)

        def add(subject, key, title, kind="material", url=None):
            return EbookFile.objects.create(key=key, subject=subject, section=5, title=title, kind=kind,
                                            url=url or f"https://e-books.hnu.edu.eg/storage/{key[-2:]}/x.pptx")

        cls.lecture10 = add(mine, "storage:10", "Lecture 10")
        cls.lecture2 = add(mine, "storage:12", "Lecture 2")
        add(mine, "link:13", "Lecture 2 video", url="https://youtu.be/abc")
        add(mine, "link:16", "Online Lecture Link", url="https://us05web.zoom.us/j/1")
        add(mine, "storage:17", "Assignment 4", url="https://e-books.hnu.edu.eg/storage/17/a4.pdf")
        grades = add(mine, "storage:14", "Midterm Grades", kind="grades")
        StudentRecord.objects.create(file=grades, student_code=CODE, cells=[["ID", CODE], ["Score[20]", "17"]])
        cls.foreign = add(other, "storage:15", "Not my subject")
        ExamSlot.objects.create(level=cls.level4, program=cls.ds, course_code="DSC 411", kind="final",
                                date=timezone.localdate() + timedelta(days=5))

    def setUp(self):
        session = self.client.session
        session["my_board_code"] = CODE
        session.save()

    def test_lists_my_lectures_in_order_without_grade_files(self):
        page = self.client.get(reverse("board:me_materials"))
        text = page.content.decode()
        self.assertLess(text.index("Lecture 2<"), text.index("Lecture 10<"))
        self.assertContains(page, "Video")
        self.assertContains(page, 'rel="noopener noreferrer"')
        self.assertNotContains(page, "Midterm Grades")
        self.assertNotContains(page, "Not my subject")
        self.assertNotContains(page, 'dir="auto">Online Lecture Link</a>')  # under Online lectures, not to study
        self.assertNotContains(page, "Assignment 4")
        self.assertContains(page, "0 / 1</strong> done today")  # 2 lectures over 5 - 3 revision days (the video is extra)

    def test_tick_and_untick(self):
        from board.models import StudyMark
        url = reverse("board:me_mark", args=[self.lecture2.pk])
        response = self.client.post(url)
        self.assertRedirects(response, reverse("board:me_materials") + f"#f{self.lecture2.pk}",
                             fetch_redirect_response=False)
        self.assertTrue(StudyMark.objects.filter(student_code=CODE, file=self.lecture2).exists())
        page = self.client.get(reverse("board:me_materials"))
        self.assertContains(page, "1</strong> of 2 done")
        self.assertContains(page, "Done for today")  # ticked today counts toward today's goal
        self.client.post(url)
        self.assertFalse(StudyMark.objects.exists())

    def test_cannot_tick_other_files_or_without_login(self):
        self.assertEqual(self.client.post(reverse("board:me_mark", args=[self.foreign.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("board:me_mark", args=[self.lecture2.pk])).status_code, 405)
        self.client.session.flush()
        self.client.logout()
        response = self.client.post(reverse("board:me_mark", args=[self.lecture2.pk]))
        self.assertRedirects(response, reverse("board:me_login"))


class DailyGoalTests(BoardTestCase):
    def test_nearest_final_sets_the_pace(self):
        from datetime import date

        from board.materials import daily_goal
        today = date(2026, 12, 6)
        # 10 items due in 13 study days, then 30 more by 27 study days: 40/27 -> 2 a day
        self.assertEqual(daily_goal([(date(2026, 12, 22), 10), (date(2027, 1, 5), 30)], today), 2)
        # a close final with a lot left forces a faster pace
        self.assertEqual(daily_goal([(date(2026, 12, 13), 12), (date(2027, 1, 5), 4)], today), 3)
        self.assertEqual(daily_goal([], today), 0)


class OnlineLectureTests(BoardTestCase):
    """Online-lecture links show until their day has passed, then disappear."""

    def test_day_is_read_from_title_and_note(self):
        from datetime import date, time

        from board.materials import session_date, session_time
        posted = date(2026, 12, 6)  # a Sunday
        self.assertEqual(session_date("Lecture 5 online tomorrow", posted), date(2026, 12, 7))
        self.assertEqual(session_date("محاضرة اونلاين بكرة الساعة ٨", posted), date(2026, 12, 7))
        self.assertEqual(session_date("Online lecture on Wednesday", posted), date(2026, 12, 9))
        self.assertEqual(session_date("محاضرة يوم الخميس", posted), date(2026, 12, 10))
        self.assertEqual(session_date("Online lecture 13/12", posted), date(2026, 12, 13))
        self.assertIsNone(session_date("Online Lecture Link", posted))
        self.assertEqual(session_time("at 8:00 PM"), time(20, 0))
        self.assertEqual(session_time("الساعة ٨:٣٠ م"), time(20, 30))
        self.assertEqual(session_time("Monday 8.30 lecture 7/12"), time(8, 30))
        self.assertEqual(session_time("Monday - 2:30 PM to 4:30 PM"), time(14, 30))
        self.assertEqual(session_time("Sunday 8:00AM"), time(8, 0))
        self.assertIsNone(session_time("Lecture 8 on 7/12"))

    def test_over_sessions_and_copies_are_dropped(self):
        from datetime import datetime

        from board.materials import online_sessions

        def at(day, hour, minute=0):
            return timezone.make_aware(datetime(2026, 12, day, hour, minute))

        class Link:
            def __init__(self, title, posted, subject=1):
                self.title, self.note, self.found_at, self.subject_id = title, "", posted, subject
                self.url, self.link_type = "https://teams.microsoft.com/l/x", "Link"

        links = [
            Link("RL Online Section -Sunday 8:00AM", at(5, 20)),
            Link("RL Online Section -Sunday 8:00AM", at(5, 21)),  # a copy
            Link("RL Online Section -Sunday 2:00 PM", at(5, 20)),
            Link("RL Online Section", at(6, 9)),  # no day: today, untimed, same subject as a timed one
            Link("KBM online lecture", at(6, 18), subject=2),  # no day, posted after 4 PM: tomorrow
            Link("KBM Monday 8.30 lecture", at(6, 12), subject=3),
        ]
        sessions, _ = online_sessions(links, at(6, 11))  # Sunday 11 AM: the 8 AM one is over
        self.assertEqual([(f.title, f.session_day.day) for f in sessions], [
            ("RL Online Section -Sunday 2:00 PM", 6), ("KBM Monday 8.30 lecture", 7), ("KBM online lecture", 7)])
        sessions, _ = online_sessions(links, at(6, 16, 30))  # after 4 PM: nothing left today
        self.assertEqual([f.session_day.day for f in sessions], [7, 7])

    def test_page_shows_coming_and_permanent_links_only(self):
        subject = EbookSubject.objects.create(subject_id=1, name="RL")
        StudentRecord.objects.create(
            file=EbookFile.objects.create(key="storage:1", subject=subject, section=5, title="Midterm Grades",
                                          url="https://e-books.hnu.edu.eg/storage/1/g.pdf", kind="grades"),
            student_code=CODE, cells=[["ID", CODE]])
        today = timezone.localdate()

        def link(key, title, note="", days_ago=0):
            file = EbookFile.objects.create(key=key, subject=subject, section=4, title=title, note=note,
                                            url=f"https://teams.microsoft.com/l/{key}", kind="material")
            EbookFile.objects.filter(pk=file.pk).update(found_at=timezone.now() - timedelta(days=days_ago))

        link("link:1", "Online lecture tomorrow")
        link("link:2", "Online lecture", note=f"{(today - timedelta(days=2)):%d/%m}")  # its day has passed
        link("link:3", "Lecture link", days_ago=5)  # no day written, posted long ago
        link("link:4", "(Permanent )Online Lecture Link", days_ago=30)
        session = self.client.session
        session["my_board_code"] = CODE
        session.save()
        for url in (reverse("board:me_materials"), reverse("board:me")):
            page = self.client.get(url)
            self.assertContains(page, "Tomorrow")
            self.assertContains(page, "teams.microsoft.com/l/link:1")
            self.assertNotContains(page, "teams.microsoft.com/l/link:2")
            self.assertNotContains(page, "teams.microsoft.com/l/link:3")
            self.assertContains(page, "Every week")


class SlotColumnsTests(BoardTestCase):
    """Every quiz row is shown in the same columns, whatever the TA called them."""

    def columns(self, cells):
        from types import SimpleNamespace

        from board.my_board import slot_columns
        return slot_columns(SimpleNamespace(cells_shown=cells))

    def test_files_with_different_headers_line_up(self):
        self.assertEqual(self.columns([["Round", "7"], ["Time", "02:00 PM"], ["Lab", "B5"], ["Proctor", "Eng. Ahmed Nour"]]),
                         {"day": "", "time": "2:00 PM", "place": "B5", "ta": "Eng. Ahmed Nour", "round": "7"})
        self.assertEqual(self.columns([["TA", "TA. Eman"], ["Quiz Time", "14:00 - 14:15"], ["Batch", "Batch 1"],
                                       ["Section Time", "2:00 - 4:00"], ["Day", "الثلاثاء"]]),
                         {"day": "Tue", "time": "2:00 PM", "place": "", "ta": "TA. Eman", "round": "Batch 1"})
        self.assertEqual(self.columns([["Team No", "71"], ["Team Leader Name", "مصطفي سيد"], ["Day", "Mon"],
                                       ["Time", "11:15 AM"], ["TA Name", "Eng.Eman"]]),
                         {"day": "Mon", "time": "11:15 AM", "place": "", "ta": "Eng.Eman", "round": "71"})

    def test_headerless_file_is_read_from_its_values(self):
        self.assertEqual(self.columns([["Data Wrangling - Quiz Schedule", "Mon"], ["Page 2 of 20", "C5 1:00 PM 1:15 PM"]]),
                         {"day": "Mon", "time": "1:00 PM", "place": "C5", "ta": "", "round": ""})
        self.assertEqual(self.columns([["Day", "Mon"], ["Time", "10:20"], ["TA", "يوسف"]])["time"], "10:20 AM")


class LoadMaterialsTests(BoardTestCase):
    def test_drive_folders_are_added_once(self):
        from django.core.management import call_command
        EbookSubject.objects.create(subject_id=67451, name="تعزيز التعلم")
        path = "board/materials_extra/rl_sections_fall2026.json"
        call_command("load_materials", path, stdout=io.StringIO())
        call_command("load_materials", path, stdout=io.StringIO())
        files = EbookFile.objects.filter(key__startswith="manual:")
        self.assertEqual(files.count(), 9)
        from board.materials import is_study_item, link_type
        file = files.get(title="Section 1")
        file.link_type = link_type(file.url)
        self.assertEqual(file.link_type, "Folder")
        self.assertTrue(is_study_item(file))


class GroupingTests(BoardTestCase):
    def test_titles_go_to_our_own_groups(self):
        from types import SimpleNamespace

        from board.materials import group_of, natural_key

        def group(title, kind="PDF"):
            return group_of(SimpleNamespace(title=title, link_type=kind))

        self.assertEqual(group("Chapter 5 Numerical Example"), "Lectures")
        self.assertEqual(group("lecture 4 , 5, and 6", "Slides"), "Lectures")
        self.assertEqual(group("الاسبوع الثالث و الرابع", "Slides"), "Lectures")
        self.assertEqual(group("Section #4", "ZIP"), "Sections")
        self.assertEqual(group("sec nifi", "Slides"), "Sections")
        self.assertEqual(group("Section 1", "Folder"), "Sections")
        self.assertEqual(group("lecture 3 recording 5-1-0-2026", "Folder"), "Recordings")
        self.assertEqual(group("lecture 3 code 5-1-0-2026", "Code"), "Code")
        self.assertEqual(group("all spark sections code", "ZIP"), "Code")
        self.assertEqual(group("Learning Spark"), "References & extras")
        self.assertEqual(group("اجابات الميدترم", "Google"), "References & extras")
        titles = ["الاسبوع الخامس", "الاسبوع الاول", "الاسبوع الثاني"]
        self.assertEqual(sorted(titles, key=natural_key), ["الاسبوع الاول", "الاسبوع الثاني", "الاسبوع الخامس"])
