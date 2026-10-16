# Sewa Setu — Old Age Pension Portal & MCP Servers

Department of Social Welfare, Government of Purvanchal.

Sewa Setu provides old-age pension benefits to eligible senior citizens aged 60 and above across Purvanchal. This repository contains the complete portal, OAuth 2.1 authorization server, simulated telecom SMS gateway, automated deemed-approval scheduler, and two official Model Context Protocol (MCP) servers over streamable HTTP for citizen assistants and block officers.

---

## 1. Architecture & Service Responsibilities

```
                      +---------------------------------------+
                      |         HTTPS Reverse Proxy           |
                      |          (Caddy / Nginx)              |
                      +-------------------+-------------------+
                                          |
                      +-------------------+-------------------+
                      |   ASGI Application (asgi:application) |
                      |   Uvicorn Server on Port 8000         |
                      +---------+-------------------+---------+
                                |                   |
        +-----------------------+--+             +--+------------------------+
        |  Flask Web Portal        |             |  FastMCP Servers (Streamable HTTP)
        |  Routes:                 |             |  /citizen/mcp  (Citizen Assistant)
        |  - /                     |             |  /officer/mcp  (Officer Assistant)
        |  - /apply & /verify      |             +---------------------------+
        |  - /status               |                           |
        |  - /admin                |                           |
        |  - /eval-dashboard       |                           |
        |  - /oauth/*              |                           |
        +---------------+----------+                           |
                        |                                      |
                        +------------------+-------------------+
                                           |
                               +-----------v------------+
                               | Shared Application     |
                               | Services (services.py) |
                               +-----------+------------+
                                           |
             +-----------------------------+-----------------------------+
             |                                                           |
+------------v------------+                                 +------------v------------+
|  PostgreSQL Database    |                                 |  Simulated SMS Gateway  |
|  - applications (100k)  |                                 |  smsgw (Port 8025)      |
|  - citizen_drafts       |                                 |  - /api/send            |
|  - uploaded_documents   |                                 |  - /__gateway/ console  |
|  - idempotency_keys     |                                 +-------------------------+
|  - oauth_* tables       |
+-------------------------+
```

### Core Components
1. **Flask Web Portal & OAuth 2.1 Authorization Server (`app/app.py`, `app/oauth.py`)**:
   - Web application for citizens (apply, track status, download acknowledgment receipts).
   - Departmental administrator console for block officers.
   - Evaluation dashboard at `/eval-dashboard`.
   - RFC 8414 OAuth 2.1 Authorization Server with PKCE S256, DCR (RFC 7591), Client ID Metadata Documents, refresh-token rotation within absolute sessions (2 hours citizen, 8 hours officer), and RFC 8707 resource indicators.

2. **Citizen MCP Server (`app/citizen_mcp_server.py`)**:
   - Streamable HTTP endpoint at `/citizen/mcp`.
   - Exposes citizen tools: `get_scheme_requirements`, `get_my_applications`, `save_application_draft`, `prepare_document_upload`, `attach_application_document`, `preview_application`, `submit_application`, `get_application_acknowledgment`, and `withdraw_application`.
   - Derives mobile identity from cryptographically verified Bearer JWT subject (`citizen:<mobile>`).
   - Small models with limited turns can collect multiple fields in single calls and inspect structured validation errors.

3. **Officer MCP Server (`app/officer_mcp_server.py`)**:
   - Streamable HTTP endpoint at `/officer/mcp`.
   - Exposes block officer tools: `list_applications`, `get_application`, `get_application_audit`, `decide_application`, and `get_dashboard_summary`.
   - Derives officer identity from verified token subject (`officer:<username>`).

4. **Shared Application Services (`app/services.py`)**:
   - Single source of truth for scheme eligibility rules (minimum age 60, valid administrative blocks, deadline, bank account/IFSC formats, document checks).
   - Atomic database transactions and audit logging.
   - Partial unique indexes ensuring one active application per mobile.

5. **Scheduler (`app/scripts/deemed_approval.py`)**:
   - Daily cron job enforcing the 15-day statutory SLA under the Purvanchal Right to Public Services Act.
   - Atomically updates overdue pending cases to `DEEMED_APPROVED` and logs audit records.

---

## 2. Local Setup & Execution

### Prerequisites
- Python 3.11+
- PostgreSQL or SQLite (for local isolated evaluation)
- Docker & Docker Compose (optional for local containerized deployment)

### Local Windows PowerShell Execution

