"""Orchestrates all six stages. One queue, one lead at a time, never crashes on a bad lead."""
import time
from queue import Queue

from .enrichment import enrich
from .ingestion import IdempotencyStore, normalize
from .privacy import redact
from .reliability import RetryExhausted, with_retries
from .routing import Router, check_sla
from .scoring import classify, llm_intent, mock_intent, rule_score
from .validation import validate


class LeadPipeline:
    def __init__(self, cfg, crm, slack, email, enricher, logger, dlq, store=None, live_sla=False, use_llm=False):
        self.cfg, self.crm, self.slack, self.email = cfg, crm, slack, email
        self.enricher, self.log, self.dlq = enricher, logger, dlq
        self.store = store
        self.live_sla = live_sla
        self.use_llm = use_llm
        self.idem = IdempotencyStore(store=store)
        self.router = Router(cfg["routing"], store=store)

    def run(self, raw_leads):
        q = Queue()
        for r in raw_leads:
            q.put(r)
        results = []
        while not q.empty():
            results.append(self.process(q.get()))
        return results

    def process(self, raw, skip_idempotency=False):
        t0 = time.perf_counter()
        lead = normalize(raw)
        lid = lead["lead_id"]
        rec = {
            "lead_id": lid,
            "source": lead["source"],
            "status": None,
            "enrichment": "-",
            "score": None,
            "tier": None,
            "owner": None,
            "crm_id": None,
            "slack": "-",
            "email": "-",
            "review_flag": False,
            "sla": "-",
            "retries": 0,
            "note": "",
        }
        breakdown = None
        intent = None
        enr_data = None
        sla_deadline_ts = None

        def done(status, note=""):
            rec["status"], rec["note"] = status, note
            rec["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            self.log.log(lid, "final", status, note=note)
            if self.store is not None:
                self.store.save_lead_result(
                    rec,
                    lead=lead,
                    breakdown=breakdown,
                    intent=intent,
                    enrichment_data=enr_data,
                    raw=raw,
                    sla_deadline_ts=sla_deadline_ts,
                )
            return rec

        sc = self.cfg["scoring"]
        self.log.log(lid, "ingest", "ok", source=lead["source"], key=lead["idempotency_key"])

        # Stage 1: idempotency
        if not skip_idempotency and not self.idem.check_and_add(lead["idempotency_key"], lead_id=lid):
            return done("duplicate_skipped", "same idempotency key (retry / double submit)")

        # Stage 2: validation + enrichment
        errors, warnings = validate(lead, sc["free_email_domains"])
        self.log.log(lid, "validate", "error" if errors else "ok", errors=errors, warnings=warnings)
        if errors:
            return done("rejected_invalid", ",".join(errors))
        enr = enrich(lead, self.enricher, self.cfg["retry"], self.log)
        enr_data = enr["data"]
        rec["enrichment"], rec["retries"] = enr["status"], enr["retries"]

        # Stage 3: scoring
        score, breakdown, spam = rule_score(lead, enr_data, sc)
        rec["score"] = score
        if spam:
            return done("rejected_spam", "spam terms detected")
        existing = self.crm.find_by_email(lead["email"])
        if existing:
            prev_score = existing.get("score", 0)
            if prev_score > score:
                breakdown["crm_existing_floor"] = prev_score - score
                score = prev_score
            rec["score"] = score
        tier = rec["tier"] = classify(score, lead, sc)
        redacted_msg = redact(lead.get("message"))  # PII removed before any AI call
        intent = llm_intent(redacted_msg, sc) if self.use_llm else mock_intent(redacted_msg, sc)
        intent = {**intent, "redacted_text": redacted_msg}
        rec["review_flag"] = intent["confidence"] < sc["review_confidence_below"]
        self.log.log(lid, "scoring", "ok", score=score, tier=tier, breakdown=breakdown, intent=intent)

        # Stage 4: routing + SLA
        if existing and existing.get("owner"):
            owner, why = existing["owner"], "existing_owner"
        else:
            owner, why = self.router.assign(lead, tier)
        rec["owner"] = owner
        self.log.log(lid, "routing", "ok", owner=owner, reason=why)

        # Stage 5: CRM upsert (retried) -> Slack -> email
        def on_retry(attempt, delay, err):
            self.log.log(lid, "crm", "retry", attempt=attempt, wait_s=delay, error=str(err))

        try:
            (crm_id, created), _ = with_retries(
                lambda: self.crm.upsert(lead, owner, score, tier),
                on_retry=on_retry,
                retry_on=(ConnectionError,),
                **self.cfg["retry"],
            )
        except RetryExhausted as e:
            if not existing and owner in self.router.load:
                self.router.release(owner)
            self.dlq.add(lid, "crm_upsert", e, {k: lead[k] for k in ("email", "company", "source")}, raw=raw)
            rec["owner"] = None
            return done("dead_letter", "CRM failed after retries; moved to dead-letter queue")
        rec["crm_id"] = crm_id

        if owner != self.cfg["routing"]["manager"]:
            if self.live_sla and not lead["has_sim_claim"]:
                limit = self.cfg["sla"][tier]
                rec["sla"] = "pending"
                sla_deadline_ts = time.time() + (limit * 60)
                self.log.log(lid, "sla", "started", limit_min=limit, deadline_ts=sla_deadline_ts)
            else:
                rec["sla"], limit = check_sla(tier, lead["sim_claim_minutes"], self.cfg["sla"])
                if rec["sla"] == "escalated":
                    self.log.log(lid, "sla", "escalated", limit_min=limit, escalated_to=self.cfg["routing"]["manager"])

        flags = (["HUMAN REVIEW"] if rec["review_flag"] else []) + (["SLA ESCALATED"] if rec["sla"] == "escalated" else [])
        if tier == "enterprise" or flags:
            rec["slack"] = self.slack.alert(lead, tier, score, owner, flags)
        rec["email"] = self.email.draft(lead, tier, owner)
        self.log.log(lid, "outreach", "ok", slack=rec["slack"], email=rec["email"])
        return done("processed" if created else "updated_existing", ";".join(warnings))
