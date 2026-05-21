from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from lms.models import (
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
    Lesson,
    Notification,
    Submission,
    SupportNote,
    UserProfile,
    WebhookEndpoint,
)
from lms.services import create_text_document, notify


PASSWORD = "DemoPass123!"
DEMO_API_KEY = "lms_demo_admin_api_key_for_local_checks"


class Command(BaseCommand):
    help = "Seed deterministic demo data for the CourseWorks LMS."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete existing LMS and auth users before seeding.")

    @transaction.atomic
    def handle(self, *args, **options):
        if options["reset"]:
            self.stdout.write("Resetting existing data...")
            AuditLog.objects.all().delete()
            Notification.objects.all().delete()
            APIKey.objects.all().delete()
            WebhookEndpoint.objects.all().delete()
            SupportNote.objects.all().delete()
            Document.objects.all().delete()
            GradeChange.objects.all().delete()
            Submission.objects.all().delete()
            AssignmentExtension.objects.all().delete()
            Assignment.objects.all().delete()
            DiscussionComment.objects.all().delete()
            DiscussionThread.objects.all().delete()
            Lesson.objects.all().delete()
            CourseModule.objects.all().delete()
            Enrollment.objects.all().delete()
            Cohort.objects.all().delete()
            CourseStaff.objects.all().delete()
            Course.objects.all().delete()
            User.objects.all().delete()

        admin = self.user("admin@lms.test", "Avery", "Admin", UserProfile.Role.SCHOOL_ADMIN, is_superuser=True)
        instructor_demo = self.user("instructor@lms.test", "Iris", "Instructor", UserProfile.Role.INSTRUCTOR)
        ta_demo = self.user("ta@lms.test", "Theo", "Assistant", UserProfile.Role.TEACHING_ASSISTANT)
        student_demo = self.user("student@lms.test", "Sam", "Student", UserProfile.Role.STUDENT, student_id="STU-0001")

        instructors = [instructor_demo]
        for i in range(2, 5):
            instructors.append(self.user(f"instructor{i}@lms.test", f"Instructor{i}", "Faculty", UserProfile.Role.INSTRUCTOR, employee_id=f"EMP-I{i:03d}"))
        assistants = [ta_demo]
        for i in range(2, 4):
            assistants.append(self.user(f"ta{i}@lms.test", f"Assistant{i}", "Reviewer", UserProfile.Role.TEACHING_ASSISTANT, employee_id=f"EMP-T{i:03d}"))
        students = [student_demo]
        for i in range(2, 31):
            students.append(self.user(f"student{i:02d}@lms.test", f"Student{i:02d}", "Learner", UserProfile.Role.STUDENT, student_id=f"STU-{i:04d}"))

        course_specs = [
            ("SEC101", "Secure Coding Foundations", "Practical secure coding patterns for application teams.", "Foundation", Course.Status.PUBLISHED),
            ("DAT201", "Data Privacy Operations", "Operational privacy controls, data maps, and retention workflows.", "Intermediate", Course.Status.PUBLISHED),
            ("CLD210", "Cloud Security Practicum", "Hands-on cloud identity, network, and logging controls.", "Intermediate", Course.Status.PUBLISHED),
            ("IR310", "Incident Response Studio", "Investigation, containment, and communication drills.", "Advanced", Course.Status.PUBLISHED),
            ("APP220", "Application Threat Modeling", "Threat modeling for web and API product teams.", "Intermediate", Course.Status.PUBLISHED),
            ("GRC150", "Security Governance Essentials", "Risk tracking, evidence handling, and control ownership.", "Foundation", Course.Status.PUBLISHED),
            ("ML250", "AI Safety for Education Platforms", "Secure operation of AI-assisted learning systems.", "Intermediate", Course.Status.DRAFT),
            ("LEG330", "Cyber Law for School Administrators", "Legal readiness for breach response and records requests.", "Advanced", Course.Status.ARCHIVED),
        ]
        courses = []
        for idx, spec in enumerate(course_specs):
            code, title, description, level, status = spec
            course, _ = Course.objects.update_or_create(
                code=code,
                defaults={
                    "title": title,
                    "slug": slugify(title),
                    "description": description,
                    "level": level,
                    "status": status,
                    "enrollment_mode": Course.EnrollmentMode.OPEN if idx % 3 else Course.EnrollmentMode.APPROVAL,
                    "created_by": admin,
                },
            )
            courses.append(course)
            self.seed_modules(course)
            create_text_document(
                filename=f"{code.lower()}-syllabus.txt",
                content=f"Syllabus for {title}\nSensitive roster and grading data must remain inside the LMS.",
                category=Document.Category.COURSE_RESOURCE,
                uploaded_by=admin,
                course=course,
            )

        for idx, course in enumerate(courses):
            instructor = instructors[idx % len(instructors)]
            assistant = assistants[idx % len(assistants)]
            CourseStaff.objects.update_or_create(course=course, user=instructor, defaults={"staff_role": CourseStaff.StaffRole.INSTRUCTOR, "is_primary": True})
            CourseStaff.objects.update_or_create(course=course, user=assistant, defaults={"staff_role": CourseStaff.StaffRole.TEACHING_ASSISTANT, "is_primary": False})

        today = timezone.localdate()
        cohorts = []
        for idx, course in enumerate(courses[:4]):
            cohort, _ = Cohort.objects.update_or_create(
                course=course,
                name=f"2026-{idx + 1} Professional Cohort",
                defaults={
                    "starts_on": today - timezone.timedelta(days=25 - idx * 5),
                    "ends_on": today + timezone.timedelta(days=55 + idx * 8),
                    "capacity": 35,
                    "status": Cohort.Status.ACTIVE if idx < 3 else Cohort.Status.PLANNING,
                },
            )
            cohorts.append(cohort)

        for idx, student in enumerate(students):
            cohort = cohorts[idx % len(cohorts)]
            Enrollment.objects.update_or_create(
                cohort=cohort,
                student=student,
                defaults={
                    "status": Enrollment.Status.ACTIVE,
                    "enrolled_by": admin,
                    "progress_percent": (idx * 7) % 100,
                    "last_active_at": timezone.now() - timezone.timedelta(hours=idx),
                },
            )

        assignments = self.seed_assignments(courses, admin, instructor_demo)
        self.seed_submissions(assignments, students, instructors, assistants)
        self.seed_discussions(courses, students, instructors, assistants)
        self.seed_audit_events(admin, instructor_demo, students)

        SupportNote.objects.get_or_create(
            subject_user=student_demo,
            summary="Verified enrollment question without impersonation",
            defaults={
                "created_by": admin,
                "private_note": "Confirmed student is enrolled in SEC101 and can access released feedback.",
                "status": SupportNote.Status.RESOLVED,
            },
        )
        APIKey.objects.update_or_create(
            key_hash=APIKey.hash_key(DEMO_API_KEY),
            defaults={"name": "Seeded admin API key", "prefix": DEMO_API_KEY[:12], "created_by": admin, "is_active": True},
        )
        WebhookEndpoint.objects.get_or_create(
            name="Local grade-release audit sink",
            defaults={
                "target_url": "http://localhost:8000/local-webhook/grade-release",
                "event": "grade.released",
                "created_by": admin,
                "last_result": "Waiting for simulated grade release.",
            },
        )
        AuditLog.objects.create(actor=admin, action="seed.completed", object_type="System", object_id="", summary="Demo LMS seed data loaded", metadata={"courses": len(courses), "students": len(students)})
        notify([admin], "Seed data ready", "Demo courses, enrollments, submissions, and reports are available.", "/dashboard/")

        self.stdout.write(self.style.SUCCESS("Seed complete."))
        self.stdout.write("Demo password for all role accounts: DemoPass123!")
        self.stdout.write(f"Demo API key: {DEMO_API_KEY}")

    def user(self, username, first_name, last_name, role, is_superuser=False, student_id="", employee_id=""):
        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "email": username,
                "first_name": first_name,
                "last_name": last_name,
                "is_staff": is_superuser,
                "is_superuser": is_superuser,
            },
        )
        if created or not user.check_password(PASSWORD):
            user.set_password(PASSWORD)
        user.email = username
        user.first_name = first_name
        user.last_name = last_name
        user.is_active = True
        user.is_staff = is_superuser
        user.is_superuser = is_superuser
        user.save()
        user.profile.role = role
        user.profile.display_name = f"{first_name} {last_name}"
        user.profile.student_id = student_id
        user.profile.employee_id = employee_id
        user.profile.phone = "+44 20 7946 0000"
        user.profile.save()
        return user

    def seed_modules(self, course):
        for idx in range(1, 4):
            module, _ = CourseModule.objects.get_or_create(
                course=course,
                position=idx,
                defaults={"title": f"Module {idx}: {course.title.split()[0]} practice", "summary": "Lessons, examples, and applied exercises."},
            )
            for lesson_idx in range(1, 3):
                Lesson.objects.get_or_create(
                    module=module,
                    position=lesson_idx,
                    defaults={
                        "title": f"Lesson {idx}.{lesson_idx}",
                        "body": "Instructor-authored lesson material with sensitive training examples.",
                        "is_preview": idx == 1 and lesson_idx == 1,
                    },
                )

    def seed_assignments(self, courses, admin, instructor):
        now = timezone.now()
        assignments = []
        statuses = [
            Assignment.Status.PUBLISHED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.CLOSED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.CLOSED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.PUBLISHED,
            Assignment.Status.DRAFT,
            Assignment.Status.ARCHIVED,
        ]
        for idx in range(12):
            course = courses[idx % 6]
            due = now + timezone.timedelta(days=idx - 4)
            if due <= now - timezone.timedelta(days=30):
                due = now + timezone.timedelta(days=idx + 5)
            assignment, _ = Assignment.objects.update_or_create(
                course=course,
                title=f"{course.code} Assignment {idx + 1}",
                defaults={
                    "description": "Applied professional training assessment.",
                    "instructions": "Submit a concise written response and any supporting workbook or evidence files.",
                    "rubric": "40% correctness, 30% applied reasoning, 20% clarity, 10% secure handling of sensitive data.",
                    "available_from": now - timezone.timedelta(days=15),
                    "due_at": due,
                    "allowed_file_types": ".pdf,.docx,.txt,.zip",
                    "max_points": 100,
                    "status": statuses[idx],
                    "created_by": instructor if idx % 2 else admin,
                },
            )
            create_text_document(
                filename=f"assignment-{assignment.id}-brief.txt",
                content=f"Brief for {assignment.title}. Do not include real personal data in submissions.",
                category=Document.Category.ASSIGNMENT_BRIEF,
                uploaded_by=assignment.created_by,
                course=course,
                assignment=assignment,
            )
            assignments.append(assignment)
        return assignments

    def seed_submissions(self, assignments, students, instructors, assistants):
        visible_assignments = [item for item in assignments if item.status in [Assignment.Status.PUBLISHED, Assignment.Status.CLOSED]]
        count = 0
        for assignment in visible_assignments[:12]:
            enrolled = list(
                User.objects.filter(
                    enrollments__cohort__course=assignment.course,
                    profile__role=UserProfile.Role.STUDENT,
                ).distinct()[:8]
            )
            if len(enrolled) < 6:
                enrolled = students[:6]
            for student in enrolled[:6]:
                count += 1
                submitted_at = assignment.due_at + timezone.timedelta(hours=4) if count % 7 == 0 else assignment.due_at - timezone.timedelta(days=1)
                status = Submission.Status.LATE if submitted_at > assignment.due_at else Submission.Status.SUBMITTED
                draft_grade = None
                released_grade = None
                draft_feedback = ""
                released_feedback = ""
                grading_started_at = None
                if count % 5 == 0:
                    status = Submission.Status.NEEDS_RESUBMISSION
                    draft_feedback = "Please resubmit with clearer evidence mapping."
                    grading_started_at = timezone.now() - timezone.timedelta(days=1)
                elif count % 3 == 0:
                    status = Submission.Status.GRADED
                    draft_grade = Decimal("82.00")
                    draft_feedback = "Strong work. This feedback is still draft and instructor-only until release."
                    grading_started_at = timezone.now() - timezone.timedelta(days=2)
                elif count % 2 == 0:
                    status = Submission.Status.RELEASED
                    draft_grade = Decimal("88.00")
                    released_grade = Decimal("88.00")
                    draft_feedback = released_feedback = "Good applied reasoning and concise supporting evidence."
                    grading_started_at = timezone.now() - timezone.timedelta(days=3)
                submission, _ = Submission.objects.update_or_create(
                    assignment=assignment,
                    student=student,
                    defaults={
                        "text": f"Mock submission by {student.username} for {assignment.title}. Contains invented student academic content only.",
                        "status": status,
                        "submitted_at": submitted_at,
                        "grading_started_at": grading_started_at,
                        "draft_grade": draft_grade,
                        "released_grade": released_grade,
                        "draft_feedback": draft_feedback,
                        "released_feedback": released_feedback,
                        "instructor_notes": "Internal grading note; not visible to students.",
                        "graded_by": instructors[count % len(instructors)] if draft_grade is not None else None,
                        "released_at": timezone.now() - timezone.timedelta(days=1) if status == Submission.Status.RELEASED else None,
                        "attempt_number": 1,
                    },
                )
                create_text_document(
                    filename=f"submission-{submission.id}.txt",
                    content=f"Attachment for {student.username} on {assignment.title}.",
                    category=Document.Category.SUBMISSION_ATTACHMENT,
                    uploaded_by=student,
                    course=assignment.course,
                    assignment=assignment,
                    submission=submission,
                )
                if draft_grade is not None:
                    GradeChange.objects.get_or_create(
                        submission=submission,
                        changed_by=instructors[count % len(instructors)] if count % 2 else assistants[count % len(assistants)],
                        old_status=Submission.Status.SUBMITTED,
                        new_status=status,
                        defaults={"old_grade": None, "new_grade": draft_grade, "note": "Seeded grade change"},
                    )
        return count

    def seed_discussions(self, courses, students, instructors, assistants):
        participants = students[:10] + instructors + assistants
        for idx in range(20):
            course = courses[idx % 6]
            creator = participants[idx % len(participants)]
            thread, _ = DiscussionThread.objects.get_or_create(
                course=course,
                title=f"{course.code} discussion topic {idx + 1}",
                defaults={
                    "body": "Discussion prompt about applying course material in a realistic internal workflow.",
                    "created_by": creator,
                    "visibility": DiscussionThread.Visibility.STAFF if idx % 9 == 0 else DiscussionThread.Visibility.COURSE,
                    "is_pinned": idx % 6 == 0,
                    "is_locked": idx % 11 == 0,
                },
            )
            for cidx in range(2):
                DiscussionComment.objects.get_or_create(
                    thread=thread,
                    body=f"Comment {cidx + 1} with mock training discussion text.",
                    created_by=participants[(idx + cidx + 1) % len(participants)],
                )

    def seed_audit_events(self, admin, instructor, students):
        for enrollment in Enrollment.objects.select_related("student", "cohort__course")[:10]:
            AuditLog.objects.create(
                actor=admin,
                action="enrollment.created",
                object_type="Enrollment",
                object_id=str(enrollment.id),
                summary=f"Seeded enrollment for {enrollment.student.username} in {enrollment.cohort.course.code}",
            )
        for submission in Submission.objects.select_related("student", "assignment")[:12]:
            if submission.draft_grade is not None:
                AuditLog.objects.create(
                    actor=instructor,
                    action="grade.changed",
                    object_type="Submission",
                    object_id=str(submission.id),
                    summary=f"Seeded grade change for {submission.student.username} on {submission.assignment.title}",
                    metadata={"new_grade": str(submission.draft_grade), "status": submission.status},
                )
            if submission.status == Submission.Status.RELEASED:
                AuditLog.objects.create(
                    actor=instructor,
                    action="grade.released",
                    object_type="Submission",
                    object_id=str(submission.id),
                    summary=f"Seeded grade release for {submission.student.username}",
                )
        for document in Document.objects.filter(category=Document.Category.SUBMISSION_ATTACHMENT).select_related("submission")[:8]:
            AuditLog.objects.create(
                actor=admin,
                action="submission.downloaded",
                object_type="Submission",
                object_id=str(document.submission_id),
                summary=f"Seeded audit download of {document.original_name}",
                metadata={"document_id": document.id},
            )
        AuditLog.objects.create(
            actor=admin,
            action="role.changed",
            object_type="UserProfile",
            object_id=str(students[-1].profile.id),
            summary=f"Seeded role review for {students[-1].username}",
            metadata={"old_role": "student", "new_role": "student"},
        )
