# Build briefs (hand one slice at a time to your AI builder)

**Slice 1 - Intake:** accept form/webhook/email/booking payloads, map field aliases to one schema, create an idempotency key, queue jobs. Done when the same lead twice yields one job.
**Slice 2 - Validation/enrichment:** email/domain/phone checks, CRM duplicate check, company lookup with retries + timeout fallback. Done when slow enrichment never blocks a lead.
**Slice 3 - Scoring:** rules score with visible breakdown, tiers, optional AI intent pass on redacted text, low-confidence flag. Done when every fixture matches the answer key.
**Slice 4 - Routing/SLA:** territory + capacity + weighted routing, manager overflow, SLA timer with escalation.
**Slice 5 - CRM/Slack/email:** upsert with source provenance, Slack alert with Claim button, per-tier email drafts, dead-letter queue on permanent failure.
**Always:** structured logs, no crashes on bad input, PII removed before AI calls.
