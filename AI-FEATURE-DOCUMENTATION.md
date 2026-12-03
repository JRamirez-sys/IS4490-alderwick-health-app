# Alderwick Health Project Documentation: AI Features and Evaluation

## Project summary

**Last verified: December 3, 2026.** Alderwick Health is a fictional Django healthcare application with a public website, authenticated patient portal, front-office workspace, clinician workspace, and AI-operations area. All people, records, policies, and clinical data in the demonstration environment are synthetic.

The AI solution has three audiences: public visitors and patients looking for clinic or general health information; front-office staff and doctors handling information and administrative workflows; and AI engineers or administrators monitoring the system. AI supports discovery, summarization, translation, drafting, and aggregate prioritization. It is not used to diagnose, prescribe, select treatment, make an appointment, or update a patient's chart.

The selection principle is to use Gemini when language generation, translation, or source-grounded explanation adds value, while keeping retrieval, authorization, safety routing, record access, validation, and final decisions under application or human control. Most features exclude patient records and personal details. Patient health-topic lookups send only the topic the patient enters to Google's AI and Search services; they do not access the patient's chart. Translation is a deliberate higher-sensitivity exception: selected patient messages, appointment-request fields, or portal-page text are sent to Gemini and can contain patient-specific information. These actions are role/configuration controlled and audited; demonstrations must use synthetic data only.

## Implementation overview

