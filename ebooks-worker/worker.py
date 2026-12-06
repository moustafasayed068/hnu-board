"""Check the HNU e-books platform for new files and send them to the board.

Runs on the owner's PC every hour (Windows Task Scheduler, see SETUP.md), because the
platform does not accept connections from GitHub's servers. By hand:

    python ebooks-worker/worker.py            # check and send
    python ebooks-worker/worker.py --dry-run  # check and print, send nothing
    python ebooks-worker/worker.py --full     # open every section, not only changed ones
    python ebooks-worker/worker.py --file grades.pdf   # test the table reader on one file

Settings come from environment variables, or from ebooks-worker/.env (never committed):
    EBOOKS_ACCOUNTS  JSON list: [{"email": "...", "password": "...", "level": 4, "program": "ds"}]
    BOARD_URL        e.g. https://mosuatafa.pythonanywhere.com
    INGEST_TOKEN     the same secret as INGEST_TOKEN on the board

One run per account: log in, read each subject page's section counts, open only the
sections whose count changed since last time, download new tables and keep the rows that
hold a student code. The board remembers the counts and the files it already has.
"""
import argparse
import json
import os
import sys
from pathlib import Path

import requests

import ebooks
import extract

MAX_BODY = 1_500_000  # bytes per POST, so one request never gets too large
MAX_BATCH_FILES = 40  # the board takes at most 50 files per POST


def board_request(method, path, **kwargs):
    url = os.environ["BOARD_URL"].rstrip("/") + path
    headers = {"X-Ingest-Token": os.environ["INGEST_TOKEN"]}
    response = requests.request(method, url, headers=headers, timeout=60, **kwargs)
    response.raise_for_status()
    return response.json()


def check_account(account, state, already_done, send, full=False):
    """Read everything new for one account; send() is called after each subject."""
    session = ebooks.new_session()
    ebooks.login(session, account["email"], account["password"])
    for subject in ebooks.list_subjects(session):
        if subject["id"] in already_done:  # a course shared by two accounts' programs
            continue
        already_done.add(subject["id"])
        counts = ebooks.section_counts(session, subject["id"])
        before = state["counts"].get(str(subject["id"]), {})
        files = []
        changed = [s for s, n in counts.items() if full or before.get(str(s)) != n]
        print(f"- {subject['name']} ({subject['id']}): {counts} changed={changed}", flush=True)
        for section in changed:
            for item in ebooks.section_items(session, subject["id"], section):
                for link in item["links"]:
                    key = ebooks.file_key(link) or ebooks.link_key(link)
                    if not key or key in state["known"]:
                        continue
                    state["known"].add(key)  # never read the same file twice in one run
                    if ebooks.file_key(link) and extract.worth_reading(key, link):
                        files.append(read_file(session, key, link, item, subject["id"], section))
                    else:  # slides, videos, links: listed on Materials, never downloaded
                        files.append(material(key, link, item, subject["id"], section))
        send({**subject, "counts": counts}, files)


def material(key, url, item, subject_id, section):
    print(f"  listing {item['title']!r}", flush=True)
    return {"key": key, "subject_id": subject_id, "section": section, "title": item["title"],
            "note": item.get("body", "")[:1000], "url": url, "kind": "material", "records": []}


def read_file(session, key, url, item, subject_id, section):
    print(f"  reading {item['title']!r} ...", flush=True)
    data, content_type = ebooks.download(session, key, url)
    records = extract.extract_records(data, content_type, key + " " + url) if data else []
    kind = extract.classify(item["title"], records)
    print(f"    {len(records)} student rows ({kind})", flush=True)
    return {
        "key": key,
        "subject_id": subject_id,
        "section": section,
        "title": item["title"],
        "url": url,
        "kind": kind,
        "records": records,
    }


def load_env_file(path=Path(__file__).with_name(".env")):
    """Read KEY=VALUE lines from ebooks-worker/.env. Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def run(dry_run=False, full=False):
    accounts = json.loads(os.environ["EBOOKS_ACCOUNTS"])
    if dry_run:
        state = {"counts": {}, "known": set()}
    else:
        raw = board_request("GET", "/ingest/ebooks/state/")
        state = {"counts": raw["counts"], "known": set(raw["known"])}
        if raw.get("full") and not full:
            print("board asks for a full scan (first run with the Study plan)", flush=True)
            full = True

    failed, already_done = 0, set()
    for number, account in enumerate(accounts, 1):
        label = f"account {number} (level {account.get('level')}, {account.get('program')})"
        print(f"== {label}", flush=True)

        def send(subject, files):
            """Save one subject's new files on the board. Its counts go with the last batch,
            so if a batch fails, the next run reads that subject again."""
            if dry_run:
                print(json.dumps(files, ensure_ascii=False)[:1500])
                return
            batches, size = [[]], 0
            for file in files:  # split by size: one big timetable can be ~1 MB
                file_size = len(json.dumps(file, ensure_ascii=False).encode())
                if batches[-1] and (size + file_size > MAX_BODY or len(batches[-1]) >= MAX_BATCH_FILES):
                    batches.append([])
                    size = 0
                batches[-1].append(file)
                size += file_size
            for i, batch in enumerate(batches):
                last = i == len(batches) - 1
                result = board_request("POST", "/ingest/ebooks/", json={
                    "level": account.get("level"), "program": account.get("program"),
                    "subjects": [subject] if last else [], "files": batch,
                })
                print(f"   sent {len(batch)} files: {result}", flush=True)

        try:
            check_account(account, state, already_done, send, full=full)
        except (ebooks.LoginError, requests.RequestException) as error:
            print(f"!! {label}: {error}")  # never print the email or password
            failed += 1
    return 1 if failed == len(accounts) else 0


def test_file(path):
    """Show how the table reader sees one file (a local path or a public /storage/ link)."""
    if path.startswith("http"):
        key = ebooks.file_key(path) or "storage:0"
        data, content_type = ebooks.download(ebooks.new_session(), key, path)
        if data is None:
            sys.exit(f"download failed: {content_type}")
    else:
        data, content_type = Path(path).read_bytes(), ""
    records = extract.extract_records(data, content_type, path)
    codes = {r["code"] for r in records}
    print(f"{len(records)} student rows, {len(codes)} different codes, "
          f"looks like: {extract.classify(Path(path).stem, records)}")
    for record in records[:8]:
        print(record)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="check and print; send nothing")
    parser.add_argument("--full", action="store_true",
                        help="open every section, not only changed ones (to list materials seen before)")
    parser.add_argument("--file", help="only test the table reader on a local file or a /storage/ link")
    args = parser.parse_args()
    load_env_file()
    if args.file:
        test_file(args.file)
    else:
        sys.exit(run(dry_run=args.dry_run, full=args.full))
