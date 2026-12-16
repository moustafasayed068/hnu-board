"""My Board: a student's own quiz times, schedules and grades, read from the e-books platform.

The rest of the site stays public and account-free. Only this page needs a login, and the
login proves the student owns the code: a one-time code is emailed to their university
address, whose name ends in the last 7 digits of the student code
(931230306 -> Mostafa.Ammar.1230306@cit.hnu.edu.eg). Nobody else can read that inbox.
"""
import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from django import forms
from django.conf import settings
from django.core.mail import send_mail
from django.db.models import Max
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .materials import can_mark, materials_page, online_for
from .models import EbookSubject, LoginCode, StudentRecord, StudyMark
from .my_board import build_page

SESSION_KEY = "my_board_code"
PENDING_KEY = "my_board_pending"
NEXT_KEY = "my_board_next"
# Pages a login can return to (?next=summaries from the "new section" card). A fixed list, so
# ?next= can never send someone to another site.
NEXT_PAGES = {"summaries": "board:me_summaries"}
CODE_LIFETIME = timedelta(minutes=10)
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 3
STAY_LOGGED_IN = 60 * 60 * 24 * 30  # seconds


class LoginForm(forms.Form):
    student_code = forms.RegexField(regex=r"^9\d{8}$", max_length=9, label="Student code",
                                    error_messages={"invalid": "A student code has 9 digits, like 931230306."})
    email = forms.EmailField(label="University email")

    def clean(self):
        data = super().clean()
        code, email = data.get("student_code"), (data.get("email") or "").strip()
        if code and email and not email_matches(code, email):
            raise forms.ValidationError(
                f"Use your university email (…{code[-7:]}@{settings.STUDENT_EMAIL_DOMAIN}) "
                "that belongs to this student code."
            )
        return data


class VerifyForm(forms.Form):
    code = forms.RegexField(regex=r"^\d{6}$", max_length=6, label="6-digit code",
                            error_messages={"invalid": "Type the 6 digits from the email."})


def email_matches(student_code, email):
    """True if the university address ends in the code's last 7 digits, at our domain,
    or if the owner allowed this exact email for this code (MY_BOARD_EXTRA_EMAILS)."""
    if settings.MY_BOARD_EXTRA_EMAILS.get(student_code) == email.strip().lower():
        return True
    domain = re.escape(settings.STUDENT_EMAIL_DOMAIN)
    return bool(re.fullmatch(rf"[^@\s]*?{student_code[-7:]}@{domain}", email, re.IGNORECASE))


def hash_code(student_code, one_time_code):
    """Store only a keyed hash, so a database copy doesn't reveal live codes."""
    message = f"{student_code}:{one_time_code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def logged_in_code(request):
    return request.session.get(SESSION_KEY)


def remember_next(request, name):
    """Remember which My Board page to open after login (only names in NEXT_PAGES)."""
    if name in NEXT_PAGES:
        request.session[NEXT_KEY] = name


def after_login(request):
    return redirect(NEXT_PAGES.get(request.session.pop(NEXT_KEY, None), "board:me"))


@require_safe
def my_board(request):
    code = logged_in_code(request)
    if not code:
        return redirect("board:me_login")
    page = build_page(code)
    checked = EbookSubject.objects.aggregate(last=Max("checked_at"))["last"]
    return render(request, "board/me.html", {"student_code": code, "checked_at": checked, **page,
                                             **online_for(code)})


@require_http_methods(["GET", "POST"])
def me_login(request):
    remember_next(request, request.GET.get("next"))
    if logged_in_code(request):
        return after_login(request)
    form = LoginForm(request.POST or None)
    context = {"form": form, "enabled": settings.MY_BOARD_ENABLED,
               "contact_url": settings.MY_BOARD_CONTACT_URL}
    if request.method == "POST" and settings.MY_BOARD_ENABLED and form.is_valid():
        code, email = form.cleaned_data["student_code"], form.cleaned_data["email"].strip()
        if not StudentRecord.objects.filter(student_code=code).exists():
            # Their level/program has no account feeding the worker yet: say so, send nothing.
            # The owner sees these tries in the admin, to know which levels to add.
            LoginCode.objects.get_or_create(student_code=code, email=email, covered=False)
            context["not_covered"] = True
            return render(request, "board/me_login.html", context)
        hour_ago = timezone.now() - timedelta(hours=1)
        if LoginCode.objects.filter(student_code=code, covered=True, cleared=False, created_at__gte=hour_ago).count() >= MAX_CODES_PER_HOUR:
            form.add_error(None, "Too many codes sent in the last hour. Try again later.")
            return render(request, "board/me_login.html", context)

        one_time_code = f"{secrets.randbelow(1_000_000):06d}"
        login_code = LoginCode.objects.create(
            student_code=code, email=email, code_hash=hash_code(code, one_time_code)
        )
        try:
            send_mail(
                "Your HNU Board code",
                f"Your code is {one_time_code}\n\nIt works for 10 minutes. "
                "If you didn't ask for it, ignore this email.",
                settings.DEFAULT_FROM_EMAIL,
                [email],
            )
        except Exception:
            login_code.delete()
            form.add_error(None, "We couldn't send the email right now. Try again in a few minutes.")
            return render(request, "board/me_login.html", context)
        request.session[PENDING_KEY] = login_code.pk
        return redirect("board:me_verify")
    return render(request, "board/me_login.html", context)


@require_http_methods(["GET", "POST"])
def me_verify(request):
    pending = LoginCode.objects.filter(pk=request.session.get(PENDING_KEY), covered=True, used=False, cleared=False).first()
    if pending is None:
        return redirect("board:me_login")
    form = VerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        expired = timezone.now() - pending.created_at > CODE_LIFETIME
        if expired or pending.attempts >= MAX_ATTEMPTS:
            form.add_error(None, "This code has expired. Ask for a new one.")
        elif not hmac.compare_digest(pending.code_hash, hash_code(pending.student_code, form.cleaned_data["code"])):
            pending.attempts += 1
            pending.save(update_fields=["attempts"])
            form.add_error("code", f"Wrong code. {MAX_ATTEMPTS - pending.attempts} tries left.")
        else:
            pending.used = True
            pending.save(update_fields=["used"])
            request.session.cycle_key()  # a new session id after login
            request.session.pop(PENDING_KEY, None)
            request.session[SESSION_KEY] = pending.student_code
            request.session.set_expiry(STAY_LOGGED_IN)
            return after_login(request)
    return render(request, "board/me_verify.html", {"form": form, "email": pending.email})


@require_POST
def me_logout(request):
    request.session.flush()
    return redirect("board:list")


@require_safe
def me_materials(request):
    code = logged_in_code(request)
    if not code:
        return redirect("board:me_login")
    return render(request, "board/me_materials.html", {"student_code": code, **materials_page(code)})


@require_POST
def me_mark(request, file_id):
    """Tick or untick one item as studied. The student's only write on the site (owner-approved)."""
    code = logged_in_code(request)
    if not code:
        return redirect("board:me_login")
    if not can_mark(code, file_id):
        raise Http404
    mark, created = StudyMark.objects.get_or_create(student_code=code, file_id=file_id)
    if not created:
        mark.delete()
    return redirect(f"{reverse('board:me_materials')}#f{file_id}")
