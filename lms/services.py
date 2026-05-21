import csv
import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import (
    AuditLog,
    Cohort,
    Document,
    Enrollment,
    ImportJob,
    Notification,
    UserProfile,
    WebhookEndpoint,
)


def get_client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def audit(request, action, obj, summary, metadata=None, actor=None):
    actor = actor if actor is not None else getattr(request, "user", None)
    object_type = obj.__class__.__name__ if obj is not None else "System"
    object_id = str(getattr(obj, "pk", "")) if obj is not None else ""
    return AuditLog.objects.create(
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        action=action,
        object_type=object_type,
        object_id=object_id,
        summary=summary[:240],
        metadata=metadata or {},
        ip_address=get_client_ip(request) if request is not None else None,
    )


def notify(users, title, message, url=""):
    notifications = [
        Notification(user=user, title=title[:160], message=message, url=url)
        for user in users
        if user and user.is_active
    ]
    if notifications:
        Notification.objects.bulk_create(notifications)


def save_document(uploaded_file, *, category, uploaded_by, course=None, assignment=None, submission=None):
    document = Document(
        original_name=uploaded_file.name,
        category=category,
        uploaded_by=uploaded_by,
        course=course,
        assignment=assignment,
        submission=submission,
        content_type=getattr(uploaded_file, "content_type", "") or "",
        size_bytes=getattr(uploaded_file, "size", 0) or 0,
    )
    document.file.save(uploaded_file.name, uploaded_file, save=False)
    document.full_clean()
    document.save()
    return document


def create_text_document(*, filename, content, category, uploaded_by, course=None, assignment=None, submission=None):
    payload = ContentFile(content.encode("utf-8"), name=filename)
    payload.content_type = "text/plain"
    payload.size = len(content.encode("utf-8"))
    return save_document(
        payload,
        category=category,
        uploaded_by=uploaded_by,
        course=course,
        assignment=assignment,
        submission=submission,
    )


def staff_for_course(course):
    return User.objects.filter(course_staff_assignments__course=course, is_active=True).distinct()


def students_for_course(course):
    return User.objects.filter(
        enrollments__cohort__course=course,
        enrollments__status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED],
        is_active=True,
    ).distinct()


def simulate_webhooks(event, payload):
    now = timezone.now().isoformat()
    for endpoint in WebhookEndpoint.objects.filter(event=event, is_active=True):
        endpoint.last_result = f"Simulated locally at {now} with object {payload.get('object_id')}"
        endpoint.save(update_fields=["last_result"])


@transaction.atomic
def process_import_job(job):
    rows_processed = 0
    rows_failed = 0
    messages = []
    try:
        with job.document.file.open("rb") as handle:
            raw = handle.read().decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(raw))
        if job.import_type == ImportJob.ImportType.USERS:
            required = {"username", "email", "role"}
            if not required.issubset(set(reader.fieldnames or [])):
                raise ValueError("Users CSV requires username,email,role columns.")
            for row_number, row in enumerate(reader, start=2):
                try:
                    role = row["role"].strip()
                    if role not in UserProfile.Role.values:
                        raise ValueError(f"Unknown role {role}")
                    user, created = User.objects.get_or_create(
                        username=row["username"].strip(),
                        defaults={
                            "email": row["email"].strip(),
                            "first_name": row.get("first_name", "").strip(),
                            "last_name": row.get("last_name", "").strip(),
                            "is_active": row.get("is_active", "true").lower() != "false",
                        },
                    )
                    if not created:
                        user.email = row["email"].strip()
                        user.first_name = row.get("first_name", user.first_name).strip()
                        user.last_name = row.get("last_name", user.last_name).strip()
                        user.is_active = row.get("is_active", "true").lower() != "false"
                    password = row.get("password", "").strip()
                    if password:
                        user.set_password(password)
                    elif created:
                        user.set_unusable_password()
                    user.save()
                    user.profile.role = role
                    user.profile.phone = row.get("phone", "").strip()
                    user.profile.student_id = row.get("student_id", "").strip()
                    user.profile.employee_id = row.get("employee_id", "").strip()
                    user.profile.save()
                    rows_processed += 1
                except Exception as exc:
                    rows_failed += 1
                    messages.append(f"Row {row_number}: {exc}")
        elif job.import_type == ImportJob.ImportType.ENROLLMENTS:
            required = {"username", "cohort_id", "status"}
            if not required.issubset(set(reader.fieldnames or [])):
                raise ValueError("Enrollments CSV requires username,cohort_id,status columns.")
            for row_number, row in enumerate(reader, start=2):
                try:
                    student = User.objects.get(username=row["username"].strip())
                    if student.profile.role != UserProfile.Role.STUDENT:
                        raise ValueError("Only students can be enrolled.")
                    cohort = Cohort.objects.get(pk=row["cohort_id"].strip())
                    status = row["status"].strip() or Enrollment.Status.ACTIVE
                    if status not in Enrollment.Status.values:
                        raise ValueError(f"Unknown enrollment status {status}")
                    enrollment, _ = Enrollment.objects.update_or_create(
                        cohort=cohort,
                        student=student,
                        defaults={
                            "status": status,
                            "enrolled_by": job.created_by,
                            "progress_percent": int(row.get("progress_percent") or 0),
                            "last_active_at": timezone.now(),
                        },
                    )
                    enrollment.full_clean()
                    rows_processed += 1
                except Exception as exc:
                    rows_failed += 1
                    messages.append(f"Row {row_number}: {exc}")
        job.status = ImportJob.Status.COMPLETED if rows_failed == 0 else ImportJob.Status.FAILED
    except Exception as exc:
        job.status = ImportJob.Status.FAILED
        messages.append(str(exc))
    job.rows_processed = rows_processed
    job.rows_failed = rows_failed
    job.summary = "\n".join(messages) if messages else "Import completed successfully."
    job.completed_at = timezone.now()
    job.save()
    return job


def format_grade(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    return str(value)


def dashboard_url_for_user(user):
    return reverse("dashboard")
