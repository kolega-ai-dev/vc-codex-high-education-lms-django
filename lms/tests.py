from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    APIKey,
    Assignment,
    AuditLog,
    Cohort,
    Course,
    CourseStaff,
    Document,
    Enrollment,
    Submission,
    UserProfile,
)
from .services import save_document


class LMSAuthorizationWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = cls.create_user("admin@lms.test", UserProfile.Role.SCHOOL_ADMIN, is_superuser=True)
        cls.instructor = cls.create_user("instructor@lms.test", UserProfile.Role.INSTRUCTOR)
        cls.ta = cls.create_user("ta@lms.test", UserProfile.Role.TEACHING_ASSISTANT)
        cls.student = cls.create_user("student@lms.test", UserProfile.Role.STUDENT)
        cls.other_student = cls.create_user("student2@lms.test", UserProfile.Role.STUDENT)
        cls.course = Course.objects.create(
            title="Secure Coding Foundations",
            slug="secure-coding-foundations",
            code="SEC101",
            description="Secure coding",
            level="Foundation",
            status=Course.Status.PUBLISHED,
            created_by=cls.admin,
        )
        CourseStaff.objects.create(course=cls.course, user=cls.instructor, staff_role=CourseStaff.StaffRole.INSTRUCTOR, is_primary=True)
        CourseStaff.objects.create(course=cls.course, user=cls.ta, staff_role=CourseStaff.StaffRole.TEACHING_ASSISTANT)
        cls.cohort = Cohort.objects.create(
            course=cls.course,
            name="Spring",
            starts_on=timezone.localdate(),
            ends_on=timezone.localdate() + timezone.timedelta(days=45),
            status=Cohort.Status.ACTIVE,
        )
        Enrollment.objects.create(cohort=cls.cohort, student=cls.student, status=Enrollment.Status.ACTIVE, enrolled_by=cls.admin)
        Enrollment.objects.create(cohort=cls.cohort, student=cls.other_student, status=Enrollment.Status.ACTIVE, enrolled_by=cls.admin)
        cls.assignment = Assignment.objects.create(
            course=cls.course,
            title="Threat model",
            description="Assessment",
            instructions="Submit a model.",
            rubric="Complete, accurate, clear.",
            available_from=timezone.now() - timezone.timedelta(days=1),
            due_at=timezone.now() + timezone.timedelta(days=2),
            status=Assignment.Status.PUBLISHED,
            created_by=cls.instructor,
        )
        cls.submission = Submission.objects.create(
            assignment=cls.assignment,
            student=cls.student,
            text="Private submission text",
            status=Submission.Status.GRADED,
            submitted_at=timezone.now(),
            draft_grade=91,
            draft_feedback="Strong draft feedback not released",
            instructor_notes="Private instructor note",
            grading_started_at=timezone.now(),
            graded_by=cls.instructor,
            attempt_number=1,
        )
        uploaded = SimpleUploadedFile("submission.txt", b"student private file", content_type="text/plain")
        cls.document = save_document(
            uploaded,
            category=Document.Category.SUBMISSION_ATTACHMENT,
            uploaded_by=cls.student,
            course=cls.course,
            assignment=cls.assignment,
            submission=cls.submission,
        )
        cls.other_submission = Submission.objects.create(
            assignment=cls.assignment,
            student=cls.other_student,
            text="Ready to grade",
            status=Submission.Status.SUBMITTED,
            submitted_at=timezone.now(),
            attempt_number=1,
        )

    @staticmethod
    def create_user(username, role, is_superuser=False):
        user = User.objects.create_user(
            username=username,
            email=username,
            password="DemoPass123!",
            first_name=username.split("@")[0],
            is_staff=is_superuser,
            is_superuser=is_superuser,
        )
        user.profile.role = role
        user.profile.save()
        return user

    def test_student_cannot_view_other_students_submission(self):
        self.client.force_login(self.other_student)
        response = self.client.get(reverse("submission_detail", args=[self.submission.id]))
        self.assertEqual(response.status_code, 403)

    def test_student_cannot_see_unreleased_grade_or_instructor_notes(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("submission_detail", args=[self.submission.id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Strong draft feedback not released")
        self.assertNotContains(response, "Private instructor note")
        self.assertContains(response, "Feedback has not been released yet")

    def test_other_student_cannot_download_submission_attachment(self):
        self.client.force_login(self.other_student)
        response = self.client.get(reverse("document_download", args=[self.document.id]))
        self.assertEqual(response.status_code, 403)

    def test_submission_download_creates_audit_log(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("document_download", args=[self.document.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            AuditLog.objects.filter(action="submission.downloaded", object_id=str(self.submission.id)).exists()
        )

    def test_teaching_assistant_cannot_publish_or_close_assignment(self):
        self.client.force_login(self.ta)
        response = self.client.post(
            reverse("assignment_transition", args=[self.assignment.id]),
            {"status": Assignment.Status.CLOSED},
        )
        self.assertEqual(response.status_code, 403)

    def test_instructor_can_release_grade_and_audit_is_recorded(self):
        self.client.force_login(self.instructor)
        response = self.client.post(
            reverse("grade_submission", args=[self.other_submission.id]),
            {
                "draft_grade": "87",
                "draft_feedback": "Released feedback",
                "instructor_notes": "Internal note",
                "action": "release",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.other_submission.refresh_from_db()
        self.assertEqual(self.other_submission.status, Submission.Status.RELEASED)
        self.assertEqual(str(self.other_submission.released_grade), "87.00")
        self.assertTrue(AuditLog.objects.filter(action="grade.released", object_id=str(self.other_submission.id)).exists())

    def test_student_api_key_only_returns_own_submission_and_hides_unreleased_grade(self):
        raw = "lms_student_test_key"
        APIKey.objects.create(
            name="student key",
            key_hash=APIKey.hash_key(raw),
            prefix=raw[:12],
            created_by=self.student,
        )
        response = self.client.get(reverse("api_submissions"), HTTP_X_API_KEY=raw)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload["submissions"]), 1)
        self.assertEqual(payload["submissions"][0]["student"], self.student.username)
        self.assertIsNone(payload["submissions"][0]["released_grade"])
