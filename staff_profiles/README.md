# Alderwick V1 — Staff workspace and clinical record assistant

## Purpose and release status

This contribution adds a role-scoped staff workspace and a human-confirmed patient-record assistant to the existing Django application. It is a development/classroom release for fictional data, not an approval for clinical production or regulatory compliance.

Integrated upstream baseline: `43573f0ff86ffefc1ca9b15f7fce630c2c90c369`.
Verified sandbox revision: `3f8559e1616f4c2fd99f0da12f611e7257245527`.
Both sandbox runs passed 60 workspace tests + 388 existing application tests (448 total per run), schema checks, migrations and Chromium browser smoke tests. The transferred application and test files must match that verified revision; this README and destination-specific workflow are release adaptations. Original-repository CI is a separate check before merging.

## Quick start (development only)

Use an isolated checkout or Codespace; do not use real patient data. Follow the repository README and USER-GUIDE.md for environment setup and fictional demo accounts.

```sh
python -m pip install -r requirements.txt
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate
python manage.py runserver 0.0.0.0:8000
```

For an empty demo database, use the existing `python manage.py seed_demo_data` command without reset. Back up an existing development database before migrating. Do not reset shared data. Open the forwarded **private** port and sign in. The normal `config.settings` and `config.urls` now include the staff workspace. The older `staff_profiles.settings` module remains a compatibility alias. Existing login destinations are unchanged.

| Route | Purpose |
|---|---|
| /staff/profiles/ | Role-specific workspace |
| /staff/profiles/patient/<id>/ | Authorized patient profile |
| /staff/profiles/availability/ | Scoped appointment availability |
| /staff/profiles/staff/ | Superadministrator staff management |
| /staff/profiles/archives/ | Superadministrator archive directory |
| /staff/assistant/ | Existing employee assistant with patient records mode |
| /portal/ | Existing patient portal |

## Roles and access

| Role | Read scope | Write scope |
|---|---|---|
| Doctor | Care-related active patients, own appointments, clinical records, aggregate monitoring | Patient registration and demographics; clinical entries; own draft creation, editing, signing and signed-note addenda; authorized scheduling |
| Front office | Active patients associated with assigned office, office appointments and administrative demographics | Allowed contact/address/insurance/language/emergency-contact fields; authorized scheduling; no clinical edits or new patient registration via the workspace assistant |
| Verified superadministrator | Facility-wide active patient directory, records, schedules, monitoring, archive directory and staff accounts | Permitted clinical/demographic forms, scheduling, staff creation/role assignment, archive/restore; cannot use doctor-only visit create/sign/amend |
| AI engineer | Aggregate monitoring only | No patient record operations |
| Patient | Own released records and personal information through existing portal | Existing portal self-service actions only |

The workspace checks identity from an authenticated Django request, re-reads active users, requires an active provider for doctors, office assignment for front office, and both is_staff and is_superuser for administrators. Legacy paths retain their existing authorization policies; workspace permissions are not a universal replacement for all legacy access controls.

## Staff assistant: example workflow

1. Open /staff/assistant/ as a doctor or front-office employee.
2. Select **Patient records** mode. Say `Open Michael Anderson` (fictional name) or provide an MRN; resolve ambiguous identities before proceeding.
3. Ask for a supported operation, such as `Add a mild latex allergy with rash` (doctor) or `Update phone number to 555-0199` (front office).
4. The assistant returns a review-and-confirm link. Nothing is saved to the clinical chart at this stage.
5. Inspect the proposed changes and select Confirm change. Discard or let the proposal expire if incorrect.
6. Check the patient profile or released portal information. Clear patient context before beginning general reference questions.

Other explicit local commands include `Show profile`, `Find appointment availability`, `Cancel the next appointment`, `Update assessment to [clinician-supplied text]`, `Sign the draft`, `Resolve condition [description]`, and `Discontinue medication [name]`. Medication recording needs explicit drug, dose, route and frequency. Draft registration and signed addenda use explicit semicolon-delimited formats. See conversation.py for accepted patterns and services.py for the action/field allowlists. This is not unrestricted natural-language understanding or autonomous diagnosis/prescribing.