1. Clone or extract the repository:
   ```powershell
   cd C:\Users\saivi\Downloads\sewasetu-ai-handout\sewasetu-ai-handout
   ```

2. Copy configuration:
   ```powershell
   Copy-Item .env.example .env
   ```

3. Install dependencies:
   ```powershell
   pip install -r app/requirements.txt
   ```

4. Run the automated evaluation suite:
   ```powershell
   python run_evals.py
   ```

5. Run the web portal & MCP servers locally:
   ```powershell
   python -m uvicorn asgi:application --app-dir app --host 127.0.0.1 --port 8000
   ```

---

## 3. Environment Configuration

| Variable | Description | Default / Example |
|---|---|---|
| `PUBLIC_BASE_URL` | Public HTTPS URL where users & MCP clients reach the portal | `https://sewasetu.example.in` |
| `CITIZEN_MCP_RESOURCE` | Canonical resource audience for citizen MCP tokens | `https://sewasetu.example.in/citizen/mcp` |
| `OFFICER_MCP_RESOURCE` | Canonical resource audience for officer MCP tokens | `https://sewasetu.example.in/officer/mcp` |
| `SECRET_KEY` | Flask session cookie encryption secret | 32-byte hex string |
| `ADMIN_USERNAME` | Officer departmental login username | `admin` |
| `ADMIN_PASSWORD` | Officer departmental login password | Strong password |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | PostgreSQL connection parameters | `db`, `5432`, `sewasetu`, `sewasetu` |
| `ALLOW_LOCAL_CLIENTS` | Set to 1 in dev to permit loopback OAuth metadata | `0` (production) |

---

## 4. Migrations & Database Upgrades

Database changes are managed via versioned SQL migrations in `app/migrations/`.
- `001_constraints_and_tables.sql`:
  - Adds partial unique index `idx_active_app_mobile` on `applications(mobile)` for `('PENDING', 'APPROVED', 'DEEMED_APPROVED')`.
  - Adds unique index on `application_no`.
  - Creates `citizen_drafts` table for persistent draft state.
  - Creates `uploaded_documents` table for secure document storage and ownership.
  - Creates `idempotency_keys` table for replay protection.

To run migrations against an existing database volume:
```powershell
python app/migrate.py
```
In Docker Compose, `app/migrate.py` executes automatically before starting the server.

---

## 5. Connecting MCP Clients (Claude Code, etc.)

Both MCP servers use the official Python MCP SDK over streamable HTTP.

### Citizen MCP
- **Endpoint URL**: `https://<your-domain>/citizen/mcp`
- **Authentication**: Bearer token issued by portal OAuth server with:
  - Audience: `https://<your-domain>/citizen/mcp`
  - Role: `citizen`
  - Scope: `citizen`
  - Subject: `citizen:<10-digit-mobile>`

### Officer MCP
- **Endpoint URL**: `https://<your-domain>/officer/mcp`
- **Authentication**: Bearer token issued by portal OAuth server or admin program token with:
  - Audience: `https://<your-domain>/officer/mcp`
  - Role: `officer`
  - Scope: `officer`
  - Subject: `officer:<username>`

---

## 6. Running Evaluations

The evaluation suite executes 14 realistic citizen and officer personas through an isolated real streamable HTTP client and validates database assertions:
```powershell
python run_evals.py
```
Results and full conversation transcripts are written to `app/eval_results.json` and rendered interactively at:
`http://localhost:8000/eval-dashboard` (or `https://<your-domain>/eval-dashboard`).

---

## 7. VM Production Deployment with HTTPS Proxy

### 1. Configure VM Environment
On your Linux VM:
```bash
git clone <your-repo> sewasetu-assistant
cd sewasetu-assistant
cp .env.example .env
nano .env # Set PUBLIC_BASE_URL=https://<your-domain>, strong passwords
```

### 2. Reverse Proxy (Caddy Example)
Place Caddy or Nginx in front to handle TLS:
```caddy
sewasetu.example.in {
    reverse_proxy localhost:8000 {
        # Preserve streamable HTTP buffering
        flush_interval -1
    }
}
```

### 3. Launch Services
```bash
docker compose up --build -d
```
All containers start with healthchecks:
- `db` runs PostgreSQL with persistent volume `pgdata`.
- `app` runs migrations, boots uvicorn ASGI on port 8000.
- `scheduler` runs nightly deemed-approval cron.
- `smsgw` runs internal simulated SMS gateway.
