# Client Onboarding & Delivery Playbook (SOP)

Follow these 7 steps from signed Pilot/Standard contract to recurring monthly retainer.

---

## 1. Discovery (30-Minute Kickoff)
Collect and document:
- **Lead Sources:** Website forms (Webflow/Typeform/Tally/WordPress), booking links (Calendly/Cal.com), inbound email aliases.
- **CRM & Channel:** HubSpot / Pipedrive / Zoho / Webhook + target Slack channel (`#new-leads`).
- **Sales Team & Rules:** Owner names, territories/regions, max open capacity, senior-only rules for Enterprise, and manager overflow name.
- **SLA & Templates:** Target claim window per tier (e.g., 5m / 15m / 60m) and approved follow-up email tone.

## 2. Configuration (No Code Changes Needed)
1. Update `config/routing-config.json` with their team, territories, weights, and capacity.
2. Update `config/scoring-config.json` with their target industries, VIP domains, and tier cutoffs.
3. Update `config/sla-config.json` and `config/email-templates/{enterprise,mid_market,nurture}.txt`.

## 3. Connection & Secrets
1. Copy `.env.example` to `.env` on the deployment host (Render, Railway, Fly.io, or client VPS).
2. Set `CRM_PROVIDER`, `HUBSPOT_ACCESS_TOKEN` (or `CRM_WEBHOOK_URL`), `SLACK_WEBHOOK_URL`, `EMAIL_PROVIDER`, and optional `LLM_API_KEY`.
3. Keep `EMAIL_MODE=draft` during initial rollout so the sales team reviews replies before enabling `EMAIL_MODE=send`.

## 4. Pre-Launch Test Run
Run 5–10 realistic client sample leads through `/api/leads/ingest` or the UI:
- Verify CRM deduplication (submit the same lead twice and confirm 1 CRM record + `duplicate_skipped`).
- Verify Slack alert & Claim button functionality.
- Verify PII redaction if `LLM_API_KEY` is enabled.

## 5. Phased Go-Live
- Connect **one lead source first** (their main website contact form) and monitor for 48 hours.
- Once verified clean, connect secondary sources (booking calendar, inbound email).

## 6. Monitoring & Dead-Letter Queue Routine
- Check `/api/dashboard` (or `logs/run.jsonl`) daily during Week 1.
- If any lead lands in the Dead-Letter Queue due to a transient CRM outage or expired API token, fix the credential and click **Retry & Recover Lead** so zero leads are lost.

## 7. Monthly Retainer Report & Upsell
- At the end of each month, open **Tab 4: Client ROI & Monthly Report**, enter the client's average deal value, and export the Markdown report.
- Review speed-to-lead, SLA compliance %, and duplicates prevented with the client to prove ongoing ROI and justify the monthly retainer.

---

## Privacy, Safety & Compliance Checklist
- [ ] Collect only fields required for lead routing and outreach.
- [ ] Confirm PII redaction (`privacy.redact`) is active before any external LLM call.
- [ ] Confirm client has lawful consent / legitimate interest notice on their web form for automated follow-ups (GDPR/CCPA/CAN-SPAM).
- [ ] Never commit `.env` or real client API keys to Git.
