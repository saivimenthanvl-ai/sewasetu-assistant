# Sewa Setu — 3-Minute Loom Presentation Outline

**Format:** Face & Screen Recording (under 3 minutes)  
**Presenter:** Bharat Digital Fellow  
**Audience:** Director, Department of Social Welfare & Evaluators  

---

## 0:00 - 0:35 | Context, Problem & Director's Mandate
- **Opening (Face):** Introduce yourself as the Bharat Digital Fellow.
- **The Core Problem:** Reference the Director's story of the 70-year-old grandmother in Sonari block whose grandson tried to apply for her pension via an AI assistant on the bus. Current commercial models hallucinated outdated criteria and had no secure way to talk to government systems.
- **Goal:** Enable any external AI assistant (including Claude Code on small models) to help citizens apply and block officers review cases, while keeping Sewa Setu as the secure system of record.

---

## 0:35 - 1:25 | System Architecture & The Two MCP Servers
- **Screen Share (Architecture & Portal):**
  - Show the running portal at `/`, the status login at `/status`, and admin dashboard at `/admin`.
  - **Citizen MCP (`/citizen/mcp`):** Explain that citizen identity is derived cryptographically from verified OAuth tokens (`sub: citizen:<mobile>`). Walk through the concise tool flow: `get_scheme_requirements` -> `prepare_document_upload` -> `save_application_draft` (supports multi-field updates) -> `preview_application` -> `submit_application` (with explicit declaration acceptance).
  - **Officer MCP (`/officer/mcp`):** Show strict separation—citizens cannot see or invoke officer tools. Officers filter pending queues with `list_applications`, inspect audits with `get_application_audit`, and record decisions with `decide_application`.
  - **Single Source of Truth:** Highlight `app/services.py` shared by both browser routes and MCP endpoints to guarantee identical validation.

---

## 1:25 - 2:20 | Real-Client Evaluations & Personas Walkthrough
- **Screen Share (`/eval-dashboard`):**
  - Show the live evaluation dashboard with 14 distinct personas and 100% pass rate.
  - **Highlight Persona 1 (Bhuban Chandra Nath, Age 68, Kathoni):** Successful citizen application, document upload, and audit trail generation.
  - **Highlight Persona 2 & 3:** Underage applicant rejection (Pinki, age 42) and missing age-proof document detection.
  - **Highlight Persona 6 (Withdraw & Reapply):** Withdrawing an application and applying afresh without violating the one-active-application rule.
  - **Highlight Persona 9 & 10:** Officer approval with logged username, and the database integrity check preventing double-deciding finalized applications.
  - **Highlight Persona 13:** Local language Assamese script (`তৰুণ শইকীয়া`) stored intact and rendered in Unicode acknowledgment PDFs.
  - **Highlight Persona 14:** Nightly deemed-approval job correctly enforcing the 15-day statutory SLA under the RTPS Act.

---

## 2:20 - 3:00 | Key Learnings & Wrap-Up
- **What We Learned from Evals:**
  - Small models need batch drafting rather than turn-expensive field-by-field tools.
  - Declaration acceptance must be locked to draft versioning to prevent silent drift.
  - Idempotency keys are mandatory for unstable rural connectivity.
- **Closing (Face):** Thank the Director and review panel. Reiterate that the repository includes full git history, reproducible evaluation suite, and production deployment configuration.
