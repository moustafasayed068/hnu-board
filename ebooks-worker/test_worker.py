"""Tests for the worker's HTML and table readers. Run: python -m unittest discover ebooks-worker"""
import io
import unittest

import ebooks
import extract

SUBJECTS_PAGE = """
<div class="card"><div class="box"><div class="content"><section class="tr1"><h3>تعزيز التعلم</h3></section>
<a href="https://e-books.hnu.edu.eg/dashboard/subject/67451/subject_material"> محتويات المادة </a></div></div></div>
<div class="card"><div class="box"><div class="content"><section class="tr1"><h3>Data &amp; Wrangling</h3></section>
<a href="https://e-books.hnu.edu.eg/dashboard/subject/67452/subject_material"> محتويات المادة </a></div></div></div>
"""

SUBJECT_PAGE = """
<div class="home__conatiner__body"> <h2> عدد الكتب التفاعلية 1 </h2> </div>
<a href="https://e-books.hnu.edu.eg/dashboard/subject/67451/subject_material/1"> معرفة المزيد </a>
<div class="home__conatiner__body"> <h2> عدد العروض التقديمية 29 </h2> </div>
<a href="https://e-books.hnu.edu.eg/dashboard/subject/67451/subject_material/5"> معرفة المزيد </a>
<div class="home__conatiner__body"> <h2> عدد الاسئلة الطلابية 0 </h2> </div>
<a href="https://e-books.hnu.edu.eg/dashboard/subject/67451/question"> معرفة المزيد </a>
"""

SECTION_PAGE = """
<div class="card"> <div class="box"> <div class="content"> <h3>Midterm Grades</h3> <hr> <p></p>
<div> <a href="https://e-books.hnu.edu.eg/storage/37219/Midterm-Grades.pdf" target="_blank">المرفق</a></div>
</div></div><div wire:ignore.self class="modal fade"><a href="https://evil.example/delete">x</a></div></div>
<div class="card"> <div class="box"> <div class="content"> <h3>DQN Task</h3> <hr>
<p>Submit here https://forms.gle/abc and sheet https://docs.google.com/spreadsheets/d/1dMobl1gJLUy2kJCLDQnFLO9cbM5gbq_xE/edit</p>
</div></div></div>
"""


class FakeResponse:
    def __init__(self, text):
        self.text = text


class HtmlTests(unittest.TestCase):
    def setUp(self):
        self.pages = {}
        self.original_get = ebooks.get
        ebooks.get = lambda session, url: FakeResponse(self.pages[url])

    def tearDown(self):
        ebooks.get = self.original_get

    def test_subjects(self):
        self.pages[f"{ebooks.BASE}/dashboard/subject"] = SUBJECTS_PAGE
        self.assertEqual(ebooks.list_subjects(None), [
            {"id": 67451, "name": "تعزيز التعلم"}, {"id": 67452, "name": "Data & Wrangling"}])

    def test_counts_ignore_the_questions_card(self):
        self.pages[f"{ebooks.BASE}/dashboard/subject/67451/subject_material"] = SUBJECT_PAGE
        self.assertEqual(ebooks.section_counts(None, 67451), {1: 1, 5: 29})

    def test_section_items_skip_the_delete_dialog(self):
        self.pages[f"{ebooks.BASE}/dashboard/subject/67451/subject_material/5"] = SECTION_PAGE
        items = ebooks.section_items(None, 67451, 5)
        self.assertEqual([i["title"] for i in items], ["Midterm Grades", "DQN Task"])
        self.assertEqual(items[0]["links"], ["https://e-books.hnu.edu.eg/storage/37219/Midterm-Grades.pdf"])
        self.assertIn("https://forms.gle/abc", items[1]["links"])

    def test_file_keys(self):
        self.assertEqual(ebooks.file_key("https://e-books.hnu.edu.eg/storage/37219/Midterm-Grades.pdf"), "storage:37219")
        self.assertEqual(ebooks.file_key("https://docs.google.com/spreadsheets/d/1dMobl1gJLUy2kJCLDQnFLO9cbM5gbq_xE/edit"),
                         "gsheet:1dMobl1gJLUy2kJCLDQnFLO9cbM5gbq_xE")
        self.assertIsNone(ebooks.file_key("https://forms.gle/abc"))
        self.assertIsNone(ebooks.file_key("https://us05web.zoom.us/j/1"))


