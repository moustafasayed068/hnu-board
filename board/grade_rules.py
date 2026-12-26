"""Optional verified file-level rules. No student data or score overrides.

Key by the stable EbookFile.key. Map the cleaned header (including Column N)
to a canonical heading or "" to exclude it. Use scope "coursework" only
when a total includes the midterm, quizzes and assignments. Use "separate"
for an independent mark. Unconfirmed totals are kept separate for review.

Example: {"storage:EXAMPLE": {"headers": {"QZ-A": "Quiz 1 (5)"},
                              "scope": "separate"}}
"""

FILE_RULES = {
    # GEN317 official Class Work /40; treated as semester coursework per owner's grading scheme.
    "storage:38473": {"scope": "coursework"},
    # DSC412 updated version of the earlier quiz/assignments release.
    "storage:38574": {
        "supersedes": ["storage:38300"],
        "required_headers": ["Quiz out of 5", "Week 1 out of 1", "Week 2 out of 1",
                             "Assignments Bonus out of 2"],
    },
}
