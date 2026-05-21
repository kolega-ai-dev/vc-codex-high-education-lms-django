from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import (
    APIKey,
    Assignment,
    AssignmentExtension,
    Cohort,
    Course,
    CourseStaff,
    DiscussionComment,
    DiscussionThread,
    Document,
    ImportJob,
    Submission,
    SupportNote,
    UserProfile,
    WebhookEndpoint,
)


class DateInput(forms.DateInput):
    input_type = "date"


class DateTimeInput(forms.DateTimeInput):
    input_type = "datetime-local"


def validate_uploaded_file(uploaded_file, allowed_extensions=None):
    allowed = allowed_extensions or settings.LMS_ALLOWED_FILE_EXTENSIONS
    suffix = Path(uploaded_file.name).suffix.lower()
    if suffix not in allowed:
        raise ValidationError(f"File type {suffix or '(none)'} is not allowed.")
    if uploaded_file.size > settings.LMS_MAX_UPLOAD_BYTES:
        raise ValidationError("File exceeds the configured upload size limit.")


class InviteForm(forms.Form):
    email = forms.EmailField()
    role = forms.ChoiceField(choices=UserProfile.Role.choices)
    expires_in_days = forms.IntegerField(min_value=1, max_value=30, initial=7)


class InvitationAcceptanceForm(UserCreationForm):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    phone = forms.CharField(max_length=40, required=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "password1", "password2")