class ExtractTests(unittest.TestCase):
    def test_multiline_grade_header(self):
        def w(text, x, y):
            return {"text": text, "x0": x - 5, "x1": x + 5, "top": y}
        lines = [[w("Quiz", 380, 80), w("Week 1", 430, 80), w("Assignments", 530, 80)],
                 [w("#", 42, 90), w("Code", 70, 90), w("Student Name", 320, 90)],
                 [w("out of 5", 380, 100), w("out of 1", 430, 100), w("out of 2", 530, 100)]]
        self.assertEqual([v["text"] for v in extract.pdf_header(lines, 1)],
                         ["#", "Code", "Student Name", "Quiz out of 5", "Week 1 out of 1", "Assignments out of 2"])
        rows = [["Code","Quiz out of 5"], ["931230001","N/A"], ["931230002","0"]]
        self.assertEqual([r["cells"][-1][1] for r in extract.records_from_rows(rows)], ["N/A","0"])

    def test_header_and_rows(self):
        rows = [
            ["DSC 404"],
            ["#", "Student Code", "Student Name", "Midterm (30)"],
            [1, 931230003.0, "Ahmed", 20],
            [2, "931230306", "Mostafa", 24],
            ["Page 1 of 2"],
        ]
        records = extract.records_from_rows(rows)
        self.assertEqual([r["code"] for r in records], ["931230003", "931230306"])
        self.assertIn(["Midterm (30)", "24"], records[1]["cells"])
        self.assertIn(["Student Code", "931230306"], records[1]["cells"])

    def test_header_repeated_per_page(self):
        rows = [["ID", "Score[20]"], ["931250658", "15.33"], ["ID", "Score[20]"], ["931230306", "17.33"]]
        self.assertEqual(extract.records_from_rows(rows)[1]["cells"], [["ID", "931230306"], ["Score[20]", "17.33"]])

    def test_team_row_gives_every_member_a_record_and_repeats_are_dropped(self):
        rows = [["Team", "Leader", "Member"], ["T1", "931230306", "931230307"], ["T1", "931230306", "931230307"]]
        records = extract.records_from_rows(rows)
        self.assertEqual([r["code"] for r in records], ["931230306", "931230307"])
        self.assertEqual(extract.classify("Team Registration (Responses)", records), "list")

    def test_xlsx(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(["Student Code", "Group", "Section", "Time", "Lab"])
        book.active.append([931230306, 2, 2, "02:00 PM", "B5"])
        buffer = io.BytesIO()
        book.save(buffer)
        records = extract.extract_records(buffer.getvalue(), "", "x.xlsx")
        self.assertEqual(records[0]["code"], "931230306")
        self.assertEqual(extract.classify("Quiz 2 Schedule", records), "schedule")

    def test_classify(self):
        grade = [{"code": "1", "cells": [["ID", "1"], ["Score[20]", "17"]]}]
        times = [{"code": "1", "cells": [["Day", "Tue"], ["Date", "19/12/2026"]]}]
        self.assertEqual(extract.classify("Midterm Grades", grade), "grades")
        self.assertEqual(extract.classify("درجات الميدترم", []), "grades")
        self.assertEqual(extract.classify("Exam timetable", grade), "schedule")
        self.assertEqual(extract.classify("file", times), "schedule")
        self.assertEqual(extract.classify("Team registration", []), "list")

    def test_unknown_or_broken_files_give_nothing(self):
        self.assertEqual(extract.extract_records(b"not a pdf", "", "x.pptx"), [])
        self.assertEqual(extract.extract_records(b"%PDF-broken", "", "x.pdf"), [])

    def test_reversed_arabic_from_pdfs_is_fixed(self):
        self.assertEqual(extract.fix_arabic("الثلاثاء"[::-1]), "الثلاثاء")
        self.assertEqual(extract.fix_arabic("الثلاثاء 02:00 PM"), "الثلاثاء 02:00 PM")  # already fine
        self.assertEqual(extract.fix_arabic("Batch 1"), "Batch 1")

    def test_reversed_names_are_fixed(self):
        self.assertEqual(extract.fix_arabic("دمحم ميهاربا ديعس"), "سعيد ابراهيم محمد")
        self.assertEqual(extract.fix_arabic("ابراهيم احمد محمد"), "ابراهيم احمد محمد")

    def test_near_copies_of_a_row_keep_the_fullest(self):
        rows = [["Student Code", "Day", "Room"], ["931230306", "Monday"], ["931230306", "Monday", "C5"]]
        records = extract.records_from_rows(rows)
        self.assertEqual(records, [{"code": "931230306", "cells": [["Student Code", "931230306"], ["Day", "Monday"], ["Room", "C5"]]}])

    def test_whole_pdf_flips_when_mostly_reversed(self):
        rows = [["TA", "Name"], ["فسوي", "دمحم ميهاربا"], ["الثلاثاء"[::-1], "ىفطصم ديس"]]
        fixed = extract.fix_arabic_rows(rows)
        self.assertEqual(fixed[1], ["يوسف", "ابراهيم محمد"])
        self.assertEqual(fixed[2][0], "الثلاثاء")

    def test_data_row_without_title_words_is_not_a_header(self):
        rows = [["TA", "Time", "Day", "Student Code"], ["Ahmed Mostafa", "12:00 PM", "Wednesday", ""],
                ["Ahmed Mostafa", "12:00 PM", "Wednesday", "931230306"]]
        self.assertEqual(extract.records_from_rows(rows)[0]["cells"][0], ["TA", "Ahmed Mostafa"])

    def test_worth_reading(self):
        self.assertTrue(extract.worth_reading("storage:1", "https://x/storage/1/a.PDF"))
        self.assertFalse(extract.worth_reading("storage:1", "https://x/storage/1/slides.pptx"))
        self.assertTrue(extract.worth_reading("gsheet:abc", "https://docs.google.com/..."))


if __name__ == "__main__":
    unittest.main()


class MaterialTests(unittest.TestCase):
    """Slides, videos and other links are listed for the Materials page without downloading."""

    def test_link_keys(self):
        self.assertTrue(ebooks.link_key("https://youtu.be/abc").startswith("link:"))
        self.assertEqual(ebooks.link_key("https://youtu.be/abc"), ebooks.link_key("https://youtu.be/abc"))
        self.assertIsNone(ebooks.link_key(f"{ebooks.BASE}/dashboard/subject/1/subject_material"))

    def test_check_account_lists_slides_and_reads_tables(self):
        import worker

        fakes = {
            "new_session": lambda: None,
            "login": lambda session, email, password: None,
            "list_subjects": lambda session: [{"id": 7, "name": "RL"}],
            "section_counts": lambda session, subject_id: {4: 1, 5: 2},
            "section_items": lambda session, subject_id, section: {
                4: [{"title": "Lecture 1 video", "links": ["https://youtu.be/abc"]}],
                5: [{"title": "Lecture 1", "links": [f"{ebooks.BASE}/storage/5/lec1.pptx"]},
                    {"title": "Quiz", "links": [f"{ebooks.BASE}/storage/6/quiz.pdf"]}],
            }[section],
        }
        originals = {name: getattr(ebooks, name) for name in fakes}
        original_read = worker.read_file
        try:
            for name, fake in fakes.items():
                setattr(ebooks, name, fake)
            worker.read_file = lambda session, key, url, item, subject_id, section: {"key": key, "kind": "grades"}
            sent = []
            state = {"counts": {"7": {"4": 1, "5": 2}}, "known": set()}
            worker.check_account({"email": "e", "password": "p"}, state, set(), lambda s, f: sent.append(f))
            self.assertEqual(sent, [[]])  # counts unchanged: nothing opened

            worker.check_account({"email": "e", "password": "p"}, state, set(),
                                 lambda s, f: sent.append(f), full=True)
            self.assertEqual(sorted(f["kind"] for f in sent[-1]), ["grades", "material", "material"])
        finally:
            for name, original in originals.items():
                setattr(ebooks, name, original)
            worker.read_file = original_read
