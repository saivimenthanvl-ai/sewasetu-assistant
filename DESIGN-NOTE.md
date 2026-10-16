# Sewa Setu — Architecture & Design Decisions Note

**Author:** Bharat Digital Fellow  
**Department:** Social Welfare Department, Government of Purvanchal  
**System:** Sewa Setu Old Age Pension Portal & MCP Agent Network  

---

## 1. Context & Objective
The Director’s mandate is clear: while AI assistants can book travel and check weather, they fail elderly rural citizens trying to claim what the law guarantees. A 70-year-old widow at a kiosk or with her grandchild needs an AI assistant that reliably navigates scheme rules without hallucinating, leaking private data, or skipping mandatory checks. Concurrently, block officers require queue visibility and transparent decision records.

---

## 2. Three Critical Architecture Decisions

### Decision 1: Shared Application Services Layer as Single Source of Truth
- **Decision:** Extract all statutory validations, database queries, draft management, and audit writes into `app/services.py`, consumed identically by the Flask browser portal, the Citizen MCP server, and the Officer MCP server.
- **Why it matters:** Web routes and AI assistants are merely two transport channels into the same governmental system of record. If an eligibility rule (e.g. age 60+, valid block list, IFSC format, age-proof document requirement) were implemented only in the form or only in the assistant, a discrepancy would emerge where agents grant pensions that counters reject. Shared services eliminate discrepancies and prevent UI-scraping or recursive HTTP calls.

### Decision 2: Asymmetric Protocol Architecture with Cryptographic Identity Derivation
- **Decision:** Deploy two separate, dedicated FastMCP servers over streamable HTTP (`/citizen/mcp` and `/officer/mcp`) on distinct canonical resource audiences, deriving the caller’s identity strictly from cryptographically verified RS256 JWT claims (`citizen:<mobile>` and `officer:<username>`).
- **Why it matters:** Citizen assistants must never see officer review or decision tools. Furthermore, citizen endpoints must never trust a caller-supplied mobile number in a tool argument; doing so would allow any caller to inspect or modify another citizen's pension record. Deriving identity from verified OAuth tokens enforces strict data isolation at the protocol boundary.

### Decision 3: Declarative Draft Versioning & Server-Side Declaration Enforcement
- **Decision:** Separate the multi-field draft accumulation (`save_application_draft`, `prepare_document_upload`) from formal submission, coupling submission (`submit_application`) to explicit declaration acceptance and a matching `reviewed_draft_version`.
- **Why it matters:** Small LLMs (like Claude Code on small models) have limited turn budgets and cannot call tools field-by-field. Allowing batch field updates accelerates completion. However, legal liability requires explicit declaration acceptance against the *exact* previewed data. If an assistant changes any field after previewing, the version increments and submission is rejected until the applicant reviews and agrees afresh.

---

## 3. One Decision to Revisit with More Time

### Revisit: Stateful Revocation Handling for Issued Short-Lived Access JWTs
- **Current Architecture:** When an applicant or officer clicks "Revoke Grant" or signs out, the OAuth refresh token is immediately marked `revoked_at` in the database, preventing future token refreshes. However, already-issued access JWTs remain cryptographically valid until their short TTL expires (20 minutes for citizens, 30 minutes for officers).
- **What to improve:** While short TTLs mitigate window risk on shared kiosk devices, in high-security public administration, immediate termination of active sessions is preferable. With more time, we would introduce a distributed, in-memory low-latency token blacklist (e.g. Redis bloom filter or indexed `revoked_tokens` table checked via connection pooling) so that a revocation on the portal terminates in-flight MCP calls instantly.
