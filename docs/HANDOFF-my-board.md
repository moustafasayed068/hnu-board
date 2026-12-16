# Handoff — hnu-board (My Board)

> Paste this whole file into a new chat (or say «كمل handoff hnu-board»). It replaces reading the old chat.
> Read `CLAUDE.md` and `PLAN.md` (section "My Board") in the repo first; they are the source of truth.

## Goal
موقع **HNU Board** (Django 5.2 + SQLite على PythonAnywhere) فيه جزء اسمه **My Board**: الطالب يدخل بكوده + إيميل الجامعة + كود بيتبعت على الإيميل، ويشوف درجاته وكويزاته وجدوله وخطة مذاكرة. الداتا بتيجي من منصة e-books بتاعة الجامعة عن طريق worker. باقي الموقع public ومن غير login.

## Current state (6 Dec 2026, all on GitHub `moustafasayed068/hnu-board`, branch `master`)
- **Live:** https://mosuatafa.pythonanywhere.com — `/me/` (My week & grades) و `/me/materials/` (Study plan).
- **Worker** (`ebooks-worker/`): بيشتغل كل ساعة على **جهاز صاحب المشروع (Windows Task Scheduler)**، مش GitHub Actions، لأن المنصة بتعمل timeout لسيرفرات GitHub. الإعدادات في `ebooks-worker\.env` (مش في git). الـ log في `ebooks-worker\worker.log`.
- **My week & grades:** grid الأسبوع (جروب/سكشن الطالب)، Coming up (امتحانات + بوستات البورد + كويزات)، جدول كويزات موحد (Subject/Day/Time/Place/TA/Round)، درجات + ترتيب في الدفعة، Online lectures.
- **Study plan:** المحاضرات/السكاشن مجمعة بالاسم (Lectures, Sections محسوبين؛ Recordings, Code, References extras)، علامة done لكل item (`StudyMark`)، Today = أقل عدد في اليوم يخلص كل مادة قبل الفاينال بـ 3 أيام، Online lectures (بتختفي بعد ميعادها بساعتين أو الساعة 4 العصر).
- **Admin** (`/manage/`, superuser فقط): Login codes (مين دخل + levels مش متغطية)، e-books files (hide / change kind).
- Tests: `python manage.py test board` (157) و `python -m unittest discover ebooks-worker` (18) — كلها OK.

## Decisions made
- Worker على الـ PC مش GitHub (المنصة بتحجب GitHub). PC مقفول = مفيش تحديث لحد ما يتفتح.
- Login: كود + إيميل جامعة (`…<آخر 7 أرقام>@cit.hnu.edu.eg`) + OTP. استثناءات بإيميل عادي عبر `MY_BOARD_EXTRA_EMAILS` في `.env` على السيرفر.
- StudyMark على السيرفر (approved exception في CLAUDE.md) — الكتابة الوحيدة اللي الطالب يقدر يعملها.
- الخطة مفيهاش لينكات أونلاين قديمة ولا assignments/forms/quizzes.
- الفونت العربي IBM Plex Sans Arabic self-hosted.

## Key files
- `board/me.py` login + views · `board/my_board.py` الأسبوع/الكويزات/الدرجات · `board/materials.py` Study plan + online lectures
- `board/ebooks.py` endpoints `/ingest/ebooks/` و `/ingest/ebooks/state/` (INGEST_TOKEN)
- `ebooks-worker/worker.py` (`--dry-run`, `--full`, `--file <pdf>`), `ebooks.py`, `extract.py`, `run-worker.bat`, `SETUP.md`
- `board/timetables/*.json` + `python manage.py load_timetable <file>` (جدول + امتحانات + أسماء المواد)
- `board/materials_extra/*.json` + `python manage.py load_materials <file>` (حاجات مش على المنصة، زي سكاشن RL على Drive)
- CSS: `board/static/board/site.css` — غيّر `?v=` في `base.html` مع أي تعديل.

## Deploy (every change)
PythonAnywhere Bash: `cd ~/hnu-board && git pull` → `python manage.py migrate` (لو فيه migrations) → `python manage.py collectstatic --noinput` (لو CSS/fonts اتغيروا) → **Reload** من Web tab. على الـ PC: `git pull` (للـ worker).

## How to add another level / program (e.g. Robotics, Multimedia)
1. **Account:** ضيف entry في `EBOOKS_ACCOUNTS` جوه `ebooks-worker\.env` على الـ PC:
   `{"email": "...", "password": "...", "level": 4, "program": "rse"}` — `program` = الـ slug على البورد (`ds`, `mse`, `rse`؛ اتأكد من الـ admin). الأول بيشتغل لوحده: درجات، كويزات، مواد، لينكات أونلاين.
2. **Timetable (يدوي):** ابعت صورة جدول القسم + مواعيد امتحاناته → اعمل `board/timetables/<prog>_level<N>_<term>.json` على نفس شكل `ds_level4_fall2026.json` (`short_names`, `platform_names` = الاسم العربي على المنصة → كود المادة، `slots` لكل جروب/سكشن، `exams`). بعدين على السيرفر: `python manage.py load_timetable board/timetables/<file>.json`. من غيره: مفيش grid أسبوع ولا خطة يومية (مفيش finals).
3. **Courses:** لو كود مادة مش موجود في `board/fixtures/hnu_courses.json`، ضيفه.
4. **Extras:** أي مواد على Drive → ملف في `board/materials_extra/` + `load_materials`.
5. تابع Admin → Login codes → `not covered` عشان تعرف مين محتاج level.
6. طالب اتقفل (5 محاولات غلط أو 3 أكواد في الساعة)؟ Admin → Login codes → علّم أي صف بتاعه → Action
   `Reset login limits for the selected students` → Go. بعدها يطلب كود جديد.

## Open problems / watch
- الفلاتر بتعتمد على العناوين (Lectures/Sections، online links، assignments). لو حاجة اتحطت غلط، عدّل regex في `board/materials.py` (`GROUPS`, `NOT_STUDY_TITLE`, `ONLINE_*`) وضيف test.
- اللينكات الأونلاين القديمة اتسجلت من غير `note` (نص الكارت)؛ الجديدة بتتسجل كاملة.
- الترم الجاي: جدول وامتحانات جداد لكل قسم (`load_timetable`)، وملفات `materials_extra` جديدة.

## Next step
لما ترجع: إمّا (أ) إضافة قسم/فرقة جديدة بالخطوات فوق، أو (ب) أي تحسين؛ ابدأ بقراءة `PLAN.md` → "My Board" والملف المعني، اعمل التعديل + test، وادي أوامر الـ deploy.

## Summaries (11 Dec 2026)
- `/me/summaries/`: one PDF per lecture/part for the DS level-4 subjects (RL, Spark, DW, KBM, IM, PS), behind the
  My Board login. Files: `board/summary_files/<RL|Spark|DW|KBM|IM|PS>/`. Code: `board/summaries.py`.
- **Add a summary:** put the PDF in its subject folder, named `<Subject> - Lecture 3 Topic.pdf` or
  `<Subject> - Chapter 2 (Part 1) Topic.pdf`, commit, then on PythonAnywhere `git pull` + Reload. A new subject
  also needs a line in `SUBJECTS`.
- Visitors who aren't logged in get a "new section" card once per device. To show it again to everyone (e.g. a
  new batch of summaries), change `data-promo="summaries-v1"` in `_summaries_promo.html` to `v2`.
