# Grade calculation and repair rollout

This change is based on the original repository revision 0b60c82d76a9289f370cc8ea8f5bbb48540fc8a9.
The migration adds a nullable corrected-cells layer. The original raw cells, rows, file keys,
student records, timetable and study marks remain intact. The new management command is
dry-run by default and only repairs the two source revisions verified against their PDFs.
No personal grade roster is committed.

## Verification before release

Run the whole Django suite and worker suite on a staging clone with a separate SQLite database.
For a production copy, make a private SQLite online backup (use SQLite's backup API, not a
plain copy while writers are active). Work on the copy first.

On a machine with the worker dependencies installed, privately export the original PDFs:

```bash
python ebooks-worker/reparse_grades.py storage:38574 /private/DSC412_Quiz_Assignments_Grades.pdf /private/dw-repair.json
python ebooks-worker/reparse_grades.py storage:38473 /private/Problem-Solving-ClassWork-Grades-Fall-2026.pdf /private/ps-repair.json
```

These exports are confidential. Transfer them only to an authorized private directory.
Never commit them, the PDFs, or a database backup.

Apply the schema change on staging first and run both dry runs:

```bash
python manage.py migrate
python manage.py repair_grade_file /private/dw-repair.json
python manage.py repair_grade_file /private/ps-repair.json
```

The expected source counts are 466 and 418 respectively. The command refuses inconsistent
student IDs, missing headers, an unexpected hash or conflicting repair. If dry runs pass,
apply both corrections to staging with `--apply` and verify the original cells are unchanged.
Repeat the command to confirm zero changed layers. Validate the six subject totals against
the original university records, including the assumption that PS Class Work /40 encompasses
the midterm. A grade of N/A remains pending and is not treated as a zero. Coursework
limits represent graded components currently available, not a predicted final result.

Only then deploy the same code/migration, stop competing grade imports during rollout,
make a verified private production backup, perform the same dry runs and apply the repair.
Reload the PythonAnywhere web app and verify the affected student's page. Update the owner
PC worker to the same revision so new PDFs use the corrected extraction. If any check fails,
stop; retain the original data and backup. Do not delete files to trigger re-imports.
