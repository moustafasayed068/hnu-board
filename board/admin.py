import re

from django.contrib import admin

from .models import (
    AcademicYear, Course, EbookFile, EbookSubject, LoginCode, Post, Program, SiteNotice, StudentRecord,
)
from .my_board import unreverse


@admin.register(AcademicYear)
class AcademicYearAdmin(admin.ModelAdmin):
    list_display = ["number", "name"]


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "is_active"]
    prepopulated_fields = {"slug": ["name"]}
    search_fields = ["name", "slug"]


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "year", "semester"]
    list_filter = ["year", "semester", "programs"]
    search_fields = ["code", "name"]  # also powers the course autocomplete on posts
    filter_horizontal = ["programs"]


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    """TAs see, edit and delete only their own posts. Superusers manage everything."""

    list_display = ["title", "kind", "course", "year", "program", "deadline", "published_at", "created_by"]
    list_filter = ["kind", "year", "program", "created_by"]  # filter by the bot to review imports
    search_fields = ["title", "body"]
    autocomplete_fields = ["course"]
    readonly_fields = ["created_by", "created_at", "updated_at", "source_id"]

    def _owns(self, request, obj):
        return obj is None or request.user.is_superuser or obj.created_by_id == request.user.pk

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(created_by=request.user)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._owns(request, obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and self._owns(request, obj)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(SiteNotice)
class SiteNoticeAdmin(admin.ModelAdmin):
    """"What's new" banner. Superusers only (TAs have no permission on this model)."""

    list_display = ["text", "is_active", "created_at"]
    list_editable = ["is_active"]


class SuperuserOnlyAdmin(admin.ModelAdmin):
    """My Board data holds students' grades: only superusers may see it, never TAs."""

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False  # only the worker adds these


@admin.register(EbookSubject)
class EbookSubjectAdmin(SuperuserOnlyAdmin):
    list_display = ["name", "subject_id", "level", "program", "checked_at"]
    list_filter = ["level", "program"]
    fields = ["name", "subject_id", "level", "program", "counts", "checked_at"]
    readonly_fields = ["subject_id", "counts", "checked_at"]


@admin.register(EbookFile)
class EbookFileAdmin(SuperuserOnlyAdmin):
    """To hide a wrongly read file from students, tick "is hidden" (deleting it means the worker reads it again)."""

    list_display = ["title", "subject", "kind", "out_of", "row_count", "is_hidden", "found_at"]
    list_filter = ["kind", "is_hidden", "subject"]
    list_editable = ["kind", "out_of", "is_hidden"]
    search_fields = ["title", "key"]
    readonly_fields = ["key", "subject", "section", "url", "found_at"]

    @admin.display(description="student rows")
    def row_count(self, obj):
        return obj.records.count()


@admin.register(LoginCode)
class LoginCodeAdmin(SuperuserOnlyAdmin):
    """Who used My Board: every code request, whether they logged in, and codes from levels not covered yet."""

    list_display = ["student_code", "student_name", "email", "status", "attempts", "created_at"]
    list_filter = ["used", "covered", "created_at"]
    search_fields = ["student_code", "email"]
    date_hierarchy = "created_at"
    fields = ["student_code", "email", "covered", "used", "cleared", "attempts", "created_at"]
    readonly_fields = fields
    actions = ["reset_login_limits"]

    @admin.action(description="Reset login limits for the selected students")
    def reset_login_limits(self, request, queryset):
        """Unblock a student: their unused codes stop counting (3 per hour, 5 tries) so they can ask for a new one.

        The rows stay in the log, marked "reset". An action, not an edit: the log itself stays read-only.
        """
        codes = set(queryset.values_list("student_code", flat=True))
        count = LoginCode.objects.filter(
            student_code__in=codes, covered=True, used=False, cleared=False
        ).update(cleared=True)
        self.message_user(
            request, f"Reset {count} code(s) for {len(codes)} student(s). They can ask for a new code now."
        )

    def has_change_permission(self, request, obj=None):
        return False  # a log: view only

    @admin.display(description="name")
    def student_name(self, obj):
        """The name column of any file that holds this code (empty for codes not covered)."""
        for record in StudentRecord.objects.filter(student_code=obj.student_code)[:5]:
            for header, value in record.cells:
                if re.search(r"name|اسم|الاسم", header, re.I) and str(value).strip():
                    return unreverse(str(value).strip())
        return ""

    def changelist_view(self, request, extra_context=None):
        students = LoginCode.objects.filter(used=True).values("student_code").distinct().count()
        waiting = LoginCode.objects.filter(covered=False).values("student_code").distinct().count()
        title = f"My Board logins: {students} students logged in, {waiting} from levels not covered yet"
        return super().changelist_view(request, {"title": title, **(extra_context or {})})
