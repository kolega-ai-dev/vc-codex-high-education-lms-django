# CourseWorks LMS

CourseWorks LMS is a Django/Postgres monolith for the `education-lms-001` benchmark. It implements course catalog and enrollment flows, cohorts, assignments, submissions, grading and release workflows, discussion boards, imports/exports, audit logging, notifications, local file storage, and API-key JSON endpoints.

## Local Setup

1. Create a virtual environment and install dependencies:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

2. Start local Postgres:

```bash
docker compose up -d postgres
```

If you already have Postgres running, create a database/user matching `.env.example`, or set `POSTGRES_*` variables in `.env`.

3. Initialize the database and seed demo data:

```bash
cp .env.example .env
python manage.py migrate
python manage.py seed_demo --reset
```

4. Run the app:

```bash
python manage.py runserver 127.0.0.1:8000
```

If port 8000 is busy, use another port such as `127.0.0.1:8001`.

## Demo Credentials

All demo users use password `DemoPass123!`.

| Role | Username |
| --- | --- |
| School admin | `admin@lms.test` |
| Instructor | `instructor@lms.test` |
| Teaching assistant | `ta@lms.test` |
| Student | `student@lms.test` |

The seed command also creates 30 students, 4 instructors, 3 teaching assistants, 8 courses, 4 cohorts, 12 assignments, 60 submissions, 20 discussion threads, submission attachments, grade history, notifications, webhooks, support notes, and audit events.

Seeded API key for local checks:

```text
lms_demo_admin_api_key_for_local_checks
```

Example:

```bash
curl -H "X-API-Key: lms_demo_admin_api_key_for_local_checks" \
  http://127.0.0.1:8000/api/v1/courses/
```

## Core Workflows

- Students can browse/enroll in published courses, view enrolled course material, submit assignment text and files, comment in course discussions, and view only released feedback.
- Instructors can manage assigned courses, create/publish/close/archive assignments, review submissions, save draft grades, request resubmission, and release grades.
- Teaching assistants can review assigned course submissions and save draft feedback, but cannot publish assignments or release grades.
- School admins can manage users, roles, account enablement, invitations, support notes, courses, cohorts, staff assignments, imports, exports, API keys, webhooks, and audit logs.
- File downloads are checked server-side by course enrollment, staff assignment, or ownership. Submission downloads create audit events.
- CSV import supports users and enrollments. CSV/JSON export supports grades, submissions, and progress reports.
- `python manage.py run_lms_jobs` simulates scheduled work: late marking, due reminders, and stale assignment closure.

## Validation and Security Controls

- Django auth sessions, CSRF protection, password reset views, and password validators are enabled.
- Role and object checks are enforced in every protected view, download route, export/import/admin route, and API route.
- Student grade views hide draft grades, draft feedback, and instructor notes until release.
- Uploads are stored locally under `media/`, with extension and size validation plus persisted document metadata.
- User-generated discussion and submission text is rendered through Django templates with escaping.
- API keys are stored as SHA-256 hashes; raw keys are only displayed when created.
- Audit events cover grade changes, grade releases, submission downloads, enrollment changes, imports, exports, role changes, and support workflow actions.

## Tests and Checks

Run the test suite:

```bash
python manage.py test
```

Run framework checks:

```bash
python manage.py check
```

Reset and reseed the local database:

```bash
python manage.py seed_demo --reset
```

## Implementation Summary

Implemented screens include public login/catalog, role-specific dashboards, course list/detail/create/edit, cohort management, assignment list/detail/create/edit/status transitions, submission detail, grading queue and grade release screen, course discussion board/thread moderation, document uploads/downloads, notifications, profile update, admin user management, invite onboarding, course staff assignment, imports, exports, audit log viewer, and integration settings.

Everything in the requested scope is implemented as a working local version. No known requirements were intentionally skipped.
