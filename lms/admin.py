from django.contrib import admin

from .models import (
    APIKey,
    Assignment,
    AssignmentExtension,
    AuditLog,
    Cohort,
    Course,
    CourseModule,
    CourseStaff,
    DiscussionComment,
    DiscussionThread,
    Document,
    Enrollment,
    GradeChange,
    ImportJob,
    Invitation,
    Lesson,
    Notification,
    Submission,
    SupportNote,
    UserProfile,
    WebhookEndpoint,
)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "student_id", "employee_id", "updated_at")
    list_filter = ("role",)
    search_fields = ("user__username", "user__email", "display_name", "student_id", "employee_id")


class CourseStaffInline(admin.TabularInline):
    model = CourseStaff
    extra = 0


class ModuleInline(admin.TabularInline):
    model = CourseModule
    extra = 0


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("code", "title", "status", "enrollment_mode")
    list_filter = ("status", "enrollment_mode")
    search_fields = ("code", "title")
    prepopulated_fields = {"slug": ("title",)}
    inlines = [CourseStaffInline, ModuleInline]


@admin.register(Cohort)
class CohortAdmin(admin.ModelAdmin):
    list_display = ("name", "course", "starts_on", "ends_on", "status", "capacity")
    list_filter = ("status", "course")
    search_fields = ("name", "course__code", "course__title")


@admin.register(Enrollment)
class EnrollmentAdmin(admin.ModelAdmin):
    list_display = ("student", "cohort", "status", "progress_percent")
    list_filter = ("status", "cohort__course")
    search_fields = ("student__username", "student__email", "cohort__name")


@admin.register(Assignment)
class AssignmentAdmin(admin.ModelAdmin):
    list_display = ("title", "course", "status", "due_at", "max_points")
    list_filter = ("status", "course")
    search_fields = ("title", "course__code")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("assignment", "student", "status", "draft_grade", "released_grade", "submitted_at")
    list_filter = ("status", "assignment__course")
    search_fields = ("student__username", "assignment__title")


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("original_name", "category", "uploaded_by", "course", "assignment", "submission", "created_at")
    list_filter = ("category", "created_at")
    search_fields = ("original_name", "uploaded_by__username")


admin.site.register(AssignmentExtension)
admin.site.register(AuditLog)
admin.site.register(APIKey)
admin.site.register(CourseModule)
admin.site.register(DiscussionComment)
admin.site.register(DiscussionThread)
admin.site.register(GradeChange)
admin.site.register(ImportJob)
admin.site.register(Invitation)
admin.site.register(Lesson)
admin.site.register(Notification)
admin.site.register(SupportNote)
admin.site.register(WebhookEndpoint)
