"""Read the HNU e-books platform (e-books.hnu.edu.eg) the way a logged-in student's browser does.

Only pages a student can open anyway are read: the subject list, each subject's page and its
five section pages. Files under /storage/ are public links, so downloading them needs no login.
"""
import hashlib
import html
import re
import time

import requests

BASE = "https://e-books.hnu.edu.eg"
TIMEOUT = 40
PAUSE = 0.5  # seconds between requests, to stay gentle with the platform

# The five sections of a subject page, in the platform's own numbering.
SECTIONS = {
    1: "Interactive book",
    2: "Interactive material",
    3: "Extra references",
    4: "Videos",
    5: "Presentations",
}


class LoginError(Exception):
    """The platform did not accept the email and password."""


def new_session():
    session = requests.Session()
    session.headers["User-Agent"] = "HNU-Board-worker (+https://github.com/moustafasayed068/hnu-board)"
    return session


def get(session, url):
    time.sleep(PAUSE)
    response = session.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    return response


def login(session, email, password):
    """Log in like the browser: read the CSRF token from the form, then post it back."""
    page = get(session, f"{BASE}/login")
    match = re.search(r'name="_token"\s+value="([^"]+)"', page.text) or re.search(
        r'value="([^"]+)"\s+name="_token"', page.text
    )
    if not match:
        raise LoginError("login form not found (did the page change?)")
    time.sleep(PAUSE)
    response = session.post(
        f"{BASE}/login",
        data={"_token": match.group(1), "email": email, "password": password, "remember": "on"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    # Laravel sends a successful login to the dashboard and a failed one back to /login.
    if response.url.rstrip("/").endswith("/login"):
        raise LoginError("wrong email or password")


def text_of(fragment):
    """Visible text of an HTML fragment, on one line."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def list_subjects(session):
    """Every subject on the account's subject page: [{"id": 67451, "name": "تعزيز التعلم"}]."""
    subjects, seen, url = [], set(), f"{BASE}/dashboard/subject"
    for _ in range(10):  # follow pagination, if any, with a safety stop
        page = get(session, url).text
        for card in page.split('<div class="card">')[1:]:
            link = re.search(r"/dashboard/subject/(\d+)/subject_material", card)
            name = re.search(r"<h3>(.*?)</h3>", card, re.S)
            if link and int(link.group(1)) not in seen:
                seen.add(int(link.group(1)))
                subjects.append({"id": int(link.group(1)), "name": text_of(name.group(1)) if name else ""})
        nxt = re.search(r'href="([^"]+[?&]page=\d+)"[^>]*rel="next"', page)
        if not nxt:
            break
        url = html.unescape(nxt.group(1))
    return subjects


def section_counts(session, subject_id):
    """How many items each section holds, e.g. {1: 0, 2: 6, 3: 0, 4: 1, 5: 29}."""
    page = get(session, f"{BASE}/dashboard/subject/{subject_id}/subject_material").text
    counts = {}
    for count, section in re.findall(
        r"<h2>\s*[^<]*?(\d+)\s*</h2>.*?/subject_material/(\d)\"", page, re.S
    ):
        counts[int(section)] = int(count)
    return counts


def section_items(session, subject_id, section):
    """Items of one section page: [{"title", "body", "links": [...]}], newest first."""
    page = get(session, f"{BASE}/dashboard/subject/{subject_id}/subject_material/{section}").text
    items = []
    for card in page.split('<div class="card">')[1:]:
        content = card.split('class="modal')[0]  # each card is followed by a delete dialog
        title = re.search(r"<h3>(.*?)</h3>", content, re.S)
        if not title:
            continue
        body = re.search(r"<p>(.*?)</p>", content, re.S)
        links = [html.unescape(h) for h in re.findall(r'href="([^"]+)"', content)]
        links += re.findall(r"https?://[^\s<\"']+", text_of(body.group(1)) if body else "")
        items.append({
            "title": text_of(title.group(1))[:200],
            "body": text_of(body.group(1))[:1000] if body else "",
            "links": list(dict.fromkeys(l for l in links if l.startswith("http"))),
        })
    return items


def link_key(url):
    """A stable id for any other link on a card (slides, YouTube, Drive folders...), or None
    for the platform's own buttons (edit, delete, dashboard pages)."""
    if not url.startswith("http") or url.startswith(f"{BASE}/dashboard") or url.rstrip("/") == BASE:
        return None
    return "link:" + hashlib.sha1(url.encode()).hexdigest()[:24]


def file_key(url):
    """A stable id for a downloadable file, or None for links we don't read (Zoom, Teams...).

    /storage/<id>/<name>  -> "storage:<id>"
    Google Sheets         -> "gsheet:<id>"
    Google Drive file     -> "gdrive:<id>"
    """
    if m := re.match(rf"{re.escape(BASE)}/storage/(\d+)/[^/]+$", url):
        return f"storage:{m.group(1)}"
    if m := re.search(r"docs\.google\.com/spreadsheets/d/([\w-]{20,})", url):
        return f"gsheet:{m.group(1)}"
    if m := re.search(r"drive\.google\.com/file/d/([\w-]{20,})", url):
        return f"gdrive:{m.group(1)}"
    return None


def download_url(key, url):
    """Where to fetch the file's bytes from."""
    kind, ident = key.split(":", 1)
    if kind == "gsheet":
        return f"https://docs.google.com/spreadsheets/d/{ident}/export?format=xlsx"
    if kind == "gdrive":
        return f"https://drive.google.com/uc?export=download&id={ident}"
    return url


def download(session, key, url, max_bytes=8_000_000):
    """The file's bytes and content type, or (None, reason) when it can't or shouldn't be read.

    Grade and schedule files are small (under 2 MB); bigger files are books and are skipped.
    """
    time.sleep(PAUSE)
    with session.get(download_url(key, url), timeout=TIMEOUT, stream=True) as response:
        if response.status_code != 200:
            return None, f"HTTP {response.status_code}"
        size = int(response.headers.get("Content-Length") or 0)
        if size > max_bytes:
            return None, "too big"
        data = response.raw.read(max_bytes + 1, decode_content=True)
        if len(data) > max_bytes:
            return None, "too big"
        return data, response.headers.get("Content-Type", "")