class ProfileForm(forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField()
    phone = forms.CharField(max_length=40, required=False)
    timezone = forms.CharField(max_length=80, required=False)


class AdminUserForm(forms.Form):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    role = forms.ChoiceField(choices=UserProfile.Role.choices)
    is_active = forms.BooleanField(required=False)
    phone = forms.CharField(max_length=40, required=False)
    student_id = forms.CharField(max_length=40, required=False)
    employee_id = forms.CharField(max_length=40, required=False)
    support_summary = forms.CharField(widget=forms.Textarea, required=False)


class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["title", "slug", "code", "description", "level", "status", "enrollment_mode"]


class CourseResourceForm(forms.Form):
    title = forms.CharField(max_length=180, required=False)
    file = forms.FileField()
    category = forms.ChoiceField(
        choices=[
            (Document.Category.COURSE_RESOURCE, "Course resource"),
            (Document.Category.ASSIGNMENT_BRIEF, "Assignment brief"),
        ]
    )

    def clean_file(self):
        uploaded = self.cleaned_data["file"]
        validate_uploaded_file(uploaded)
        return uploaded


class CohortForm(forms.ModelForm):
    class Meta:
        model = Cohort
        fields = ["course", "name", "starts_on", "ends_on", "capacity", "status"]
        widgets = {"starts_on": DateInput(), "ends_on": DateInput()}


class CourseStaffForm(forms.ModelForm):
    class Meta:
        model = CourseStaff
        fields = ["course", "user", "staff_role", "is_primary"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(
            profile__role__in=[UserProfile.Role.INSTRUCTOR, UserProfile.Role.TEACHING_ASSISTANT],
            is_active=True,
        ).order_by("last_name", "username")


class AssignmentForm(forms.ModelForm):
    due_at = forms.DateTimeField(widget=DateTimeInput(), input_formats=["%Y-%m-%dT%H:%M"])
    available_from = forms.DateTimeField(widget=DateTimeInput(), input_formats=["%Y-%m-%dT%H:%M"])

    class Meta:
        model = Assignment
        fields = [
            "course",
            "title",
            "description",
            "instructions",
            "rubric",
            "available_from",
            "due_at",
            "allowed_file_types",
            "max_points",
            "status",
        ]

    def __init__(self, *args, course_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if course_queryset is not None:
            self.fields["course"].queryset = course_queryset


class AssignmentExtensionForm(forms.ModelForm):
    extended_due_at = forms.DateTimeField(widget=DateTimeInput(), input_formats=["%Y-%m-%dT%H:%M"])

    class Meta:
        model = AssignmentExtension
        fields = ["student", "extended_due_at", "reason"]

    def __init__(self, *args, assignment=None, **kwargs):
        super().__init__(*args, **kwargs)
        if assignment is not None:
            student_ids = assignment.course.cohorts.filter(
                enrollments__status__in=["active", "completed"]
            ).values_list("enrollments__student_id", flat=True)
            self.fields["student"].queryset = User.objects.filter(id__in=student_ids).order_by(
                "last_name", "username"
            )


class SubmissionForm(forms.Form):
    text = forms.CharField(widget=forms.Textarea, required=False)
    attachment = forms.FileField(required=False)

    def __init__(self, *args, assignment, submission=None, **kwargs):
        self.assignment = assignment
        self.submission = submission
        super().__init__(*args, **kwargs)
        if submission:
            self.fields["text"].initial = submission.text

    def clean_attachment(self):
        uploaded = self.cleaned_data.get("attachment")
        if not uploaded:
            return uploaded
        allowed = {
            item.strip().lower()
            for item in self.assignment.allowed_file_types.split(",")
            if item.strip()
        }
        allowed &= settings.LMS_ALLOWED_FILE_EXTENSIONS
        validate_uploaded_file(uploaded, allowed)
        return uploaded

    def clean(self):
        cleaned = super().clean()
        text = cleaned.get("text", "").strip()
        attachment = cleaned.get("attachment")
        if not text and not attachment and not (self.submission and self.submission.attachments.exists()):
            raise ValidationError("Provide submission text or attach a file.")
        if self.submission and not self.submission.can_student_replace():
            raise ValidationError("This submission can no longer be replaced.")
        return cleaned


class GradeForm(forms.ModelForm):
    needs_resubmission = forms.BooleanField(required=False)

    class Meta:
        model = Submission
        fields = ["draft_grade", "draft_feedback", "instructor_notes", "needs_resubmission"]

    def clean_draft_grade(self):
        grade = self.cleaned_data.get("draft_grade")
        if grade is not None and grade > self.instance.assignment.max_points:
            raise ValidationError("Grade cannot exceed assignment max points.")
        return grade


class DiscussionThreadForm(forms.ModelForm):
    class Meta:
        model = DiscussionThread
        fields = ["title", "body", "visibility", "is_pinned"]

    def __init__(self, *args, can_create_staff_thread=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_create_staff_thread:
            self.fields["visibility"].choices = [(DiscussionThread.Visibility.COURSE, "Course")]
            self.fields["is_pinned"].widget = forms.HiddenInput()


class DiscussionCommentForm(forms.ModelForm):
    class Meta:
        model = DiscussionComment
        fields = ["body"]


class ImportUploadForm(forms.Form):
    import_type = forms.ChoiceField(choices=ImportJob.ImportType.choices)
    file = forms.FileField()

    def clean_file(self):
        uploaded = self.cleaned_data["file"]
        if Path(uploaded.name).suffix.lower() != ".csv":
            raise ValidationError("Only CSV imports are supported.")
        validate_uploaded_file(uploaded, {".csv"})
        return uploaded


class ExportFilterForm(forms.Form):
    EXPORT_CHOICES = [
        ("grades", "Grades"),
        ("submissions", "Submissions"),
        ("progress", "Progress"),
    ]
    FORMAT_CHOICES = [("csv", "CSV"), ("json", "JSON")]

    report = forms.ChoiceField(choices=EXPORT_CHOICES)
    file_format = forms.ChoiceField(choices=FORMAT_CHOICES)
    course = forms.ModelChoiceField(queryset=Course.objects.none(), required=False)
    status = forms.CharField(required=False)
    start_date = forms.DateField(widget=DateInput(), required=False)
    end_date = forms.DateField(widget=DateInput(), required=False)

    def __init__(self, *args, course_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["course"].queryset = course_queryset or Course.objects.none()


class APIKeyForm(forms.ModelForm):
    class Meta:
        model = APIKey
        fields = ["name"]


class WebhookEndpointForm(forms.ModelForm):
    class Meta:
        model = WebhookEndpoint
        fields = ["name", "target_url", "event", "is_active"]


class SupportNoteForm(forms.ModelForm):
    class Meta:
        model = SupportNote
        fields = ["summary", "private_note", "status"]


class SearchForm(forms.Form):
    q = forms.CharField(required=False, label="Search")
    status = forms.CharField(required=False)
    user = forms.CharField(required=False)
    date_from = forms.DateField(widget=DateInput(), required=False)
    date_to = forms.DateField(widget=DateInput(), required=False)
