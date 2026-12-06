# e-books worker: setup

The worker reads the HNU e-books platform (`e-books.hnu.edu.eg`) with students' own logins, finds the
grade and schedule files, keeps every table row that holds a student code, and sends them to the board.
Students then see their own rows on **My Board** (`/me/`). It runs on the owner's Windows PC once an hour (Task Scheduler).

## How a run works

1. Ask the board what it already has: `GET /ingest/ebooks/state/` (section counts per subject + files already read).
2. For each account: log in, open the subject list and each subject page (about 8 requests).
3. Only a section whose count changed is opened. Only new `.pdf`, `.xlsx`, `.csv` files and Google Sheets/Drive links are downloaded.
4. Rows with a student code (`9xxxxxxxx`) are kept with their column titles and posted to `POST /ingest/ebooks/`.

Schedule: every hour while the PC is on (Windows Task Scheduler). About 8 requests per account per run on the
platform. GitHub Actions was tried first, but the platform times out connections from GitHub's servers, so the
workflow only runs the worker tests by hand now.

## One-time setup

1. **Board (PythonAnywhere):** `INGEST_TOKEN` must be set in `.env` (the WhatsApp bot already uses it). Then:
   `git pull`, `python manage.py migrate`, press **Reload**.
2. **Email for the login codes:** see "My Board login" below. Without it, My Board says "switched off".
3. **The worker runs on your Windows PC**, not on GitHub: e-books.hnu.edu.eg does not accept
   connections from GitHub's servers (connect timeout). In the project folder:
   ```
   .venv\Scripts\pip install -r ebooks-worker\requirements.txt
   ```
   Create `ebooks-worker\.env` (never committed; `.env` is in `.gitignore`):
   ```
   BOARD_URL=https://mosuatafa.pythonanywhere.com
   INGEST_TOKEN=the same value as on the board
   EBOOKS_ACCOUNTS=[{"email": "student@example.com", "password": "...", "level": 4, "program": "ds"}]
   ```
   One entry per account (one per level + program). `level` is 1–4, `program` the board's slug (`ds`, `mse`, `rse`).
4. **Try it once:** double-click `ebooks-worker\run-worker.bat`, then open `ebooks-worker\worker.log`.
   It lists every subject, what changed and how many student rows each new file had. The first run reads
   everything, so it takes longer.
5. **Every hour:** open Command Prompt and run (put your real project path):
   ```
   schtasks /create /tn "HNU e-books worker" /sc hourly /mo 1 /st 00:17 /tr "\"C:\path\to\hnu-board\ebooks-worker\run-worker.bat\""
   ```
   It runs only while the PC is on and you are signed in. To check: Task Scheduler → "HNU e-books worker".
   To stop: `schtasks /delete /tn "HNU e-books worker" /f`.

**Study plan:** the worker also lists slides, videos and links (kind "material") for `/me/materials/`
without downloading them. On the first run after this was added, the board asks the worker for a full scan
(every section, not only changed ones) so older slides are listed too. `--full` forces one by hand.

## Timetable and exam dates

The weekly grid and the exam dates on My Board come from a JSON file per level + program in
`board/timetables/` (typed in from the faculty's timetable PDF). After `git pull` on PythonAnywhere:

```bash
python manage.py migrate
python manage.py load_timetable board/timetables/ds_level4_fall2026.json
```

A new term or a room change: edit the file and run the command again (it replaces that level's slots).
Students' group and section are read from their own rows in the quiz files, so nothing else is needed.

## Adding a level or program

Ask one student of that level and program for their platform login, add an entry to `EBOOKS_ACCOUNTS`, and run
the workflow. A course shared by two programs is read once. Students whose code is in no file yet see a
message on the login page telling them to contact you (`MY_BOARD_CONTACT_URL`).

Tell students who lend their login: the password is stored only in `ebooks-worker\\.env` on the owner's PC, is used only to
read the platform, and never appears in logs. Best: a password they use nowhere else. If they change it, the
log shows "wrong email or password" for that account; update `.env`.

## My Board login

Students type their code and university email (`Name.Surname.1230306@cit.hnu.edu.eg`). The email must end in
the last 7 digits of the code, so nobody can open someone else's page. A 6-digit code is emailed (valid 10
minutes, 5 tries, at most 3 emails an hour); after that they stay logged in for 30 days on that device.

Board `.env`, e.g. with a Gmail account and an [app password](https://support.google.com/accounts/answer/185833)
(PythonAnywhere free accounts can only send email through Gmail):

```
EMAIL_HOST=smtp.gmail.com
EMAIL_HOST_USER=hnuboard@gmail.com
EMAIL_HOST_PASSWORD=<16-letter app password>
MY_BOARD_CONTACT_URL=https://wa.me/20XXXXXXXXXX
```

## Testing locally

```bash
pip install -r ebooks-worker/requirements.txt
python ebooks-worker/worker.py --file "Midterm-Grades.pdf"   # how the table reader sees one file
EBOOKS_ACCOUNTS='[...]' python ebooks-worker/worker.py --dry-run   # read the platform, send nothing
python -m unittest discover ebooks-worker
```

PowerShell: `$env:EBOOKS_ACCOUNTS='[...]'` before the command.

## When something is wrong

| Problem | Fix |
| --- | --- |
| A file was read wrongly | Admin → e-books files → tick **is hidden**. Deleting it makes the worker read it again next run. |
| A grades file shows under schedules (or the reverse) | Admin → e-books files → change **kind**. |
| `wrong email or password` | The student changed their password: update `EBOOKS_ACCOUNTS` in `ebooks-worker\\.env`. |
| `login form not found` | The platform changed its page: `ebooks-worker/ebooks.py` needs updating. |
| Nothing new for a long time | Open `ebooks-worker\\worker.log`; check the task in Task Scheduler. |
| HTTP errors to the board | Check `BOARD_URL` and that `INGEST_TOKEN` is the same in both places. |

## Privacy

Grades are personal. The board shows a student only their own rows, behind the email login. Only superusers see
the e-books data in the admin (not TAs). The Telegram `/backup` leaves it out. Files on the platform's `/storage/`
links are public to anyone who has the link; the board links to them only on the logged-in student's page.
