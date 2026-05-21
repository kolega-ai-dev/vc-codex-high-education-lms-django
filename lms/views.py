import csv
import io
import json
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import (
    APIKeyForm,
    AdminUserForm,
    AssignmentExtensionForm,
    AssignmentForm,
    CohortForm,
    CourseForm,
    CourseResourceForm,
    CourseStaffForm,
    DiscussionCommentForm,
    DiscussionThreadForm,
    ExportFilterForm,
    ImportUploadForm,
    InvitationAcceptanceForm,
    InviteForm,
    ProfileForm,
    SearchForm,
    SubmissionForm,
    SupportNoteForm,
    WebhookEndpointForm,
    GradeForm,
)
from .models import (
    APIKey,
    Assignment,
    AssignmentExtension,
    AuditLog,
    Cohort,
    Course,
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
from .permissions import (
    assigned_course_ids,
    can_access_course_material,
    can_download_document,
    can_grade_submission,
    can_manage_course,
    can_publish_assignment,
    can_release_grade,
    can_review_course,
    can_submit_assignment,
    can_view_assignment,
    can_view_course,
    can_view_discussion_thread,
    can_view_submission,
    enrolled_course_ids,
    get_role,
    is_school_admin,
    is_student,
    require_school_admin,
    visible_assignments,
    visible_courses,
    visible_submissions,
)
from .services import (
    audit,
    format_grade,
    notify,
    process_import_job,
    save_document,
    simulate_webhooks,
    staff_for_course,
    students_for_course,
)


def _filter_text(qs, query, fields):
    if not query:
        return qs
    predicate = Q()
    for field in fields:
        predicate |= Q(**{f"{field}__icontains": query})
    return qs.filter(predicate)


def home(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    courses = Course.objects.filter(status=Course.Status.PUBLISHED).annotate(
        active_cohorts=Count("cohorts", filter=Q(cohorts__status=Cohort.Status.ACTIVE))
    )[:6]
    return render(request, "lms/public_home.html", {"courses": courses})


@login_required
def dashboard(request):
    role = get_role(request.user)
    if is_school_admin(request.user):
        context = {
            "course_count": Course.objects.count(),
            "student_count": User.objects.filter(profile__role=UserProfile.Role.STUDENT).count(),
            "submission_count": Submission.objects.count(),
            "pending_imports": ImportJob.objects.filter(status=ImportJob.Status.PENDING).count(),
            "recent_audits": AuditLog.objects.select_related("actor")[:8],
            "grading_queue": Submission.objects.exclude(
                status__in=[Submission.Status.NOT_STARTED, Submission.Status.RELEASED]
            )[:8],
        }
        return render(request, "lms/dashboard_admin.html", context)
    if role in [UserProfile.Role.INSTRUCTOR, UserProfile.Role.TEACHING_ASSISTANT]:
        course_ids = assigned_course_ids(request.user)
        context = {
            "assigned_courses": Course.objects.filter(id__in=course_ids).annotate(
                roster_count=Count("cohorts__enrollments", distinct=True),
                assignment_count=Count("assignments", distinct=True),
            ),
            "grading_queue": Submission.objects.filter(
                assignment__course_id__in=course_ids,
                status__in=[
                    Submission.Status.SUBMITTED,
                    Submission.Status.LATE,
                    Submission.Status.NEEDS_RESUBMISSION,
                    Submission.Status.GRADED,
                ],
            ).select_related("assignment", "student")[:12],
            "recent_threads": DiscussionThread.objects.filter(course_id__in=course_ids)[:8],
        }
        return render(request, "lms/dashboard_staff.html", context)
    context = {
        "enrollments": Enrollment.objects.filter(student=request.user).select_related("cohort", "cohort__course"),
        "upcoming_assignments": visible_assignments(request.user)
        .filter(due_at__gte=timezone.now())
        .select_related("course")[:10],
        "recent_feedback": Submission.objects.filter(
            student=request.user, status=Submission.Status.RELEASED
        ).select_related("assignment", "assignment__course")[:8],
        "threads": DiscussionThread.objects.filter(course_id__in=enrolled_course_ids(request.user))[:8],
    }
    return render(request, "lms/dashboard_student.html", context)


def accept_invitation(request, token):
    invitation = get_object_or_404(Invitation, token=token)
    if not invitation.is_usable:
        messages.error(request, "This invitation is no longer available.")
        return redirect("login")
    if request.method == "POST":
        form = InvitationAcceptanceForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.email = invitation.email
            user.save()
            user.profile.role = invitation.role
            user.profile.phone = form.cleaned_data.get("phone", "")
            user.profile.save()
            invitation.accepted_at = timezone.now()
            invitation.save(update_fields=["accepted_at"])
            audit(request, "invitation.accepted", invitation, f"{invitation.email} accepted invitation", actor=user)
            login(request, user)
            messages.success(request, "Your account is ready.")
            return redirect("dashboard")
    else:
        form = InvitationAcceptanceForm()
    return render(request, "lms/accept_invitation.html", {"form": form, "invitation": invitation})


@login_required
def profile(request):
    user = request.user
    initial = {
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "phone": user.profile.phone,
        "timezone": user.profile.timezone,
    }
    if request.method == "POST":
        form = ProfileForm(request.POST)
        if form.is_valid():
            user.first_name = form.cleaned_data["first_name"]
            user.last_name = form.cleaned_data["last_name"]
            user.email = form.cleaned_data["email"]
            user.profile.phone = form.cleaned_data["phone"]
            user.profile.timezone = form.cleaned_data["timezone"] or user.profile.timezone
            user.save()
            user.profile.save()
            audit(request, "profile.updated", user.profile, "Profile updated")
            messages.success(request, "Profile updated.")
            return redirect("profile")
    else:
        form = ProfileForm(initial=initial)
    return render(request, "lms/profile.html", {"form": form})


def course_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    if request.user.is_authenticated:
        if is_student(request.user):
            qs = Course.objects.filter(
                Q(status=Course.Status.PUBLISHED) | Q(id__in=enrolled_course_ids(request.user))
            ).distinct()
        else:
            qs = visible_courses(request.user)
    else:
        qs = Course.objects.filter(status=Course.Status.PUBLISHED)
    if status:
        qs = qs.filter(status=status)
    qs = _filter_text(qs, query, ["title", "code", "description", "level"])
    return render(
        request,
        "lms/course_list.html",
        {"courses": qs, "query": query, "status": status, "status_choices": Course.Status.choices},
    )


def course_detail(request, pk):
    course = get_object_or_404(Course, pk=pk)
    if not can_view_course(request.user, course):
        raise PermissionDenied
    has_material_access = request.user.is_authenticated and can_access_course_material(request.user, course)
    assignments = course.assignments.all()
    if not can_review_course(request.user, course):
        assignments = assignments.filter(status__in=[Assignment.Status.PUBLISHED, Assignment.Status.CLOSED])
    context = {
        "course": course,
        "has_material_access": has_material_access,
        "modules": course.modules.prefetch_related("lessons"),
        "documents": course.documents.all() if has_material_access else [],
        "resource_form": CourseResourceForm() if request.user.is_authenticated and can_manage_course(request.user, course) else None,
        "assignments": assignments,
        "cohorts": course.cohorts.all(),
        "staff": course.staff_assignments.select_related("user", "user__profile"),
        "is_enrolled": request.user.is_authenticated and course.id in enrolled_course_ids(request.user),
        "can_manage": request.user.is_authenticated and can_manage_course(request.user, course),
        "can_review": request.user.is_authenticated and can_review_course(request.user, course),
    }
    if context["can_review"]:
        context["roster"] = Enrollment.objects.filter(cohort__course=course).select_related("student", "cohort")
    return render(request, "lms/course_detail.html", context)


@login_required
def course_create(request):
    require_school_admin(request.user)
    if request.method == "POST":
        form = CourseForm(request.POST)
        if form.is_valid():
            course = form.save(commit=False)
            course.created_by = request.user
            course.save()
            audit(request, "course.created", course, f"Created course {course.code}")
            messages.success(request, "Course created.")
            return redirect(course)
    else:
        form = CourseForm()
    return render(request, "lms/course_form.html", {"form": form, "title": "Create course"})


@login_required
def course_edit(request, pk):
    course = get_object_or_404(Course, pk=pk)
    if not can_manage_course(request.user, course):
        raise PermissionDenied
    if request.method == "POST":
        form = CourseForm(request.POST, instance=course)
        if form.is_valid():
            course = form.save()
            audit(request, "course.updated", course, f"Updated course {course.code}")
            messages.success(request, "Course updated.")
            return redirect(course)
    else:
        form = CourseForm(instance=course)
    return render(request, "lms/course_form.html", {"form": form, "course": course, "title": "Edit course"})


@login_required
@require_POST
def course_archive(request, pk):
    course = get_object_or_404(Course, pk=pk)
    if not can_manage_course(request.user, course):
        raise PermissionDenied
    course.status = Course.Status.ARCHIVED
    course.save(update_fields=["status", "updated_at"])
    audit(request, "course.archived", course, f"Archived course {course.code}")
    messages.success(request, "Course archived.")
    return redirect("course_list")


@login_required
@require_POST
def course_upload_document(request, pk):
    course = get_object_or_404(Course, pk=pk)
    if not can_manage_course(request.user, course):
        raise PermissionDenied
    form = CourseResourceForm(request.POST, request.FILES)
    if form.is_valid():
        document = save_document(
            form.cleaned_data["file"],
            category=form.cleaned_data["category"],
            uploaded_by=request.user,
            course=course,
        )
        audit(request, "document.uploaded", document, f"Uploaded {document.original_name}", {"course": course.id})
        messages.success(request, "Document uploaded.")
    else:
        messages.error(request, "; ".join([str(error) for error in form.errors.values()]))
    return redirect(course)


@login_required
@require_POST
def enroll_course(request, pk):
    course = get_object_or_404(Course, pk=pk, status=Course.Status.PUBLISHED)
    if not is_student(request.user):
        raise PermissionDenied("Only students can enroll.")
    if Enrollment.objects.filter(cohort__course=course, student=request.user).exclude(
        status=Enrollment.Status.DROPPED
    ).exists():
        messages.info(request, "You already have an enrollment for this course.")
        return redirect(course)
    cohort = course.cohorts.filter(status__in=[Cohort.Status.ACTIVE, Cohort.Status.PLANNING]).first()
    if not cohort:
        messages.error(request, "No enrollable cohort is currently available.")
        return redirect(course)
    status = (
        Enrollment.Status.ACTIVE
        if course.enrollment_mode == Course.EnrollmentMode.OPEN
        else Enrollment.Status.REQUESTED
    )
    enrollment = Enrollment.objects.create(
        cohort=cohort,
        student=request.user,
        status=status,
        enrolled_by=request.user,
        last_active_at=timezone.now(),
    )
    audit(request, "enrollment.created", enrollment, f"{request.user.username} enrolled in {course.code}")
    notify(staff_for_course(course), "New enrollment", f"{request.user.get_full_name() or request.user.username} enrolled in {course.code}", reverse("course_detail", args=[course.id]))
    messages.success(request, "Enrollment recorded." if status == Enrollment.Status.ACTIVE else "Enrollment request submitted.")
    return redirect(course)


@login_required
def cohort_list(request):
    require_school_admin(request.user)
    qs = Cohort.objects.select_related("course").annotate(roster_count=Count("enrollments"))
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    if status:
        qs = qs.filter(status=status)
    qs = _filter_text(qs, query, ["name", "course__title", "course__code"])
    return render(request, "lms/cohort_list.html", {"cohorts": qs, "query": query, "status": status, "status_choices": Cohort.Status.choices})


@login_required
def cohort_create(request):
    require_school_admin(request.user)
    if request.method == "POST":
        form = CohortForm(request.POST)
        if form.is_valid():
            cohort = form.save()
            audit(request, "cohort.created", cohort, f"Created cohort {cohort}")
            messages.success(request, "Cohort created.")
            return redirect("cohort_list")
    else:
        form = CohortForm()
    return render(request, "lms/cohort_form.html", {"form": form, "title": "Create cohort"})


@login_required
def cohort_edit(request, pk):
    require_school_admin(request.user)
    cohort = get_object_or_404(Cohort, pk=pk)
    if request.method == "POST":
        form = CohortForm(request.POST, instance=cohort)
        if form.is_valid():
            cohort = form.save()
            audit(request, "cohort.updated", cohort, f"Updated cohort {cohort}")
            messages.success(request, "Cohort updated.")
            return redirect("cohort_list")
    else:
        form = CohortForm(instance=cohort)
    return render(request, "lms/cohort_form.html", {"form": form, "title": "Edit cohort"})


@login_required
def assignment_list(request):
    qs = visible_assignments(request.user).select_related("course")
    form = SearchForm(request.GET)
    if form.is_valid():
        q = form.cleaned_data.get("q")
        status = form.cleaned_data.get("status")
        if status:
            qs = qs.filter(status=status)
        qs = _filter_text(qs, q, ["title", "description", "course__code", "course__title"])
        if form.cleaned_data.get("date_from"):
            qs = qs.filter(due_at__date__gte=form.cleaned_data["date_from"])
        if form.cleaned_data.get("date_to"):
            qs = qs.filter(due_at__date__lte=form.cleaned_data["date_to"])
    return render(request, "lms/assignment_list.html", {"assignments": qs, "form": form, "status_choices": Assignment.Status.choices})


@login_required
def assignment_create(request, course_id=None):
    courses = Course.objects.all() if is_school_admin(request.user) else Course.objects.filter(id__in=assigned_course_ids(request.user, include_ta=False))
    if not courses.exists():
        raise PermissionDenied
    initial = {}
    if course_id:
        course = get_object_or_404(courses, pk=course_id)
        initial["course"] = course
    if request.method == "POST":
        form = AssignmentForm(request.POST, course_queryset=courses)
        if form.is_valid():
            assignment = form.save(commit=False)
            if not can_manage_course(request.user, assignment.course):
                raise PermissionDenied
            assignment.created_by = request.user
            assignment.save()
            audit(request, "assignment.created", assignment, f"Created assignment {assignment.title}")
            if assignment.status == Assignment.Status.PUBLISHED:
                notify(students_for_course(assignment.course), "Assignment published", assignment.title, reverse("assignment_detail", args=[assignment.id]))
            messages.success(request, "Assignment saved.")
            return redirect("assignment_detail", assignment.pk)
    else:
        form = AssignmentForm(course_queryset=courses, initial=initial)
    return render(request, "lms/assignment_form.html", {"form": form, "title": "Create assignment"})


@login_required
def assignment_edit(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    if not can_manage_course(request.user, assignment.course):
        raise PermissionDenied
    old_status = assignment.status
    courses = Course.objects.all() if is_school_admin(request.user) else Course.objects.filter(id__in=assigned_course_ids(request.user, include_ta=False))
    if request.method == "POST":
        form = AssignmentForm(request.POST, instance=assignment, course_queryset=courses)
        if form.is_valid():
            assignment = form.save()
            audit(request, "assignment.updated", assignment, f"Updated assignment {assignment.title}")
            if old_status != Assignment.Status.PUBLISHED and assignment.status == Assignment.Status.PUBLISHED:
                notify(students_for_course(assignment.course), "Assignment published", assignment.title, reverse("assignment_detail", args=[assignment.id]))
            messages.success(request, "Assignment updated.")
            return redirect("assignment_detail", assignment.pk)
    else:
        form = AssignmentForm(instance=assignment, course_queryset=courses)
    return render(request, "lms/assignment_form.html", {"form": form, "assignment": assignment, "title": "Edit assignment"})


@login_required
def assignment_detail(request, pk):
    assignment = get_object_or_404(Assignment.objects.select_related("course"), pk=pk)
    if not can_view_assignment(request.user, assignment):
        raise PermissionDenied
    submission = None
    form = None
    if is_student(request.user):
        submission, _ = Submission.objects.get_or_create(assignment=assignment, student=request.user)
        if request.method == "POST":
            if not can_submit_assignment(request.user, assignment):
                raise PermissionDenied
            form = SubmissionForm(request.POST, request.FILES, assignment=assignment, submission=submission)
            if form.is_valid():
                submission.text = form.cleaned_data["text"]
                submission.mark_submitted()
                submission.full_clean()
                submission.save()
                uploaded = form.cleaned_data.get("attachment")
                if uploaded:
                    document = save_document(
                        uploaded,
                        category=Document.Category.SUBMISSION_ATTACHMENT,
                        uploaded_by=request.user,
                        submission=submission,
                        assignment=assignment,
                        course=assignment.course,
                    )
                    audit(request, "submission.attachment_uploaded", document, f"Uploaded attachment for submission {submission.id}")
                audit(request, "submission.submitted", submission, f"Submitted {assignment.title}", {"attempt": submission.attempt_number})
                notify(staff_for_course(assignment.course), "Submission received", f"{request.user.username} submitted {assignment.title}", reverse("grade_submission", args=[submission.id]))
                messages.success(request, "Submission saved.")
                return redirect("assignment_detail", assignment.pk)
        else:
            form = SubmissionForm(assignment=assignment, submission=submission)
    submissions = None
    extension_form = None
    if can_review_course(request.user, assignment.course):
        submissions = assignment.submissions.select_related("student").prefetch_related("attachments")
        extension_form = AssignmentExtensionForm(assignment=assignment)
    return render(
        request,
        "lms/assignment_detail.html",
        {
            "assignment": assignment,
            "submission": submission,
            "form": form,
            "submissions": submissions,
            "extension_form": extension_form,
            "can_manage": can_manage_course(request.user, assignment.course),
            "can_publish": can_publish_assignment(request.user, assignment),
            "can_submit": can_submit_assignment(request.user, assignment),
        },
    )


@login_required
@require_POST
def assignment_delete(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    if not can_manage_course(request.user, assignment.course):
        raise PermissionDenied
    if assignment.submissions.exists():
        messages.error(request, "Assignments with submissions cannot be deleted; archive them instead.")
        return redirect("assignment_detail", assignment.pk)
    course_id = assignment.course_id
    title = assignment.title
    audit(request, "assignment.deleted", assignment, f"Deleted assignment {title}")
    assignment.delete()
    messages.success(request, "Assignment deleted.")
    return redirect("course_detail", course_id)


@login_required
@require_POST
def assignment_transition(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    if not can_publish_assignment(request.user, assignment):
        raise PermissionDenied
    new_status = request.POST.get("status")
    old_status = assignment.status
    try:
        assignment.transition_to(new_status)
        assignment.full_clean()
        assignment.save(update_fields=["status", "updated_at"])
    except ValidationError as exc:
        messages.error(request, exc.messages[0] if hasattr(exc, "messages") else str(exc))
        return redirect("assignment_detail", assignment.pk)
    audit(request, "assignment.status_changed", assignment, f"{assignment.title}: {old_status} to {new_status}")
    if new_status == Assignment.Status.PUBLISHED:
        notify(students_for_course(assignment.course), "Assignment published", assignment.title, reverse("assignment_detail", args=[assignment.id]))
    messages.success(request, "Assignment status updated.")
    return redirect("assignment_detail", assignment.pk)


@login_required
@require_POST
def assignment_extension_create(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    if not can_manage_course(request.user, assignment.course):
        raise PermissionDenied
    form = AssignmentExtensionForm(request.POST, assignment=assignment)
    if form.is_valid():
        extension = form.save(commit=False)
        extension.assignment = assignment
        extension.granted_by = request.user
        extension.save()
        audit(request, "assignment.extension_granted", extension, f"Granted extension for {extension.student.username}")
        notify([extension.student], "Due date extended", f"{assignment.title} is now due {extension.extended_due_at:%Y-%m-%d %H:%M}", reverse("assignment_detail", args=[assignment.id]))
        messages.success(request, "Extension granted.")
    else:
        messages.error(request, "Could not grant extension.")
    return redirect("assignment_detail", assignment.pk)


@login_required
def grading_queue(request):
    qs = visible_submissions(request.user).select_related("assignment", "assignment__course", "student")
    form = SearchForm(request.GET)
    if form.is_valid():
        q = form.cleaned_data.get("q")
        status = form.cleaned_data.get("status")
        if status:
            qs = qs.filter(status=status)
        qs = _filter_text(qs, q, ["assignment__title", "assignment__course__code", "student__username", "student__email"])
        if form.cleaned_data.get("date_from"):
            qs = qs.filter(submitted_at__date__gte=form.cleaned_data["date_from"])
        if form.cleaned_data.get("date_to"):
            qs = qs.filter(submitted_at__date__lte=form.cleaned_data["date_to"])
    qs = qs.exclude(status=Submission.Status.NOT_STARTED)
    return render(request, "lms/grading_queue.html", {"submissions": qs, "form": form, "status_choices": Submission.Status.choices})


@login_required
def submission_detail(request, pk):
    submission = get_object_or_404(
        Submission.objects.select_related("assignment", "assignment__course", "student"), pk=pk
    )
    if not can_view_submission(request.user, submission):
        raise PermissionDenied
    return render(request, "lms/submission_detail.html", {"submission": submission})


@login_required
def grade_submission(request, pk):
    submission = get_object_or_404(
        Submission.objects.select_related("assignment", "assignment__course", "student"), pk=pk
    )
    if not can_grade_submission(request.user, submission):
        raise PermissionDenied
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "release" and not can_release_grade(request.user, submission):
            raise PermissionDenied("Teaching assistants cannot release grades.")
        old_grade = submission.draft_grade
        old_status = submission.status
        form = GradeForm(request.POST, instance=submission)
        if form.is_valid():
            with transaction.atomic():
                submission = form.save(commit=False)
                if not submission.grading_started_at:
                    submission.grading_started_at = timezone.now()
                submission.graded_by = request.user
                if form.cleaned_data.get("needs_resubmission"):
                    submission.status = Submission.Status.NEEDS_RESUBMISSION
                elif action == "release":
                    submission.release_grade(request.user)
                else:
                    submission.status = Submission.Status.GRADED
                submission.full_clean()
                submission.save()
                GradeChange.objects.create(
                    submission=submission,
                    changed_by=request.user,
                    old_grade=old_grade,
                    new_grade=submission.draft_grade,
                    old_status=old_status,
                    new_status=submission.status,
                    note="Released" if action == "release" else "Draft saved",
                )
                audit(request, "grade.changed", submission, f"Grade changed for {submission.student.username}", {"old_grade": format_grade(old_grade), "new_grade": format_grade(submission.draft_grade), "status": submission.status})
                if submission.status == Submission.Status.NEEDS_RESUBMISSION:
                    notify([submission.student], "Resubmission requested", submission.assignment.title, reverse("assignment_detail", args=[submission.assignment.id]))
                if action == "release":
                    notify([submission.student], "Grade released", submission.assignment.title, reverse("submission_detail", args=[submission.id]))
                    audit(request, "grade.released", submission, f"Released grade for {submission.student.username}")
                    simulate_webhooks("grade.released", {"object_id": submission.id, "student": submission.student.username})
            messages.success(request, "Grade saved.")
            return redirect("grade_submission", submission.pk)
    else:
        form = GradeForm(instance=submission)
    return render(
        request,
        "lms/grade_submission.html",
        {
            "submission": submission,
            "form": form,
            "can_release": can_release_grade(request.user, submission),
            "grade_history": submission.grade_changes.select_related("changed_by"),
        },
    )


@login_required
def document_download(request, pk):
    document = get_object_or_404(Document, pk=pk)
    if not can_download_document(request.user, document):
        raise PermissionDenied
    if document.submission_id:
        audit(request, "submission.downloaded", document.submission, f"Downloaded {document.original_name}", {"document_id": document.id})
    else:
        audit(request, "document.downloaded", document, f"Downloaded {document.original_name}")
    return FileResponse(document.file.open("rb"), as_attachment=True, filename=document.original_name)


@login_required
def discussion_board(request, course_id):
    course = get_object_or_404(Course, pk=course_id)
    if not can_access_course_material(request.user, course):
        raise PermissionDenied
    query = request.GET.get("q", "").strip()
    threads = course.discussion_threads.all()
    if not can_review_course(request.user, course):
        threads = threads.filter(visibility=DiscussionThread.Visibility.COURSE)
    threads = _filter_text(threads, query, ["title", "body", "created_by__username"])
    if request.method == "POST":
        form = DiscussionThreadForm(request.POST, can_create_staff_thread=can_review_course(request.user, course))
        if form.is_valid():
            thread = form.save(commit=False)
            thread.course = course
            thread.created_by = request.user
            if not can_review_course(request.user, course):
                thread.visibility = DiscussionThread.Visibility.COURSE
                thread.is_pinned = False
            thread.save()
            audit(request, "discussion.thread_created", thread, f"Created thread {thread.title}")
            messages.success(request, "Thread created.")
            return redirect("discussion_thread", thread.pk)
    else:
        form = DiscussionThreadForm(can_create_staff_thread=can_review_course(request.user, course))
    return render(request, "lms/discussion_board.html", {"course": course, "threads": threads, "form": form, "query": query})


@login_required
def discussion_thread(request, pk):
    thread = get_object_or_404(DiscussionThread.objects.select_related("course", "created_by"), pk=pk)
    if not can_view_discussion_thread(request.user, thread):
        raise PermissionDenied
    if request.method == "POST":
        if thread.is_locked and not can_review_course(request.user, thread.course):
            raise PermissionDenied("This thread is locked.")
        form = DiscussionCommentForm(request.POST)
        if form.is_valid():
            comment = form.save(commit=False)
            comment.thread = thread
            comment.created_by = request.user
            comment.save()
            thread.updated_at = timezone.now()
            thread.save(update_fields=["updated_at"])
            audit(request, "discussion.comment_created", comment, f"Commented on {thread.title}")
            messages.success(request, "Comment added.")
            return redirect("discussion_thread", thread.pk)
    else:
        form = DiscussionCommentForm()
    comments = thread.comments.select_related("created_by")
    if not can_review_course(request.user, thread.course):
        comments = comments.filter(is_moderated=False)
    return render(request, "lms/discussion_thread.html", {"thread": thread, "comments": comments, "form": form, "can_moderate": can_review_course(request.user, thread.course)})


@login_required
@require_POST
def discussion_moderate(request, pk):
    thread = get_object_or_404(DiscussionThread, pk=pk)
    if not can_review_course(request.user, thread.course):
        raise PermissionDenied
    action = request.POST.get("action")
    if action == "lock":
        thread.is_locked = True
    elif action == "unlock":
        thread.is_locked = False
    thread.save(update_fields=["is_locked"])
    audit(request, "discussion.moderated", thread, f"{action} thread {thread.title}")
    return redirect("discussion_thread", thread.pk)


@login_required
@require_POST
def comment_moderate(request, pk):
    comment = get_object_or_404(DiscussionComment.objects.select_related("thread", "thread__course"), pk=pk)
    if not can_review_course(request.user, comment.thread.course):
        raise PermissionDenied
    comment.is_moderated = not comment.is_moderated
    comment.save(update_fields=["is_moderated"])
    audit(request, "discussion.comment_moderated", comment, f"Moderated comment {comment.id}")
    return redirect("discussion_thread", comment.thread_id)


@login_required
def notifications(request):
    notes = request.user.notifications.all()
    if request.method == "POST":
        notes.filter(read_at__isnull=True).update(read_at=timezone.now())
        messages.success(request, "Notifications marked read.")
        return redirect("notifications")
    return render(request, "lms/notifications.html", {"notifications": notes})


@login_required
def admin_users(request):
    require_school_admin(request.user)
    qs = User.objects.select_related("profile").order_by("last_name", "username")
    q = request.GET.get("q", "").strip()
    role = request.GET.get("role", "").strip()
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
    if role:
        qs = qs.filter(profile__role=role)
    return render(request, "lms/admin_users.html", {"users": qs, "q": q, "role": role, "role_choices": UserProfile.Role.choices})


@login_required
def admin_user_detail(request, pk):
    require_school_admin(request.user)
    target = get_object_or_404(User.objects.select_related("profile"), pk=pk)
    user_initial = {
        "first_name": target.first_name,
        "last_name": target.last_name,
        "email": target.email,
        "role": target.profile.role,
        "is_active": target.is_active,
        "phone": target.profile.phone,
        "student_id": target.profile.student_id,
        "employee_id": target.profile.employee_id,
        "support_summary": target.profile.support_summary,
    }
    user_form = AdminUserForm(initial=user_initial)
    support_form = SupportNoteForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save_user":
            user_form = AdminUserForm(request.POST)
            if user_form.is_valid():
                old_role = target.profile.role
                target.first_name = user_form.cleaned_data["first_name"]
                target.last_name = user_form.cleaned_data["last_name"]
                target.email = user_form.cleaned_data["email"]
                target.is_active = user_form.cleaned_data["is_active"]
                target.profile.role = user_form.cleaned_data["role"]
                target.profile.phone = user_form.cleaned_data["phone"]
                target.profile.student_id = user_form.cleaned_data["student_id"]
                target.profile.employee_id = user_form.cleaned_data["employee_id"]
                target.profile.support_summary = user_form.cleaned_data["support_summary"]
                target.save()
                target.profile.save()
                audit(request, "user.updated", target.profile, f"Updated user {target.username}", {"old_role": old_role, "new_role": target.profile.role, "is_active": target.is_active})
                if old_role != target.profile.role:
                    audit(request, "role.changed", target.profile, f"Changed role for {target.username}", {"old_role": old_role, "new_role": target.profile.role})
                messages.success(request, "User updated.")
                return redirect("admin_user_detail", target.pk)
        elif action == "support_note":
            support_form = SupportNoteForm(request.POST)
            if support_form.is_valid():
                note = support_form.save(commit=False)
                note.subject_user = target
                note.created_by = request.user
                note.save()
                audit(request, "support.note_created", note, f"Support note for {target.username}")
                messages.success(request, "Support note saved.")
                return redirect("admin_user_detail", target.pk)
    return render(request, "lms/admin_user_detail.html", {"target": target, "user_form": user_form, "support_form": support_form, "support_notes": target.support_notes.all()})


@login_required
def admin_invite(request):
    require_school_admin(request.user)
    invite = None
    if request.method == "POST":
        form = InviteForm(request.POST)
        if form.is_valid():
            invite = Invitation.objects.create(
                email=form.cleaned_data["email"],
                role=form.cleaned_data["role"],
                invited_by=request.user,
                expires_at=timezone.now() + timezone.timedelta(days=form.cleaned_data["expires_in_days"]),
            )
            audit(request, "invitation.created", invite, f"Invited {invite.email}")
            messages.success(request, "Invitation created. Share the local acceptance link below.")
    else:
        form = InviteForm()
    return render(request, "lms/admin_invite.html", {"form": form, "invite": invite})


@login_required
def admin_course_staff(request):
    require_school_admin(request.user)
    if request.method == "POST":
        form = CourseStaffForm(request.POST)
        if form.is_valid():
            try:
                assignment = form.save()
                audit(request, "course_staff.assigned", assignment, f"Assigned {assignment.user.username} to {assignment.course.code}")
                messages.success(request, "Course staff assignment saved.")
                return redirect("admin_course_staff")
            except IntegrityError:
                messages.error(request, "That user is already assigned to this course.")
    else:
        form = CourseStaffForm()
    assignments = CourseStaff.objects.select_related("course", "user").order_by("course__code", "user__username")
    return render(request, "lms/admin_course_staff.html", {"form": form, "assignments": assignments})


@login_required
def admin_imports(request):
    require_school_admin(request.user)
    if request.method == "POST":
        form = ImportUploadForm(request.POST, request.FILES)
        if form.is_valid():
            document = save_document(
                form.cleaned_data["file"],
                category=Document.Category.IMPORT_FILE,
                uploaded_by=request.user,
            )
            job = ImportJob.objects.create(
                import_type=form.cleaned_data["import_type"],
                document=document,
                created_by=request.user,
            )
            process_import_job(job)
            audit(request, "import.processed", job, f"Processed {job.get_import_type_display()}", {"rows_processed": job.rows_processed, "rows_failed": job.rows_failed})
            if job.status == ImportJob.Status.COMPLETED:
                messages.success(request, "Import completed.")
            else:
                messages.error(request, "Import finished with errors. Review the job summary.")
            return redirect("admin_imports")
    else:
        form = ImportUploadForm()
    return render(request, "lms/admin_imports.html", {"form": form, "jobs": ImportJob.objects.select_related("created_by")[:20]})


def _export_rows(report, qs):
    if report == "grades":
        for submission in qs.select_related("assignment", "assignment__course", "student"):
            yield {
                "course": submission.assignment.course.code,
                "assignment": submission.assignment.title,
                "student_username": submission.student.username,
                "student_email": submission.student.email,
                "status": submission.status,
                "draft_grade": format_grade(submission.draft_grade),
                "released_grade": format_grade(submission.released_grade),
                "released_at": submission.released_at.isoformat() if submission.released_at else "",
            }
    elif report == "submissions":
        for submission in qs.select_related("assignment", "assignment__course", "student"):
            yield {
                "course": submission.assignment.course.code,
                "assignment": submission.assignment.title,
                "student_username": submission.student.username,
                "status": submission.status,
                "submitted_at": submission.submitted_at.isoformat() if submission.submitted_at else "",
                "attempt_number": submission.attempt_number,
                "attachment_count": submission.attachments.count(),
            }
    elif report == "progress":
        for enrollment in qs.select_related("cohort", "cohort__course", "student"):
            yield {
                "course": enrollment.cohort.course.code,
                "cohort": enrollment.cohort.name,
                "student_username": enrollment.student.username,
                "student_email": enrollment.student.email,
                "status": enrollment.status,
                "progress_percent": enrollment.progress_percent,
                "last_active_at": enrollment.last_active_at.isoformat() if enrollment.last_active_at else "",
            }


@login_required
def admin_exports(request):
    require_school_admin(request.user)
    form = ExportFilterForm(request.GET or None, course_queryset=Course.objects.all())
    if request.GET.get("download") == "1" and form.is_valid():
        report = form.cleaned_data["report"]
        fmt = form.cleaned_data["file_format"]
        course = form.cleaned_data.get("course")
        if report in ["grades", "submissions"]:
            qs = Submission.objects.all()
            if course:
                qs = qs.filter(assignment__course=course)
            if form.cleaned_data.get("status"):
                qs = qs.filter(status=form.cleaned_data["status"])
            if form.cleaned_data.get("start_date"):
                qs = qs.filter(updated_at__date__gte=form.cleaned_data["start_date"])
            if form.cleaned_data.get("end_date"):
                qs = qs.filter(updated_at__date__lte=form.cleaned_data["end_date"])
        else:
            qs = Enrollment.objects.all()
            if course:
                qs = qs.filter(cohort__course=course)
            if form.cleaned_data.get("status"):
                qs = qs.filter(status=form.cleaned_data["status"])
        rows = list(_export_rows(report, qs))
        filename = f"{report}-{timezone.now():%Y%m%d%H%M%S}.{fmt}"
        audit(request, "export.generated", None, f"Generated {report} export", {"format": fmt, "rows": len(rows), "course": course.id if course else ""})
        if fmt == "json":
            response = JsonResponse(rows, safe=False)
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
            return response
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=list(rows[0].keys()) if rows else ["empty"])
        writer.writeheader()
        writer.writerows(rows)
        response = HttpResponse(output.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
    return render(request, "lms/admin_exports.html", {"form": form})


@login_required
def admin_audit_log(request):
    require_school_admin(request.user)
    qs = AuditLog.objects.select_related("actor")
    action = request.GET.get("action", "").strip()
    q = request.GET.get("q", "").strip()
    if action:
        qs = qs.filter(action__icontains=action)
    if q:
        qs = qs.filter(Q(summary__icontains=q) | Q(object_type__icontains=q) | Q(actor__username__icontains=q))
    return render(request, "lms/admin_audit_log.html", {"events": qs[:200], "action": action, "q": q})


@login_required
def admin_integrations(request):
    require_school_admin(request.user)
    key_form = APIKeyForm(prefix="key")
    webhook_form = WebhookEndpointForm(prefix="webhook")
    raw_key = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create_key":
            key_form = APIKeyForm(request.POST, prefix="key")
            if key_form.is_valid():
                key, raw_key = APIKey.create_with_raw_key(name=key_form.cleaned_data["name"], created_by=request.user)
                audit(request, "api_key.created", key, f"Created API key {key.name}")
                messages.success(request, "API key created. Copy it now; it will not be shown again.")
        elif action == "create_webhook":
            webhook_form = WebhookEndpointForm(request.POST, prefix="webhook")
            if webhook_form.is_valid():
                endpoint = webhook_form.save(commit=False)
                endpoint.created_by = request.user
                endpoint.save()
                audit(request, "webhook.created", endpoint, f"Created webhook {endpoint.name}")
                messages.success(request, "Webhook endpoint saved.")
                return redirect("admin_integrations")
    return render(
        request,
        "lms/admin_integrations.html",
        {
            "key_form": key_form,
            "webhook_form": webhook_form,
            "api_keys": APIKey.objects.select_related("created_by"),
            "webhooks": WebhookEndpoint.objects.select_related("created_by"),
            "raw_key": raw_key,
        },
    )


def _api_user_from_request(request):
    header = request.headers.get("X-API-Key") or request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not header:
        return None, JsonResponse({"error": "API key is required."}, status=401)
    key_hash = APIKey.hash_key(header)
    try:
        key = APIKey.objects.select_related("created_by", "created_by__profile").get(key_hash=key_hash, is_active=True)
    except APIKey.DoesNotExist:
        return None, JsonResponse({"error": "Invalid API key."}, status=403)
    if not key.created_by.is_active:
        return None, JsonResponse({"error": "API key owner is disabled."}, status=403)
    key.last_used_at = timezone.now()
    key.save(update_fields=["last_used_at"])
    return key.created_by, None


@csrf_exempt
def api_courses(request):
    if request.method != "GET":
        return JsonResponse({"error": "Method not allowed."}, status=405)
    user, error = _api_user_from_request(request)
    if error:
        return error
    rows = [
        {
            "id": course.id,
            "code": course.code,
            "title": course.title,
            "status": course.status,
            "enrollment_mode": course.enrollment_mode,
        }
        for course in visible_courses(user).filter(status__in=[Course.Status.PUBLISHED, Course.Status.DRAFT, Course.Status.ARCHIVED])
    ]
    return JsonResponse({"courses": rows})


@csrf_exempt
def api_submissions(request):
    if request.method != "GET":
        return JsonResponse({"error": "Method not allowed."}, status=405)
    user, error = _api_user_from_request(request)
    if error:
        return error
    rows = []
    for submission in visible_submissions(user).select_related("assignment", "assignment__course", "student")[:500]:
        item = {
            "id": submission.id,
            "course": submission.assignment.course.code,
            "assignment": submission.assignment.title,
            "student": submission.student.username if not is_student(user) else user.username,
            "status": submission.status,
            "submitted_at": submission.submitted_at.isoformat() if submission.submitted_at else None,
        }
        if is_student(user):
            item["released_grade"] = format_grade(submission.released_grade) if submission.status == Submission.Status.RELEASED else None
        else:
            item["draft_grade"] = format_grade(submission.draft_grade)
            item["released_grade"] = format_grade(submission.released_grade)
        rows.append(item)
    return JsonResponse({"submissions": rows})
