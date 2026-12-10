from django.urls import path

from . import ebooks, ingest, me, summaries, telegram, views

app_name = "board"

urlpatterns = [
    path("", views.board_list, name="list"),
    path("post/<int:pk>/", views.post_detail, name="post_detail"),
    path("post/<int:pk>/calendar.ics", views.post_calendar, name="post_calendar"),
    # WhatsApp import, used only by whatsapp-bot/ (see board/ingest.py)
    path("ingest/", ingest.ingest_post, name="ingest_post"),
    path("ingest/courses/", ingest.ingest_courses, name="ingest_courses"),
    # My Board: a student's own quiz times and grades (login by university email, board/me.py)
    path("me/", me.my_board, name="me"),
    path("me/login/", me.me_login, name="me_login"),
    path("me/verify/", me.me_verify, name="me_verify"),
    path("me/logout/", me.me_logout, name="me_logout"),
    path("me/materials/", me.me_materials, name="me_materials"),
    path("me/materials/<int:file_id>/done/", me.me_mark, name="me_mark"),
    path("me/summaries/", summaries.summaries_page, name="me_summaries"),
    path("me/summaries/<slug:subject>/<slug:slug>.pdf", summaries.summary_file, name="me_summary_file"),
    # E-books import, used only by ebooks-worker/ (see board/ebooks.py)
    path("ingest/ebooks/", ebooks.ebooks_ingest, name="ebooks_ingest"),
    path("ingest/ebooks/state/", ebooks.ebooks_state, name="ebooks_state"),
    # Telegram import: Telegram calls this when you forward a post to the bot (see board/telegram.py)
    path("telegram/<str:secret>/", telegram.telegram_webhook, name="telegram_webhook"),
]
