import hashlib
import secrets
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone


def upload_to(instance, filename):
    suffix = Path(filename).suffix.lower()
    return f"lms/{instance.category}/{timezone.now():%Y/%m}/{uuid.uuid4().hex}{suffix}"


def invitation_token():
    return secrets.token_urlsafe(32)


def webhook_secret():
    return secrets.token_urlsafe(24)


class UserProfile(models.Model):
    class Role(models.TextChoices):
        SCHOOL_ADMIN = "school_admin", "School admin"
        INSTRUCTOR = "instructor", "Instructor"
        TEACHING_ASSISTANT = "teaching_assistant", "Teaching assistant"
        STUDENT = "student", "Student"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=32, choices=Role.choices, default=Role.STUDENT)
    display_name = models.CharField(max_length=160, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    student_id = models.CharField(max_length=40, blank=True)
    employee_id = models.CharField(max_length=40, blank=True)
    timezone = models.CharField(max_length=80, default="Europe/London")
    support_summary = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.display_name or self.user.get_full_name() or self.user.username


class Invitation(models.Model):
    email = models.EmailField()
    role = models.CharField(max_length=32, choices=UserProfile.Role.choices)
    token = models.CharField(max_length=64, unique=True, default=invitation_token)
    invited_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="sent_invitations")
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_usable(self):
        return self.accepted_at is None and self.expires_at > timezone.now()

    def __str__(self):
        return f"{self.email} ({self.get_role_display()})"


class Course(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    class EnrollmentMode(models.TextChoices):
        OPEN = "open", "Open enrollment"
        APPROVAL = "approval", "Requires approval"
        INVITE_ONLY = "invite_only", "Invite only"

    title = models.CharField(max_length=180)
    slug = models.SlugField(unique=True)
    code = models.CharField(max_length=24, unique=True)
    description = models.TextField()
    level = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT)
    enrollment_mode = models.CharField(
        max_length=24, choices=EnrollmentMode.choices, default=EnrollmentMode.OPEN
    )
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="created_courses")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.title}"

    def get_absolute_url(self):
        return reverse("course_detail", args=[self.pk])


class CourseStaff(models.Model):
    class StaffRole(models.TextChoices):
        INSTRUCTOR = "instructor", "Instructor"
        TEACHING_ASSISTANT = "teaching_assistant", "Teaching assistant"

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="staff_assignments")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="course_staff_assignments")
    staff_role = models.CharField(max_length=32, choices=StaffRole.choices)
    is_primary = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["course", "user"], name="unique_course_staff_user")
        ]

    def __str__(self):
        return f"{self.user} on {self.course} as {self.staff_role}"


class Cohort(models.Model):
    class Status(models.TextChoices):
        PLANNING = "planning", "Planning"
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="cohorts")
    name = models.CharField(max_length=140)
    starts_on = models.DateField()
    ends_on = models.DateField()
    capacity = models.PositiveIntegerField(default=30)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PLANNING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-starts_on", "course__code"]
        constraints = [models.UniqueConstraint(fields=["course", "name"], name="unique_course_cohort_name")]

    def clean(self):
        if self.ends_on < self.starts_on:
            raise ValidationError({"ends_on": "Cohort end date must be on or after the start date."})

    def __str__(self):
        return f"{self.course.code} {self.name}"


class Enrollment(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        ACTIVE = "active", "Active"
        WAITLISTED = "waitlisted", "Waitlisted"
        COMPLETED = "completed", "Completed"
        DROPPED = "dropped", "Dropped"

    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, related_name="enrollments")
    student = models.ForeignKey(User, on_delete=models.CASCADE, related_name="enrollments")
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.REQUESTED)
    enrolled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="created_enrollments")
    progress_percent = models.PositiveIntegerField(default=0)
    last_active_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["cohort__course__code", "student__last_name", "student__username"]
        constraints = [models.UniqueConstraint(fields=["cohort", "student"], name="unique_student_cohort")]

    def clean(self):
        if self.student_id and getattr(self.student, "profile", None):
            if self.student.profile.role != UserProfile.Role.STUDENT:
                raise ValidationError({"student": "Only student accounts can be enrolled."})
        if self.progress_percent > 100:
            raise ValidationError({"progress_percent": "Progress cannot exceed 100 percent."})

    def __str__(self):
        return f"{self.student} in {self.cohort}"


class CourseModule(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="modules")
    title = models.CharField(max_length=180)
    position = models.PositiveIntegerField(default=1)
    summary = models.TextField(blank=True)

    class Meta:
        ordering = ["position", "title"]

    def __str__(self):
        return f"{self.course.code}: {self.title}"


class Lesson(models.Model):
    module = models.ForeignKey(CourseModule, on_delete=models.CASCADE, related_name="lessons")
    title = models.CharField(max_length=180)
    position = models.PositiveIntegerField(default=1)
    body = models.TextField()
    is_preview = models.BooleanField(default=False)

    class Meta:
        ordering = ["position", "title"]

    def __str__(self):
        return self.title


