from django.core.management.base import BaseCommand
from django.utils import timezone

from lms.models import Assignment, AuditLog, Enrollment, Notification, Submission


class Command(BaseCommand):
    help = "Run local scheduled LMS jobs: late marking, due reminders, and stale assignment closure."

    def add_arguments(self, parser):
        parser.add_argument("--close-after-days", type=int, default=14)

    def handle(self, *args, **options):
        now = timezone.now()
        late_count = 0
        for submission in Submission.objects.filter(status=Submission.Status.SUBMITTED, submitted_at__isnull=False):
            if submission.submitted_at > submission.effective_due_at():
                submission.status = Submission.Status.LATE
                submission.save(update_fields=["status", "updated_at"])
                late_count += 1

        reminder_count = 0
        due_soon = Assignment.objects.filter(
            status=Assignment.Status.PUBLISHED,
            due_at__gte=now,
            due_at__lte=now + timezone.timedelta(days=2),
        )
        for assignment in due_soon:
            submitted_ids = assignment.submissions.exclude(status=Submission.Status.NOT_STARTED).values_list("student_id", flat=True)
            students = (
                Enrollment.objects.filter(
                    cohort__course=assignment.course,
                    status=Enrollment.Status.ACTIVE,
                    student__is_active=True,
                )
                .exclude(student_id__in=submitted_ids)
                .select_related("student")
            )
            for enrollment in students:
                exists = Notification.objects.filter(
                    user=enrollment.student,
                    title="Assignment due soon",
                    message__icontains=assignment.title,
                    created_at__gte=now - timezone.timedelta(days=1),
                ).exists()
                if not exists:
                    Notification.objects.create(
                        user=enrollment.student,
                        title="Assignment due soon",
                        message=f"{assignment.title} is due {assignment.due_at:%Y-%m-%d %H:%M}.",
                        url=f"/assignments/{assignment.id}/",
                    )
                    reminder_count += 1

        close_before = now - timezone.timedelta(days=options["close_after_days"])
        closed = Assignment.objects.filter(status=Assignment.Status.PUBLISHED, due_at__lt=close_before).update(
            status=Assignment.Status.CLOSED,
            updated_at=now,
        )
        AuditLog.objects.create(
            action="job.run",
            object_type="System",
            object_id="",
            summary="Scheduled LMS job completed",
            metadata={"late_marked": late_count, "reminders": reminder_count, "assignments_closed": closed},
        )
        self.stdout.write(self.style.SUCCESS(f"Late marked: {late_count}; reminders: {reminder_count}; closed: {closed}"))
