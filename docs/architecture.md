# Architecture

```
 form / webhook / email / booking
              |
   [1 ingestion]  normalize -> idempotency key -> queue
              |
   [2 validation + enrichment]  syntax checks, CRM dedup, firmographics (timeout + fallback)
              |
   [3 scoring]  0-100 rules + AI intent pass (PII redacted) -> tier + review flag
              |
   [4 routing]  territory, capacity, weighted balance, manager overflow, SLA timer
              |
   [5 outreach]  CRM upsert (retried) -> Slack alert w/ Claim -> email draft
              |
   [6 governance]  structured logs, metrics, retries, dead-letter queue
```

| Folder | Purpose |
|---|---|
| `src/leadrouter/` | One module per stage + `pipeline.py` (orchestration) and `app.py` (wiring/outputs) |
| `config/` | Scoring, routing, SLA, retry settings and email templates |
| `demo/` | Fixtures (20 leads, fake agency, CRM seed), answer key, runner, outputs |
| `tests/` | Unit + end-to-end checks against the answer key |
| `sales/` | Video script, one-pager, outreach, prospect list, contract template |
| `docs/` | Architecture, rules, build briefs |
