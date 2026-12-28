# Automated Client Onboarding & Lead Router

A production-ready **speed-to-lead & automated client onboarding system** built for agencies and B2B service firms.
Captures leads from web forms, webhooks, inbound emails, and calendar bookings; blocks duplicates; validates and enriches company data; scores and classifies leads (Enterprise / Mid-Market / Nurture); assigns owners with live SLA timers and escalation; syncs to CRM; alerts Slack with interactive **Claim** buttons; and drafts or sends tailored follow-up emails.

---

## 1. Quick Start (Live Web Console & Demo)

Install dependencies (already satisfied if FastAPI & Uvicorn are installed):
```bash
pip install -r requirements.txt
```

Start the live server and interactive demo console:
```bash
python src/leadrouter/server.py
```
Then open **http://127.0.0.1:8000** in your browser.
- Click **Run 20-Lead Demo** to replay all 20 fixture scenarios and view the Proof Table, Slack feed, Email drafts, Human Review queue, Dead-Letter Queue, and Monthly ROI Report.
- Use the **Live Lead Intake Simulator** or one-click simulation buttons (`VIP Booking`, `Duplicate Test`, `Enrichment Timeout`, `CRM Failure -> DLQ`, `Ambiguous -> Review`) when recording your 90-second demo video.

## 2. Run CLI Demo & Automated Tests

```bash
python demo/run_demo.py                   # runs 20 fixture leads, checks answer key, writes demo/output/
python -m unittest discover -s tests -v   # runs unit + end-to-end + API integration tests
```

## 3. Connect Real Client Tools (Zero-Code Config)

Copy `.env.example` to `.env` and fill in only the integrations the client uses:
- **Inbound Webhooks:** Point Webflow, Typeform, Tally, Calendly, Cal.com, or Zapier to:
  - `POST /webhooks/form`
  - `POST /webhooks/booking`
  - `POST /webhooks/email`
  - `POST /webhooks/webhook`
- **CRM:** Set `CRM_PROVIDER=hubspot` + `HUBSPOT_ACCESS_TOKEN=...` (or `CRM_PROVIDER=webhook` + `CRM_WEBHOOK_URL=...`).
- **Slack:** Set `SLACK_WEBHOOK_URL=...` (and point Slack Interactivity URL to `/webhooks/slack/actions` for live Claim buttons).
- **Email:** Set `EMAIL_PROVIDER=resend` or `smtp` and `EMAIL_MODE=draft` (or `send` once client approves templates).
- **AI Intent Pass (Optional):** Set `LLM_API_KEY=...` (`openai` or `gemini`). Personal data (emails, phones, URL tokens) is automatically redacted before any LLM call.
- **Rules & Templates:** Edit `config/*.json` and `config/email-templates/*.txt` (or use Tab 5 in the web UI).

## 4. Architecture & Documentation (`docs/`)

- [Walkthrough Video (~1 min)](https://youtu.be/-O68dprZqyY)
- [docs/architecture.md](docs/architecture.md) — 6-stage pipeline overview and module layout
- [docs/scoring-rules.md](docs/scoring-rules.md) — Deterministic 0–100 scoring and tiering rules
- [docs/routing-rules.md](docs/routing-rules.md) — Territory, capacity, weighted load, and SLA rules
- [docs/client-onboarding-playbook.md](docs/client-onboarding-playbook.md) — End-to-end deployment SOP & privacy checklist