class Assignment(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        CLOSED = "closed", "Closed"
        ARCHIVED = "archived", "Archived"

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="assignments")
    title = models.CharField(max_length=180)
    description = models.TextField()
    instructions = models.TextField()
    rubric = models.TextField()
    due_at = models.DateTimeField()
    available_from = models.DateTimeField(default=timezone.now)
    allowed_file_types = models.CharField(max_length=160, default=".pdf,.docx,.txt,.zip")
    max_points = models.PositiveIntegerField(default=100)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="created_assignments")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_at", "title"]

    def clean(self):
        if self.max_points <= 0:
            raise ValidationError({"max_points": "Assignments must be worth at least one point."})
        if self.due_at <= self.available_from:
            raise ValidationError({"due_at": "Due date must be after the available date."})
        allowed = [item.strip() for item in self.allowed_file_types.split(",") if item.strip()]
        if not allowed or any(not item.startswith(".") for item in allowed):
            raise ValidationError({"allowed_file_types": "Use comma-separated extensions such as .pdf,.docx."})

    @property
    def is_open_for_submission(self):
        return self.status == self.Status.PUBLISHED and self.available_from <= timezone.now()

    def transition_to(self, new_status):
        allowed = {
            self.Status.DRAFT: {self.Status.PUBLISHED, self.Status.ARCHIVED},
            self.Status.PUBLISHED: {self.Status.CLOSED, self.Status.ARCHIVED, self.Status.DRAFT},
            self.Status.CLOSED: {self.Status.PUBLISHED, self.Status.ARCHIVED},
            self.Status.ARCHIVED: set(),
        }
        if new_status not in allowed[self.status]:
            raise ValidationError(f"Cannot move assignment from {self.status} to {new_status}.")
        self.status = new_status

    def __str__(self):
        return f"{self.course.code}: {self.title}"


class AssignmentExtension(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="extensions")
    student = models.ForeignKey(User, on_delete=models.CASCADE, related_name="assignment_extensions")
    extended_due_at = models.DateTimeField()
    reason = models.TextField()
    granted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="granted_extensions")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["assignment", "student"], name="unique_assignment_extension")
        ]

    def clean(self):
        if self.extended_due_at <= self.assignment.due_at:
            raise ValidationError({"extended_due_at": "Extension must be after the original due date."})

    def __str__(self):
        return f"{self.assignment} extension for {self.student}"


class Submission(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        SUBMITTED = "submitted", "Submitted"
        LATE = "late", "Late"
        NEEDS_RESUBMISSION = "needs_resubmission", "Needs resubmission"
        GRADED = "graded", "Graded"
        RELEASED = "released", "Released"

    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="submissions")
    student = models.ForeignKey(User, on_delete=models.CASCADE, related_name="submissions")
    text = models.TextField(blank=True)
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.NOT_STARTED)
    submitted_at = models.DateTimeField(null=True, blank=True)
    grading_started_at = models.DateTimeField(null=True, blank=True)
    draft_grade = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    released_grade = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    draft_feedback = models.TextField(blank=True)
    released_feedback = models.TextField(blank=True)
    instructor_notes = models.TextField(blank=True)
    graded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="graded_submissions")
    released_at = models.DateTimeField(null=True, blank=True)
    attempt_number = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["assignment__due_at", "student__last_name", "student__username"]
        constraints = [models.UniqueConstraint(fields=["assignment", "student"], name="unique_student_assignment_submission")]

    def clean(self):
        if self.student_id and getattr(self.student, "profile", None):
            if self.student.profile.role != UserProfile.Role.STUDENT:
                raise ValidationError({"student": "Only student accounts can submit assignments."})
        if self.draft_grade is not None and self.draft_grade > self.assignment.max_points:
            raise ValidationError({"draft_grade": "Draft grade cannot exceed assignment max points."})
        if self.released_grade is not None and self.released_grade > self.assignment.max_points:
            raise ValidationError({"released_grade": "Released grade cannot exceed assignment max points."})

    def effective_due_at(self):
        extension = self.assignment.extensions.filter(student=self.student).first()
        return extension.extended_due_at if extension else self.assignment.due_at

    def can_student_replace(self):
        if self.status in {self.Status.GRADED, self.Status.RELEASED}:
            return False
        if self.grading_started_at:
            return False
        return timezone.now() <= self.effective_due_at() or self.status == self.Status.NEEDS_RESUBMISSION

    def mark_submitted(self):
        now = timezone.now()
        self.submitted_at = now
        self.attempt_number += 1
        self.status = self.Status.LATE if now > self.effective_due_at() else self.Status.SUBMITTED

    def release_grade(self, released_by):
        if self.draft_grade is None:
            raise ValidationError("A draft grade is required before release.")
        self.released_grade = self.draft_grade
        self.released_feedback = self.draft_feedback
        self.released_at = timezone.now()
        self.graded_by = released_by
        self.status = self.Status.RELEASED

    def __str__(self):
        return f"{self.assignment} - {self.student}"