The local record adapter works without Gemini. Reference functions retain the existing Gemini configuration and published-source workflows. `ALDERWICK_SYNTHETIC_RECORD_CHAT` must remain unset or 0 except for explicitly authorized fictional demonstrations; enabling it permits an external model to interpret fictional record context. Never enable it with actual patient information. The model cannot approve or execute a record write.

## Architecture and data flow

```
Authenticated staff browser
  -> existing employee assistant endpoint (clinic/staff_assistant.py)
  -> local record dispatch (record_chat.py / conversation.py)
  -> scoped lookup and action planning (permissions.py)
  -> validated proposal (services.py, Proposal model)
  -> human review link
  -> CSRF-protected confirmation POST (views.py)
  -> transaction / fresh authorization / version check
  -> existing shared clinic model + audit event
  -> appropriate patient portal read
```

| Module | Responsibility |
|---|---|
| staff_profiles/permissions.py | Deny-by-default role and patient/appointment/provider scope |
| staff_profiles/conversation.py | Local intent recognition, patient session context, supported commands, optional fictional-only model planning |
| staff_profiles/record_chat.py | Explicit MRN commands, dispatch and record/reference isolation |
| staff_profiles/services.py | Allowlisted action forms, previews, snapshots, proposal lifecycle, transaction-safe confirmation, monitoring aggregates |
| staff_profiles/archives.py | Reversible archive/restore operations and unresolved-appointment protection |
| staff_profiles/models.py | Proposal, ArchivedPatient, ArchivedStaff, VisitAmendment |
| staff_profiles/views.py and urls.py | Protected web routes, forms, confirmation, staff management |
| staff_profiles/templates/ and static/css/workspace-refresh.css | Role dashboards, profile, confirmation, availability, archive and staff UI |
| clinic/services.py | Shared booking checks, active-patient filtering and care relationships |
| clinic/staff_assistant.py and static/js/staff_assistant.js | Internal employee chat integration and mode switching |
| clinician/views.py and frontdesk/views.py | Existing active directories and archive-aware intake |
| portal/views.py and portal/templates/portal/visit_detail.html | Patient-owned signed-note addendum display |
| config/settings.py and config/urls.py | Register extension in standard application |
| staff_profiles/tests.py and browser_smoke.py | Automated authorization, integrity, regression and browser acceptance |

## Data models and permitted operations

Proposal stores a UUID, authenticated actor, session digest, action, target/record IDs, validated payload, SHA-256 fingerprint, creation/expiry and consumption timestamps. Five-minute expiry; single-use consumption; fresh validation at confirmation. Partial edits merge only permitted existing fields. Stale or conflicting changes are rejected. Expired rows are cleaned when that actor stages a new proposal; a production retention policy is still needed.

ArchivedPatient preserves the chart via a protective one-to-one marker. ArchivedStaff records the employee, archive author/time, linked provider and prior availability. VisitAmendment stores the signed visit, author, timestamp, reason, clinical addendum and optional patient-facing addendum. Signed visit content is not rewritten by the new interface.

Migrations 0001 (proposal), 0002 (archive markers), 0003 (visit amendment) add tables without deleting existing patient data.

Supported actions: patient.create, patient.edit, allergy, condition, medication, lab, visit.draft, visit.create, visit.sign, visit.amend, appointment.book, appointment.cancel, appointment.reschedule. Every proposal checks action, field and record ownership; doctor-only visit actions enforce provider ownership. The front desk cannot edit core identity or clinical fields using the record assistant. Employee management and archive operations use separately authorized web forms, not model-driven record actions.

## Scheduling, archival and patient visibility

