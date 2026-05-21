from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from .models import (
    Assignment,
    Course,
    CourseStaff,
    Document,
    Enrollment,
    Submission,
    UserProfile,
)


def get_role(user):
    if not user or isinstance(user, AnonymousUser) or not user.is_authenticated:
        return None
    return getattr(getattr(user, "profile", None), "role", None)


def is_school_admin(user):
    return get_role(user) == UserProfile.Role.SCHOOL_ADMIN or bool(
        user and user.is_authenticated and user.is_superuser
    )


def is_instructor(user):
    return get_role(user) == UserProfile.Role.INSTRUCTOR


def is_teaching_assistant(user):
    return get_role(user) == UserProfile.Role.TEACHING_ASSISTANT


def is_student(user):
    return get_role(user) == UserProfile.Role.STUDENT


def require_school_admin(user):
    if not is_school_admin(user):
        raise PermissionDenied("School admin access is required.")


def assigned_course_ids(user, include_ta=True):
    if not user or not user.is_authenticated:
        return []
    qs = CourseStaff.objects.filter(user=user)
    if not include_ta:
        qs = qs.filter(staff_role=CourseStaff.StaffRole.INSTRUCTOR)
    return list(qs.values_list("course_id", flat=True))


def enrolled_course_ids(user, active_only=True):
    if not user or not user.is_authenticated:
        return []
    qs = Enrollment.objects.filter(student=user)
    if active_only:
        qs = qs.filter(status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED])
    return list(qs.values_list("cohort__course_id", flat=True).distinct())


def visible_courses(user):
    if is_school_admin(user):
        return Course.objects.all()
    if is_student(user):
        return Course.objects.filter(id__in=enrolled_course_ids(user))
    return Course.objects.filter(id__in=assigned_course_ids(user))


def can_view_course(user, course):
    if not user or not user.is_authenticated:
        return course.status == Course.Status.PUBLISHED
    if is_school_admin(user):
        return True
    if is_student(user):
        return course.id in enrolled_course_ids(user) or course.status == Course.Status.PUBLISHED
    return course.id in assigned_course_ids(user)


def can_access_course_material(user, course):
    if is_school_admin(user):
        return True
    if is_student(user):
        return course.id in enrolled_course_ids(user)
    return course.id in assigned_course_ids(user)


def can_manage_course(user, course):
    if is_school_admin(user):
        return True
    return is_instructor(user) and course.id in assigned_course_ids(user, include_ta=False)


def can_review_course(user, course):
    if is_school_admin(user):
        return True
    return course.id in assigned_course_ids(user)


def can_publish_assignment(user, assignment):
    return can_manage_course(user, assignment.course)


def can_view_assignment(user, assignment):
    if can_review_course(user, assignment.course):
        return True
    if is_student(user):
        return (
            assignment.course_id in enrolled_course_ids(user)
            and assignment.status in [Assignment.Status.PUBLISHED, Assignment.Status.CLOSED]
        )
    return False


def can_submit_assignment(user, assignment):
    return (
        is_student(user)
        and assignment.course_id in enrolled_course_ids(user)
        and assignment.status == Assignment.Status.PUBLISHED
        and assignment.is_open_for_submission
    )


def can_view_submission(user, submission):
    if can_review_course(user, submission.assignment.course):
        return True
    return is_student(user) and submission.student_id == user.id


def can_grade_submission(user, submission):
    return can_review_course(user, submission.assignment.course)


def can_release_grade(user, submission):
    return can_manage_course(user, submission.assignment.course)


def can_view_released_grade(user, submission):
    if can_review_course(user, submission.assignment.course):
        return True
    return is_student(user) and submission.student_id == user.id and submission.status == Submission.Status.RELEASED


def visible_submissions(user):
    if is_school_admin(user):
        return Submission.objects.all()
    if is_student(user):
        return Submission.objects.filter(student=user)
    return Submission.objects.filter(assignment__course_id__in=assigned_course_ids(user))


def visible_assignments(user):
    if is_school_admin(user):
        return Assignment.objects.all()
    if is_student(user):
        return Assignment.objects.filter(
            course_id__in=enrolled_course_ids(user),
            status__in=[Assignment.Status.PUBLISHED, Assignment.Status.CLOSED],
        )
    return Assignment.objects.filter(course_id__in=assigned_course_ids(user))


def can_view_discussion_thread(user, thread):
    if thread.visibility == thread.Visibility.STAFF:
        return can_review_course(user, thread.course)
    return can_access_course_material(user, thread.course)


def can_download_document(user, document):
    if is_school_admin(user):
        return True
    if document.category in {Document.Category.IMPORT_FILE, Document.Category.EXPORT_FILE}:
        return document.uploaded_by_id == user.id and is_school_admin(user)
    if document.submission_id:
        return can_view_submission(user, document.submission)
    if document.assignment_id:
        return can_view_assignment(user, document.assignment)
    if document.course_id:
        return can_access_course_material(user, document.course)
    return document.uploaded_by_id == user.id


def course_filter_for_user(user, prefix=""):
    field = f"{prefix}id__in" if prefix else "id__in"
    if is_school_admin(user):
        return Q()
    if is_student(user):
        return Q(**{field: enrolled_course_ids(user)})
    return Q(**{field: assigned_course_ids(user)})