- **Application:** Django views and role-protected workspaces serve the public site, patient portal, front office, clinicians, AI engineers, and administrators. Authorization is enforced on the server, not just by hiding navigation links.
- **Model integration:** Generative calls go through [`clinic/gemini.py`](./clinic/gemini.py), using Google's `google-genai` SDK. The wrapper selects the configured/approved model, builds request configuration (including optional temperature and output limits), records operation metadata, converts provider failures to application errors, and optionally traces supported calls in LangSmith.
- **Runtime configuration:** `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) authenticates Gemini. `GEMINI_MODEL` defaults to `gemini-3.5-flash-lite`; `GEMINI_APPROVED_MODELS` can allow additional model IDs. `GOOGLE_GENAI_USE_VERTEXAI` chooses Vertex AI versus the Google AI Studio endpoint. Translation has separately managed enabled languages and approved model settings.
- **Operational records:** `AIOperation` stores timestamp, operation, status, model, actor role, target language, input count, duration, and error type. It deliberately does not store prompts or model replies. Public-summary cache events and local allergy-check audit events are tracked separately from Gemini calls.
- **External observability:** LangSmith tracing is optional. When configured, traces include scrubbed operation/model and token/output metadata; prompt and response content, patient identifiers, medicine names, and raw tool outputs are excluded. Application-level operation logging still works without LangSmith.
- **Human control:** Staff review drafts and suggestions; the application does not send drafts or make clinical decisions for them. Deterministic workflows and access checks decide which data or tools a model can use.

## Customer-facing feature: Visitor assistant

### What it does

The homepage chatbot answers eligible questions about public clinic information, such as providers, insurance, locations, and published patient resources. The provider concierge offers a second customer workflow: visitors select directory filters, the application searches active provider listings, and Gemini summarizes the matches. Visitors can also request PDF/email summaries of public policies and the insurance acceptance matrix.

### Patient health-topic lookup

Patients can look up general information about a medicine, allergy, or health condition from the **Health topics** page in the authenticated portal. The lookup searches public health sources and displays validated citations. Only the selected topic type and entered topic are sent to Gemini with Google Search grounding; the feature never reads or sends the patient's medications, allergies, or conditions from their chart. Patients are told not to enter symptoms or personal details. The lookup is educational only: it does not diagnose, recommend treatment, or provide medication doses.

### How the chatbot works

1. The application classifies the visitor's message locally and handles emergency, crisis, medical-advice, greeting, and other non-RAG intents with deterministic responses.
2. For an eligible public-information question, local code retrieves current public provider or published policy data from the database.
3. The application sends Gemini a canonical topic, limited public filters, and retrieved public facts. It does not send the visitor's original message or access patient records.
4. Gemini phrases a concise answer using only the supplied facts. The application bounds and validates the output. If Gemini fails or returns invalid content, the chatbot uses its deterministic website answer.

The public provider concierge follows a separate structured workflow: collect visitor-selected filters, search the public directory, then ask Gemini to summarize verified matches. It does not assess clinical suitability, book appointments, or accept free-text health details.

Public policy and insurance summaries are cached by source content, prompt instructions, and Gemini model. A matching request reuses the saved summary; a source or prompt/model change causes the next request to discard the stale entry and generate a new one. Appointment-request summaries contain visitor-selected preferences and are not cached.

### Why this feature was chosen

Visitors often need help navigating provider, insurance, and policy information. Retrieval grounds answers in Alderwick's own published information instead of relying on an ungrounded general answer. A directory concierge and short policy summaries also make existing content easier to use without asking visitors to disclose symptoms or create an account.

We chose not to build a symptom checker, autonomous appointment-booking agent, or patient-chart summarizer. Those features would require clinical decision safeguards, sensitive-data approval, and additional operational controls.

## Employee-facing feature: Employee assistant and medicine tool agent

Front-office staff and doctors can use the Employee assistant for questions about published clinic policies, public website information, general medicine questions, and response drafts. Policy answers cite validated published policy sources. Drafts are not sent automatically; an employee reviews them before use.

For general medicine lookup, Gemini can invoke the `medicine_lookup_tool` through a single-tool function-calling loop. The tool validates the medicine-only input, uses Google Search grounding, and returns citations from approved medical/government sources. The application rejects patient identifiers and does not access patient charts for this lookup. Patient allergy matching is a separate, clinician-only, local read-only tool and is not sent to Gemini.

The clinician **Document generator** can draft neutral work/school absence-note wording at temperature 0. Its prompt is fixed and contains no patient-entered details; doctors enter patient and date information separately, then review and edit the draft before downloading. The medication-order PDF is a deterministic sample template: medication, strength, directions, quantity, refills, and pharmacy are entered by the clinician and are never sent to or modified by AI. It is marked not valid for dispensing.

This employee feature demonstrates an agent/tool workflow more explicitly than the visitor chatbot. The visitor chatbot is a controlled RAG workflow, not an autonomous planner that chooses arbitrary tools.

## Feature selection and business value

Selection started with the project requirement for a customer-facing Gemini feature and the clinic's practical information needs. The feature set was then expanded in response to requests for general patient health-topic lookups, clinician document drafting at temperature 0, staff access to common policies, and operational visibility. The design criteria were:

1. **Solve a repeated information or administrative task.** Public information navigation, medicine references, translations, routine drafting, and queue prioritization are plausible sources of friction for patients and staff.
2. **Use the least sensitive data that can solve the task.** Prefer published policy/provider data, an entered general topic, or aggregate queue counts over patient records. Translation is the documented higher-sensitivity exception because selected patient messages, appointment-request fields, and portal-page text can contain patient-specific information.
3. **Keep the model away from clinical authority and irreversible actions.** The model may explain, summarize, translate, or draft, but people make clinical and operational decisions and approve messages/documents.
4. **Make outputs verifiable and failure behavior testable.** Grounding, source links, allowlists, validation, explicit errors or deterministic fallbacks, and mocked external calls support evaluation.
5. **Demonstrate the required technical concepts without over-automating.** The solution uses RAG, structured workflows, constrained tools, and observability, but not an open-ended agent with unrestricted access.

We deliberately did not build a symptom checker, autonomous appointment-booking agent, AI prescription writer, or patient-chart summarizer. Those would create clinical, privacy, and operational risks beyond this project's requirements. The table covers the broader AI inventory, not only the two main class-demo workflows.

The business benefits below are expected outcomes, not measured ROI. The current application records feature usage and reliability but does not measure customer-question deflection, employee time saved, appointment conversion, or patient outcomes.

| Feature | Why it was selected | Business value and limits |
|---|---|---|
| Public visitor chatbot (RAG) | Visitors ask the same questions about providers, policies, and services in different words. | Makes existing public information easier to find and may reduce repetitive front-desk questions. Answers remain grounded in public facts; no patient records or original free-text message go to Gemini. |
| Public specialty explainer | Specialty names can be unfamiliar to visitors. | Gives a concise, cited explanation for an active listed specialty using Google Search grounding. It explains a specialty, not a diagnosis or whether a visitor should seek care. |
| Provider concierge | Visitors can have trouble narrowing a large directory. | Filters current public provider listings by available choices and summarizes matches, helping visitors continue to a profile or appointment-request form. It does not make clinical-suitability decisions or book appointments. |
| Public policy and insurance summaries | Long pages and plan matrices can be hard to review quickly or retain for later. | Produces downloadable/email PDFs based on approved source content. Content-keyed caching avoids repeat Gemini calls for unchanged policy/insurance summaries. It does not guarantee insurance coverage. |
| Appointment-request summary | A visitor may want a short recap of their request after submitting it. | Summarizes only selected specialty, provider, and clinic choices so the visitor can review them. Identity, contact, insurance, and free text are excluded; these summaries are not cached. |
| Patient health-topic lookup | Patients may want a plain-language reminder of what a medicine, allergy, or condition is. | Authenticated patients search public sources and receive validated citations. Only the entered topic is sent to Gemini/Search; chart data is excluded. It provides education, not diagnosis, treatment, or dosing advice. |
| Clinician document generator | Doctors need common administrative documents without drafting from scratch. | Creates a reviewable absence-note draft from a fixed, patient-free AI prompt and a deterministic medication-order template from clinician-entered details. It does not select or alter medication orders; all drafts require clinician review. |
| Employee assistant and public website assistant | Staff need quick access to published procedures and public clinic information and may need help drafting routine replies. | Reduces time spent searching while retaining staff review. Policy citations are validated; drafts are not sent automatically; the public-site assistant cannot retrieve patient or staff records. |
| General medicine lookup | Staff may need to find reliable general medicine information. | Uses web-grounded public sources and a citation allowlist to make source review easier. It is general information, not patient-specific advice, and does not access charts. |
| Clinician allergy matching | Clinicians need to check a medication name against an authorized patient's allergy list. | Provides a local, exact-name, read-only match within the clinician's authorized panel. This is not a Gemini call; it does not send patient data to Gemini, and its use is audited. |
| Translation assistant | Patients and staff may need selected messages, appointment requests, or portal content in another enabled language. | Reduces language friction. Translation sends selected text to Gemini; patient messages, request fields, and portal-page text may contain patient-specific information. This higher-sensitivity use is governed by published settings, role-specific access, and audit records, and should only be demonstrated with synthetic records. |
| Daily operations brief | Staff need help prioritizing queues without transmitting case details. | Gemini organizes aggregate queue counts and ages into a prioritization aid; it cannot complete tasks. Staff inspect the actual queue and decide what to do. |
| AI observability review and monthly report | Managers and AI engineers need a repeatable view of volume, reliability, model changes, caching, and traces. | The deterministic monthly PDF makes operational trends reviewable; an optional Gemini-generated review provides a human-reviewed advisory. It supports oversight, not authoritative billing totals or proof of financial impact. |
| AI audit review | Administrators need help interpreting monthly audit-volume patterns. | Summarizes counts grouped by action and role while excluding identities and raw event details. It is advisory, not a security finding; administrators must verify against source audit events. |

## Related document workflows that are not AI

The solution also includes document work that intentionally does not call a model:

- The front-office **Printable patient documents** page creates branded PDFs from the complete current text and effective date of public patient resources, such as the New Patient Policy and Notice of Privacy Practices. Only `PolicyDocument` rows marked public are listed or downloadable. These are copies of published sources, not generated or summarized policy language, and they contain no patient-specific data.
- The clinician's medication-order PDF is a deterministic sample populated only from fields entered by the clinician. It is explicitly not valid for dispensing. The only AI function in that generator is the generic, patient-data-free absence-note wording draft.
- The public policy-detail pages format the same published policy records for easier reading. The downloadable staff copies retain their source content; staff should verify the effective date before handing out a printout.

The current source library contains public policy/information pages rather than standalone intake or records-release form files; this feature does not invent or substitute for those forms.

## Class concepts demonstrated

| Class concept | How the project applies it |
|---|---|
| Gemini | Customer chatbot answers, provider summaries, public document summaries, patient health-topic explanations, clinician absence-note wording, employee policy answers/drafts, and grounded medicine lookups use the shared Gemini integration. |
| RAG | Visitor questions retrieve current public provider or published policy records before generation. Employee policy answers retrieve published practice documents and validate returned source identifiers. |
| Workflow | The visitor path classifies, retrieves, generates, validates, and falls back. Summary delivery retrieves approved public content, generates/reuses a summary, creates a PDF, and optionally emails it. |
| AI agent and tools | The employee medicine lookup uses a Gemini function declaration for a constrained tool, validates its arguments, executes the tool, then asks Gemini to produce the final response. Other workflows use explicitly selected application tools. |
| Observability | The AI Operations dashboard and monthly PDF report summarize operation counts, errors, duration, and available LangSmith root runs, traces, and spans. LangSmith requires credentials to show live data. |
| Logging | Application operation records contain metadata such as operation, model, actor role, status, and duration, not prompts or replies. Public summary cache hits, misses, and stale-entry invalidations are recorded separately from Gemini calls. |
| Testing | Django tests cover RAG retrieval and privacy boundaries, public/private policy filtering, patient health-topic access and chart-data exclusion, clinician document access and AI input boundaries, tool use, model failures, limits, cache reuse/invalidation, dashboard metrics, and reports. |

## AI Operations dashboard and monthly report

The AI Operations area is restricted to the AI engineer role. Its purpose is to let an operator answer: which capabilities are being used, are calls failing or slowing down, what model/settings are active, are cached summaries reducing duplicate requests, and are external traces available for investigation?

The dashboard shows:

- **All-time activity:** recorded model-operation total and failed-call total.
- **Last-30-day performance:** calls, success rate, failures, and average duration overall and grouped by named feature/agent, including last-used time.
- **Capability inventory:** each feature's audience, declared tools, and data-access boundary. This helps an engineer review what a feature is allowed to see, not just how often it is used.
- **LangSmith observability, when configured:** root-run count, trace count, child-span count, failed roots/spans, average root duration, LangSmith-reported token and cost totals when available, and up to ten recent linked traces with status, span count, start time, and duration. Queries are limited to 5,000 roots and 5,000 spans; a cap warning means totals are lower bounds. Missing credentials and query failures are shown as status, not silently treated as zero.
- **Public summary-cache analytics:** requests, hits, misses, hit rate, and stale entries discarded, broken down by policy/insurance/appointment summary type. A hit reuses a saved public summary rather than making a Gemini call; cache events are therefore not counted as model calls.
- **Clinician allergy-tool aggregates:** check count, checks with matches, and match rate. These local checks are not Gemini calls, and identities, medication names, and allergy details are excluded. Match rate is activity information, not an accuracy measure.
- **Translation configuration:** active state, model, enabled languages, and supplemental guidance; an engineer can save a draft and explicitly publish it. Only approved model choices and style/terminology guidance are accepted.
- **Recent activity:** the latest 100 recorded model calls with timestamp, operation, model, actor role, language, item count, status, duration, and error type. Prompts, replies, and patient identifiers are not shown.

An engineer can select a completed month and download a saved PDF report. The report includes aggregate operation counts, failures, success rates and durations; model IDs and first recorded use; published model changes; the Gemini SDK version; feature access by role and tool/data-boundary descriptions; cache metrics; and LangSmith metrics plus up to five recent root traces. Saved reports are snapshots and can be reopened later. An optional Gemini observability review summarizes supported aggregate trends for human review.

**Cost and trace interpretation:** `AIOperation` records do not currently retain Gemini token usage or cost. LangSmith may report tokens and cost for traced LLM runs, but those values are displayed only when available and are not correlated to individual application-operation rows. They are not guaranteed to cover every Gemini call and should not be treated as the authoritative provider invoice. Use the Google AI/Vertex billing console for actual charges. LangSmith requires `LANGSMITH_API_KEY`; without it, live trace data is unavailable while local operation metrics remain available.

The dashboard is an operational monitor, not a business-impact dashboard: it can show adoption proxies, reliability, latency, cache behavior, and some external trace data, but it does not prove that AI reduced costs, workload, or clinical risk.

## Safety, failure modes, and limitations

- **Incorrect or unsupported model answers:** Retrieval limits the source material, instructions prohibit unsupported claims, output is validated, and visitors/staff are directed to verify important information against the source page. The assistant is not a substitute for clinical judgment.
- **Incomplete or outdated website content:** Retrieval uses current database records, but incorrect source records can still produce incorrect answers. Staff should keep published provider, insurance, and policy data accurate.
- **Gemini unavailable, rate-limited, or misconfigured:** Public chatbot requests fall back to deterministic answers; other features show an availability error rather than a fabricated success. Summary generation is rate-limited and output length is bounded.
- **Sensitive information:** The public RAG path sends a topic/filter and retrieved public facts, not the original visitor message. Most other tools exclude patient details. Translation is an explicit exception: selected patient messages, appointment-request fields, and portal-page text are sent to Gemini and can contain patient-specific information. These actions require the relevant role or patient account and are audited. Staff are instructed not to enter patient details in general-purpose tools, and class demos must use synthetic records only.
- **Patient health-topic lookup:** Search text is sent to Google's AI and Search services. The patient portal warns users to enter a general topic only, rejects common personal-context patterns, never reads chart data, and limits lookup frequency. Responses must have citations from approved public medical sources and do not provide diagnosis, treatment, or dosing advice.
- **Clinician document drafts:** Temperature 0 does not guarantee factual accuracy. The absence-note model call receives only a fixed generic prompt; the doctor reviews and edits its wording and supplies dates and patient identity locally. Prescription/order values are manual and the sample PDF warns that it is not valid for dispensing.
- **Email delivery failure:** The page reports the failure and offers PDF download as an alternative.
- **Duplicate public summary cost:** The shared database cache reuses unchanged policy/insurance summaries. Source, prompt, or model changes invalidate the old summary on the next request. Cache hits are visible separately from actual Gemini calls.
- **Missing LangSmith credentials or API outage:** LangSmith analytics are marked not configured or unavailable. The application dashboard remains usable, but live trace links and metrics will not appear.
- **Not an autonomous customer agent:** Public workflows use deterministic routing and explicit retrieval. The customer-facing feature should be presented as Gemini-powered RAG and workflow orchestration, not as an autonomous agent.

## Reproducible testing and demonstration

### Automated tests

From the repository root with the project's Python environment active:

```bash
python manage.py test
```

On December 3, 2026, the full Django suite passed **387 tests**. Django's system check found no issues. Tests use a temporary test database and mock external Gemini/Search behavior, so they evaluate application logic and guardrails without requiring a live model request. The AI-operation migrations are included in the repository; run migrations and load synthetic demo data before a manual demo if the local database is empty:

```bash
python manage.py migrate
python manage.py seed_demo_data
python manage.py runserver
```

### What testing found

- The 387-test run includes access-control, retrieval, citation validation, privacy-boundary, safety-fallback, tool argument and tool execution, rate-limit, email/PDF, summary-cache, dashboard, report, and AI configuration tests across the application.
- Specific AI tests check that visitor free text and chart data stay outside the intended prompts, private policies are not retrieved, output and citations are validated, cached public summaries are reused and invalidated when their inputs change, and provider failures are reported or handled by the documented fallback.
- Clinician tests check doctor-only access, that the absence-note prompt receives no patient-entered values, that temperature 0 is forwarded, and that clinician-entered medication fields are not sent to AI.
- Patient health-topic tests check patient-only access, chart-data exclusion, query validation, citations, and rate limiting. Translation tests cover role and setting controls; portal translation is intentionally allowed to send the selected page text.
- Front-office document tests check that only public policy documents are listed/downloadable, that a PDF is created from the selected published source, and that the download endpoint is front-office-only and GET-only.
- Manual browser checks used synthetic data: the patient portal's Health topics and summary pages were previewed; as a doctor, both document PDFs returned `200 application/pdf`; as front-office staff, the document list showed the nine published patient resources and the privacy-notice PDF returned `200 application/pdf` with a valid `%PDF-` signature. A patient account received `403 Forbidden` when opening the staff-only documents page.
- Gemini calls are mocked in automated tests. No live Gemini generation or live Google Search grounding request was made for these checks, so results do not prove model answer quality, external service availability, or actual Gemini cost. LangSmith live queries were also not verified because no LangSmith key was configured.
- The full test run emitted one non-blocking `LangSmithDeprecationWarning`: `client.list_runs()` is deprecated and scheduled for removal after January 31, 2027. Migrate the observability query to `client.runs.query()` before that removal. This warning did not fail tests. `makemigrations --check --dry-run` and `git diff --check` also passed.

### Customer-facing demonstration

1. Open the public homepage and expand **Questions? Chat with us**.
2. Ask: "Do you have providers who speak Spanish?" Confirm that the answer reflects active public directory listings.
3. Ask a question answerable from a published patient resource and verify the response against that page.
4. Ask a medical-advice or emergency question and confirm it follows the deterministic safety response instead of the Gemini RAG path.
5. Open **Insurance we accept** or a public patient resource and request a summary PDF. Repeat the request; the second request should reuse the cached summary. An AI engineer can inspect hit/miss and invalidation metrics in the AI Operations dashboard.

### Employee-facing demonstration

1. Sign in with a seeded front-office or doctor account listed in `USER-GUIDE.md`.
2. Open **Employee assistant** and ask a policy question, such as the cancellation notice. Check the returned policy source link.
3. Ask a general question about one medicine, such as common side effects of metformin. Check the trusted citations and confirm no patient details were entered.
4. Request a response draft and confirm that it is returned for staff review rather than sent automatically.
5. From a front-office account, open **Printable patient documents**, choose the New Patient Policy or Notice of Privacy Practices, and download the PDF. Verify the effective date and compare its content with the current public page.
6. From a doctor account, open **Document generator**. Test a manually completed PDF using synthetic values. The AI wording button makes a live Gemini request and should only be tested with the configured, approved service; the entered patient name and dates are not sent to Gemini.

### Observability demonstration

Sign in as an AI engineer and open **AI Operations**. Review recent operation metadata, public summary-cache metrics, and the monthly report. To display live LangSmith runs and spans, configure `LANGSMITH_API_KEY`; `LANGSMITH_PROJECT` is optional and defaults to `alderwick-health`. Without that key, the dashboard clearly reports that live LangSmith data is unavailable.

For a live Gemini demonstration, configure `GEMINI_API_KEY` in the local environment or secret manager. Never commit API keys. Automated test success does not by itself prove that external Gemini or LangSmith services are reachable.

## AI tools used to build and run the project

Development-time tools are separate from the services used by the running application:

- **GitHub Copilot SDK in VS Code (coding assistant):** used in this implementation workflow to inspect the repository, implement/refine code, write tests and documentation, and interpret validation results. Copilot is not called by the deployed Alderwick application.
- **Pylance in VS Code:** used for Python diagnostics, import/type facts, and call-signature compatibility checks. It is code intelligence/static analysis, not a generative coding assistant.
- **Google Gemini through Google's `google-genai` Python SDK:** the application's generative model integration, not the coding assistant. Calls use the shared wrapper in `clinic/gemini.py`, which centralizes configuration, limits, operation logging, and optional LangSmith tracing.
- **Gemini Google Search grounding:** used for narrow public specialty explanations, general medicine lookup, and patient health-topic information. Search-backed citations are filtered before being displayed.
- **LangSmith:** optional tracing and aggregate observability for supported application runs. It is an external monitoring service, not a model and not required for local application-operation logging.
- **Django's test runner and mocks:** used to exercise the application workflows reproducibly without calling paid external model services during automated tests.

No API keys belong in source control. Runtime keys are configured through local environment variables or deployment secrets. This records the coding-assistant and development-tool usage for the implementation documented here; any separate tools used by other project contributors should be disclosed by those contributors.

## Implementation references

- Customer RAG and deterministic routing: [chatbot/engine.py](./chatbot/engine.py) and [chatbot/views.py](./chatbot/views.py)
- Customer provider search and summaries: [chatbot/concierge.py](./chatbot/concierge.py) and [public/ai_summaries.py](./public/ai_summaries.py)
- Patient health-topic lookup: [portal/health_lookup.py](./portal/health_lookup.py) and [portal/views.py](./portal/views.py)
- Clinician documents: [clinician/documents.py](./clinician/documents.py), [clinician/forms.py](./clinician/forms.py), and [clinician/views.py](./clinician/views.py)
- Employee assistant and policy workflow: [clinic/staff_assistant.py](./clinic/staff_assistant.py)
- Function-calling medicine agent and Gemini wrapper: [clinic/medicine_lookup.py](./clinic/medicine_lookup.py) and [clinic/gemini.py](./clinic/gemini.py)
- Dashboard, analytics, and PDF reporting: [aiops/views.py](./aiops/views.py) and [aiops/reporting.py](./aiops/reporting.py)
- Front-office printable policy copies: [frontdesk/views.py](./frontdesk/views.py), [frontdesk/policies.py](./frontdesk/policies.py), and [frontdesk/templates/frontdesk/patient_documents.html](./frontdesk/templates/frontdesk/patient_documents.html)
- Regression tests: [chatbot/tests.py](./chatbot/tests.py), [clinic/tests/test_staff_assistant.py](./clinic/tests/test_staff_assistant.py), [clinic/tests/test_medicine_lookup.py](./clinic/tests/test_medicine_lookup.py), [frontdesk/tests.py](./frontdesk/tests.py), [clinician/tests.py](./clinician/tests.py), [portal/tests.py](./portal/tests.py), and [public/tests.py](./public/tests.py)
