"""Export a verified grade PDF locally for the board's repair_grade_file command.

The JSON contains private grade rows. Keep it outside version control and transfer
only to the authorized board server. This script never writes to the board.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

from extract import extract_records

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = args.pdf.read_bytes()
    records = extract_records(data, name=args.pdf.name)
    if not records:
        parser.error("No records extracted")
    payload = {"key": args.key, "sha256": hashlib.sha256(data).hexdigest(), "records": records}
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False)
    print(f"Exported {len(records)} rows for {args.key}")