Booking checks provider availability, active provider/patient status and patient overlap; confirmation rechecks slot availability. Rescheduling updates the existing appointment. Archive blocks upcoming scheduled and checked-in encounters; resolve them first. Staff archival disables login and provider availability, restoration restores prior provider state. Patient archive hides active directories and prevents new bookings. Historical authorized care access and patient portal access remain by design. Archival is not deletion, anonymization or universal access revocation.

The portal reads shared records: confirmed demographic and released clinical changes appear through existing views. Draft notes remain private until signed. Signed-note addenda are application-level append-only; only patient-facing addendum text is exposed to the owning patient's portal. This is not database-level immutability.

## Security boundaries

- Authentication, server-side permissions, scoped model queries, explicit field allowlists and Django form validation.
- Session- and actor-bound proposal IDs, expiry, replay rejection, fresh fingerprints and transaction-protected confirmation.
- CSRF-protected POST, explicit human confirmation, no model-generated identity or confirmation authority.
- Private record mode separates its context from general reference queries; clearing context is required before switching. No claim of universal data-loss prevention for arbitrary text.
- Public chatbot source unchanged from the imported upstream revision; two portal files intentionally changed for addenda.
- Audit events record access, confirmed changes, denied operations and archive/staff changes. Monitoring shows database reachability and aggregate counts, not continuous uptime or intrusion detection.
- Do not put clinical payloads into logs, external models, screenshots or public demo environments.

## Verification and troubleshooting

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate --noinput
python manage.py test staff_profiles --verbosity 2
python manage.py test accounts aiops audit chatbot clinic clinician devtools frontdesk portal public --verbosity 2
```

Browser verification creates synthetic records in the database. Run only in a disposable development database:

```sh
python -m pip install playwright
python -m playwright install --with-deps chromium
python -m staff_profiles.browser_smoke
```

The browser script verifies doctor allergy staging/no-write-before-confirmation, front-office phone changes, patient portal reflection, superadministrator dashboard/profile and AI engineer aggregate-only access plus 403 on chart access. It saves ten screenshots in browser-screenshots/. Unit tests cover role bypass, cross-patient/session access, stale/replayed/expired proposals, CSRF, clinical validation, scheduling conflicts, archive and restoration, signed addenda and private-history separation. Regression suite covers the imported team's application features; model I/O is mocked for tests. This is not live Gemini validation or comprehensive end-to-end testing of every possible interaction.

If a proposal expires or returns conflict, prepare a fresh proposal and check the latest record. If a lookup is ambiguous, supply exact MRN/name. If 403, verify assigned role, active provider, office and record scope; do not weaken permissions. If migrations fail, inspect migration output and restore from a verified backup rather than deleting the database. For missing screenshots, inspect browser job logs/artifacts.

## Upstream integration and release evidence

The sandbox baseline was updated to the exact original upstream tree. 90 upstream path changes were imported; five overlapping files were reconciled without replacing teammates' newer features. The new staff module is enabled in normal configuration. The final combined revision passed independent push and pull-request verification.

- Sandbox verification: https://github.com/tharlacher/Alderwick-dev-sandbox/actions/runs/47187445658
- Second run: https://github.com/tharlacher/Alderwick-dev-sandbox/actions/runs/47187435370
- Screenshots: https://github.com/tharlacher/Alderwick-dev-sandbox/actions/runs/47187445658/artifacts/15766432263

Sandbox links require access. Before merging, confirm the original main branch has not advanced unexpectedly, review the pull request, check the original-repository CI and obtain teammate approval. No production deployment is included.

## Remaining production gates

Real patient data is out of scope. Require independent security/privacy and compliance review, production secret/HTTPS/cookie settings, controlled database migrations/backups, PostgreSQL or target-database concurrency testing (SQLite does not implement row-level select_for_update semantics), retention/redaction policy, broader authorization review of legacy routes, operational monitoring, recovery tests, accessibility and clinician workflow validation. Local deterministic phrasing and model-mocked tests do not establish universal conversational competence, clinical accuracy, HIPAA compliance or production readiness.

