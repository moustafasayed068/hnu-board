def site(request):
    """Things the base template needs on every page."""
    from django.conf import settings

    from .me import SESSION_KEY
    from .models import SiteNotice
    from .summaries import catalog

    return {
        "GOATCOUNTER_CODE": settings.GOATCOUNTER_CODE,
        "site_notice": SiteNotice.current() if not request.path.startswith("/manage/") else None,
        "summaries_promo": summaries_promo(request, SESSION_KEY, catalog),
    }


def summaries_promo(request, session_key, catalog):
    """The "new section: Summaries" card, for visitors who are not logged in to My Board.
    Public pages only; closing it is remembered on the device (summaries-promo.js)."""
    if request.path.startswith(("/me/", "/manage/", "/ingest/", "/telegram/")):
        return None
    if request.session.get(session_key):
        return None
    subjects = catalog()
    if not subjects:
        return None
    return {"subjects": [s["title"] for s in subjects], "total": sum(len(s["files"]) for s in subjects)}