class GradeChange(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="grade_changes")
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="grade_changes")
    old_grade = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    new_grade = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    old_status = models.CharField(max_length=32, blank=True)
    new_status = models.CharField(max_length=32, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Grade change for {self.submission_id} at {self.created_at:%Y-%m-%d}"


class Document(models.Model):
    class Category(models.TextChoices):
        COURSE_RESOURCE = "course_resource", "Course resource"
        ASSIGNMENT_BRIEF = "assignment_brief", "Assignment brief"
        SUBMISSION_ATTACHMENT = "submission_attachment", "Submission attachment"
        FEEDBACK_ATTACHMENT = "feedback_attachment", "Feedback attachment"
        IMPORT_FILE = "import_file", "Import file"
        EXPORT_FILE = "export_file", "Export file"

    file = models.FileField(upload_to=upload_to)
    original_name = models.CharField(max_length=255)
    category = models.CharField(max_length=40, choices=Category.choices)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="uploaded_documents")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, null=True, blank=True, related_name="documents")
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, null=True, blank=True, related_name="documents")
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, null=True, blank=True, related_name="attachments")
    content_type = models.CharField(max_length=120, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def clean(self):
        suffix = Path(self.original_name).suffix.lower()
        if suffix not in settings.LMS_ALLOWED_FILE_EXTENSIONS:
            raise ValidationError({"original_name": f"File type {suffix or '(none)'} is not allowed."})
        if self.size_bytes and self.size_bytes > settings.LMS_MAX_UPLOAD_BYTES:
            raise ValidationError({"size_bytes": "File exceeds the configured upload size limit."})

    def __str__(self):
        return self.original_name


class DiscussionThread(models.Model):
    class Visibility(models.TextChoices):
        COURSE = "course", "Course"
        STAFF = "staff", "Staff only"

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="discussion_threads")
    title = models.CharField(max_length=180)
    body = models.TextField()
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="discussion_threads")
    visibility = models.CharField(max_length=24, choices=Visibility.choices, default=Visibility.COURSE)
    is_pinned = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_pinned", "-updated_at"]

    def __str__(self):
        return self.title


class DiscussionComment(models.Model):
    thread = models.ForeignKey(DiscussionThread, on_delete=models.CASCADE, related_name="comments")
    body = models.TextField()
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="discussion_comments")
    is_moderated = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Comment on {self.thread}"


class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    title = models.CharField(max_length=160)
    message = models.TextField()
    url = models.CharField(max_length=300, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class AuditLog(models.Model):
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_events")
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=120)
    object_id = models.CharField(max_length=80, blank=True)
    summary = models.CharField(max_length=240)
    metadata = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["action", "created_at"]),
            models.Index(fields=["object_type", "object_id"]),
        ]

    def __str__(self):
        return f"{self.action}: {self.summary}"


class ImportJob(models.Model):
    class ImportType(models.TextChoices):
        USERS = "users", "Users CSV"
        ENROLLMENTS = "enrollments", "Enrollments CSV"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    import_type = models.CharField(max_length=32, choices=ImportType.choices)
    document = models.ForeignKey(Document, on_delete=models.SET_NULL, null=True, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="import_jobs")
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING)
    rows_processed = models.PositiveIntegerField(default=0)
    rows_failed = models.PositiveIntegerField(default=0)
    summary = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_import_type_display()} {self.status}"


class APIKey(models.Model):
    name = models.CharField(max_length=120)
    key_hash = models.CharField(max_length=64, unique=True)
    prefix = models.CharField(max_length=16, db_index=True)
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_keys")
    is_active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @staticmethod
    def generate_raw_key():
        return f"lms_{secrets.token_urlsafe(32)}"

    @staticmethod
    def hash_key(raw_key):
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    @classmethod
    def create_with_raw_key(cls, *, name, created_by):
        raw_key = cls.generate_raw_key()
        return cls.objects.create(
            name=name,
            created_by=created_by,
            prefix=raw_key[:12],
            key_hash=cls.hash_key(raw_key),
        ), raw_key

    def __str__(self):
        return f"{self.name} ({self.prefix})"


class WebhookEndpoint(models.Model):
    name = models.CharField(max_length=120)
    target_url = models.URLField()
    event = models.CharField(max_length=80, default="grade.released")
    secret = models.CharField(max_length=64, default=webhook_secret)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="webhook_endpoints")
    last_result = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class SupportNote(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        WAITING = "waiting", "Waiting"
        RESOLVED = "resolved", "Resolved"

    subject_user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="support_notes")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="created_support_notes")
    summary = models.CharField(max_length=180)
    private_note = models.TextField()
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.summary
