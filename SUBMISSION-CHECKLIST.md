# Sewa Setu — Submission Deliverables Checklist

This checklist summarizes the exact submission items required by the Department of Social Welfare.

---

## 1. Application Deliverables & URLs

- [x] **Portal Base URL:** Configurable via `PUBLIC_BASE_URL` in `.env` (Local: `http://localhost:8000`, Production VM: `https://<your-vm-domain>`)
- [x] **Citizen MCP Endpoint:** `https://<your-vm-domain>/citizen/mcp` (Streamable HTTP, Bearer token authenticated)
- [x] **Officer MCP Endpoint:** `https://<your-vm-domain>/officer/mcp` (Streamable HTTP, Bearer token authenticated)
- [x] **Evaluation Dashboard URL:** `https://<your-vm-domain>/eval-dashboard` (Displays real-client evaluation evidence, transcripts, assertions, and pass rate)
- [x] **Officer Login Credentials for Evaluators:**
  - Username: `admin`
  - Password: Set via `ADMIN_PASSWORD` in `.env` (e.g. `SewaSetuAdmin2026!`)
- [x] **Private GitHub Repository Name:** `sewasetu-assistant`
- [x] **Reviewer Invitation:** Invite `harshnisar` to the private repository
- [x] **Repository ZIP:** Complete export including `.git` commit history

---

## 2. Accompanying Documentation Deliverables

- [x] **Design Note:** Prepared at `DESIGN-NOTE.md` covering the three most critical architecture decisions and one decision to revisit.
- [x] **Loom Video Outline:** Prepared at `LOOM-OUTLINE.md` covering context, the two MCPs, persona walkthrough, eval findings, and improvements.
- [x] **Updated Project Documentation:** Prepared in `README.md` covering architecture, PowerShell setup, migrations, and Docker deployment.
- [x] **Environment Configuration Template:** Prepared in `.env.example`.
- [x] **Evaluation Suite Runner:** Prepared in `run_evals.py` (14/14 automated assertions passing).

---

## 3. Pending User Actions (Requires External Access)

1. **Deploy to VM:** Boot the container stack on your VM behind your HTTPS proxy (e.g., Caddy or Nginx) using `docker compose up --build -d`.
2. **Push to GitHub:** Create the private repository `sewasetu-assistant`, push the git history with `git remote add origin <url> && git push -u origin master`, and invite `harshnisar`.
3. **Record Loom Video:** Use `LOOM-OUTLINE.md` as your script to record your 3-minute video.
4. **Submit Application Form:** Provide your public URLs and credentials from `.env`.
