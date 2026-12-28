"""FastAPI web server, webhook receiver, live SLA watchdog, and demo/operations console API."""
from contextlib import asynccontextmanager
import csv
import io
import json
import os
from pathlib import Path
import random
import socket
import sys
import threading
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

ROOT_DEFAULT = str(Path(__file__).resolve().parents[2])
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT_DEFAULT, ".env"))
except Exception:
    pass

from leadrouter.app import build, load_config, save_config
from leadrouter.enrichment import MockEnrichmentService
from leadrouter.integrations.crm import MockCRM
from leadrouter.integrations.email import MockEmail
from leadrouter.integrations.slack import MockSlack
from leadrouter.pipeline import LeadPipeline
from leadrouter.reliability import DeadLetterQueue
from leadrouter.reporting import build_monthly_report
from leadrouter.storage import LeadStore


class ServiceRuntime:
    """Holds thread-safe pipeline, SQLite store, config, and SLA watchdog."""

    def __init__(self, root=ROOT_DEFAULT, db_path=None, out_dir=None, live=True):
        self.root = root
        self.out_dir = out_dir or os.path.join(root, "data", "runtime")
        os.makedirs(self.out_dir, exist_ok=True)
        self.db_path = db_path or os.getenv("LEADROUTER_DB") or os.path.join(root, "data", "leadrouter.db")
        self.live = live
        self.lock = threading.RLock()
        self.store = LeadStore(self.db_path)
        self._init_pipeline(live=live)

    def _init_pipeline(self, live=None):
        if live is not None:
            self.live = live
        self.pipe, self.crm, self.slack, self.dlq, self.logger = build(
            self.root, self.out_dir, store=self.store, live=self.live
        )

    def seed_crm_if_empty(self):
        with self.lock:
            if not self.store.list_crm_records():
                with open(os.path.join(self.root, "demo/fixtures/crm-seed.json"), encoding="utf-8") as f:
                    for s in json.load(f):
                        MockCRM(store=self.store)._create(s["email"], s)

    def mode_info(self):
        return {
            "crm": type(self.crm).__name__,
            "slack": type(self.slack).__name__,
            "email": type(self.pipe.email).__name__,
            "enrichment": type(self.pipe.enricher).__name__,
            "llm_enabled": bool(os.getenv("LLM_API_KEY", "").strip()),
        }

    def ingest(self, raw):
        with self.lock:
            return self.pipe.process(raw)

    def check_expired_slas(self):
        with self.lock:
            expired = self.store.find_expired_unclaimed_leads()
            if not expired:
                return []
            manager = self.pipe.cfg["routing"]["manager"]
            sla_cfg = self.pipe.cfg["sla"]
            escalated = []
            for lead in expired:
                tier = lead.get("tier") or "nurture"
                limit_min = sla_cfg.get(tier, 5)
                self.store.mark_sla_escalated(lead["lead_id"], manager)
                self.logger.log(
                    lead["lead_id"],
                    "sla",
                    "escalated",
                    limit_min=limit_min,
                    escalated_to=manager,
                )
                if hasattr(self.slack, "escalate"):
                    self.slack.escalate(lead, manager, limit_min)
                escalated.append(lead["lead_id"])
            return escalated

    def run_demo_batch(self, reset=True):
        with self.lock:
            self.logger.close()
            if reset:
                self.store.reset_all()
            with open(os.path.join(self.root, "demo/fixtures/crm-seed.json"), encoding="utf-8") as f:
                seed = json.load(f)
            with open(os.path.join(self.root, "demo/fixtures/leads.json"), encoding="utf-8") as f:
                leads = json.load(f)
            cfg = load_config(self.root)
            from leadrouter.logging_metrics import RunLogger

            demo_logger = RunLogger(os.path.join(self.out_dir, "logs", "run.jsonl"), append=not reset, store=self.store)
            crm = MockCRM(seed, store=self.store)
            slack = MockSlack(store=self.store)
            email = MockEmail(os.path.join(self.root, "config/email-templates"), self.out_dir, store=self.store)
            dlq = DeadLetterQueue(store=self.store)
            demo_pipe = LeadPipeline(
                cfg, crm, slack, email, MockEnrichmentService(), demo_logger, dlq, store=self.store, live_sla=False
            )
            results = demo_pipe.run(leads)
            demo_logger.close()
            self._init_pipeline(live=self.live)
            return results

    def reset_demo(self):
        with self.lock:
            self.logger.close()
            self.store.reset_all()
            self._init_pipeline(live=self.live)
            self.seed_crm_if_empty()

    def retry_dlq_item(self, lead_id):
        with self.lock:
            items = self.store.list_dlq(include_resolved=True)
            item = next((i for i in items if i["lead_id"] == lead_id), None)
            if not item:
                return None
            raw = item.get("raw") or {"id": lead_id, "source": item["payload"].get("source", "webhook"), "payload": item["payload"]}
            # If retrying a simulated @crmfail.test lead in demo mode, clear the failure trigger on replay
            payload = dict(raw.get("payload") or {})
            email_val = payload.get("email") or payload.get("work_email") or ""
            if email_val.endswith("@crmfail.test"):
                payload["email"] = email_val.replace("@crmfail.test", "@recovered-client.io")
                raw = {**raw, "payload": payload}
            res = self.pipe.process(raw, skip_idempotency=True)
            if res["status"] != "dead_letter":
                self.store.resolve_dlq(lead_id)
                self.logger.log(lead_id, "dlq", "resolved", crm_id=res.get("crm_id"))
            return res

    def close(self):
        with self.lock:
            self.logger.close()
            self.store.close()


def create_app(root=ROOT_DEFAULT, db_path=None, out_dir=None, live=True, start_watchdog=True):
    stop_event = threading.Event()

    def _get_rt(app_obj: FastAPI) -> ServiceRuntime:
        if getattr(app_obj.state, "runtime", None) is None:
            app_obj.state.runtime = ServiceRuntime(root=root, db_path=db_path, out_dir=out_dir, live=live)
            app_obj.state.runtime.seed_crm_if_empty()
        return app_obj.state.runtime

    @asynccontextmanager
    async def lifespan(app_obj: FastAPI):
        rt = _get_rt(app_obj)
        t = None
        if start_watchdog:
            def _watchdog():
                while not stop_event.wait(2.0):
                    try:
                        rt.check_expired_slas()
                    except Exception:
                        pass
            t = threading.Thread(target=_watchdog, daemon=True)
            t.start()
        try:
            yield
        finally:
            stop_event.set()
            rt.close()
            app_obj.state.runtime = None

    app = FastAPI(
        title="Automated Client Onboarding & Lead Router",
        description="Speed-to-lead ingestion, deduplication, enrichment, scoring, routing, SLA enforcement & outreach.",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.runtime = None
    static_dir = Path(__file__).resolve().parent / "static"

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(static_dir / "index.html")

    @app.get("/offer", include_in_schema=False)
    async def offer_page():
        return FileResponse(static_dir / "offer.html")

    @app.get("/health")
    async def health():
        return {"status": "ok", "modes": _get_rt(app).mode_info()}

    @app.post("/api/leads/ingest")
    async def ingest_lead(request: Request):
        _verify_webhook_secret(request)
        body = await _parse_request_body(request)
        res = _get_rt(app).ingest(body)
        return JSONResponse(res, status_code=200)

    @app.post("/webhooks/{source}")
    async def ingest_webhook(source: str, request: Request):
        _verify_webhook_secret(request)
        body = await _parse_request_body(request)
        if "payload" not in body:
            body = {"source": source, "payload": body}
        else:
            body = {**body, "source": body.get("source") or source}
        res = _get_rt(app).ingest(body)
        return JSONResponse(res, status_code=200)

    @app.post("/webhooks/slack/actions")
    async def slack_interactive_action(request: Request):
        rt = _get_rt(app)
        form = await request.form()
        raw_payload = form.get("payload")
        if not raw_payload:
            raise HTTPException(status_code=400, detail="Missing Slack payload")
        data = json.loads(raw_payload)
        user_name = (data.get("user") or {}).get("name") or "Sales Rep"
        for act in data.get("actions") or []:
            lead_id = act.get("value")
            if not lead_id:
                continue
            if act.get("action_id") == "claim_lead":
                rt.store.claim_slack_lead(lead_id, user_name)
                rt.logger.log(lead_id, "sla", "claimed", by=user_name)
            elif act.get("action_id") == "qualify_lead":
                rt.store.update_slack_status(lead_id, "qualified")
                rt.logger.log(lead_id, "slack", "status_updated", status="qualified", by=user_name)
        return {"text": f"Updated by {user_name}"}

    @app.get("/api/dashboard")
    async def dashboard():
        rt = _get_rt(app)
        with rt.lock:
            leads = rt.store.list_leads(limit=250)
            events = rt.store.list_events(limit=250)
            dlq = rt.store.list_dlq(include_resolved=True)
            cfg = load_config(rt.root)
            templates = {}
            tpl_dir = os.path.join(rt.root, "config", "email-templates")
            for tier in ("enterprise", "mid_market", "nurture"):
                p = os.path.join(tpl_dir, f"{tier}.txt")
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as f:
                        templates[tier] = f.read()

            by_status = {}
            latencies = []
            for l in leads:
                st = l["status"]
                by_status[st] = by_status.get(st, 0) + 1
                if l.get("latency_ms") is not None:
                    latencies.append(l["latency_ms"])
            lat_sorted = sorted(latencies) or [0]
            metrics = {
                "total_leads": len(leads),
                "by_status": by_status,
                "avg_latency_ms": round(sum(lat_sorted) / len(lat_sorted), 2),
                "p95_latency_ms": lat_sorted[min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))],
                "duplicates_prevented": by_status.get("duplicate_skipped", 0),
                "merged_existing": by_status.get("updated_existing", 0),
                "retry_events": sum(1 for e in events if e.get("status") == "retry"),
                "retries_recovered": sum(
                    1
                    for l in leads
                    if (l.get("retries") or 0) > 0
                    and l.get("enrichment") == "ok"
                    and l.get("status") != "dead_letter"
                ),
                "dead_letter_pending": sum(1 for d in dlq if d["status"] == "pending"),
                "sla_escalations": sum(1 for l in leads if l.get("sla") == "escalated"),
                "sla_met": sum(1 for l in leads if l.get("sla") == "met"),
                "human_review_pending": sum(1 for l in leads if l.get("review_flag")),
            }
            return {
                "modes": rt.mode_info(),
                "metrics": metrics,
                "leads": leads,
                "crm_records": rt.store.list_crm_records(),
                "slack_messages": rt.store.list_slack_messages(),
                "email_drafts": rt.store.list_email_drafts(),
                "dlq": dlq,
                "events": events,
                "router_loads": rt.pipe.router.load,
                "config": cfg,
                "templates": templates,
            }

    @app.post("/api/demo/run")
    async def demo_run(reset: bool = True):
        results = _get_rt(app).run_demo_batch(reset=reset)
        return {"count": len(results), "results": results}

    @app.post("/api/demo/reset")
    async def demo_reset():
        _get_rt(app).reset_demo()
        return {"status": "reset"}

    @app.post("/api/demo/simulate/{scenario}")
    async def demo_simulate(scenario: str):
        rt = _get_rt(app)
        ts = int(time.time())
        scenarios = {
            "enterprise_vip": {
                "source": "booking",
                "payload": {
                    "full_name": "Claire Vance",
                    "email": f"claire+{ts}@globex.com",
                    "company": "Globex Enterprise",
                    "website": "globex.com",
                    "phone": "+1 415 555 0199",
                    "message": "Approved Q1 budget for global redesign retainer. Need a proposal ASAP.",
                    "region": "AMER",
                },
            },
            "duplicate": {
                "id": f"DUP-{ts}",
                "source": "form",
                "payload": {
                    "full_name": "Priya Nair",
                    "email": "priya@acmecorp.com",
                    "company": "Acme Corp",
                    "website": "acmecorp.com",
                    "phone": "+1 415 555 0134",
                    "message": "We need a new website and a marketing retainer. Budget is approved and we want to start this month.",
                    "region": "AMER",
                },
            },
            "timeout_enrichment": {
                "source": "form",
                "payload": {
                    "full_name": "Henrik Solberg",
                    "email": f"henrik+{ts}@slowcorp.io",
                    "company": "SlowCorp Labs",
                    "website": "slowcorp.io",
                    "phone": "+47 22 55 01 10",
                    "message": "Need a quote for a web platform overhaul this month.",
                    "region": "EMEA",
                },
            },
            "crm_failure": {
                "source": "webhook",
                "payload": {
                    "full_name": "Samir Patel",
                    "email": f"samir+{ts}@crmfail.test",
                    "company": "FailTest Co",
                    "website": "failtest.example",
                    "phone": "+1 646 555 0144",
                    "message": "Looking for a growth retainer proposal.",
                    "region": "AMER",
                },
            },
            "ambiguous_review": {
                "source": "email",
                "payload": {
                    "full_name": "Jordan Lee",
                    "email": f"jordan+{ts}@brightlabs.io",
                    "company": "BrightLabs",
                    "website": "brightlabs.io",
                    "message": "Hi team, reaching out to explore working together later in the year on a couple of initiatives.",
                    "region": "AMER",
                },
            },
        }
        if scenario == "random":
            contacts = [
                ("Maya Lin", "veridianhealth.com", "Veridian Health", "AMER", "+1 415 555 0171"),
                ("Jonas Weber", "summitops.de", "Summit Ops GmbH", "EMEA", "+49 30 555 0183"),
                ("Ananya Rao", "cobaltdata.sg", "Cobalt Data", "APAC", "+65 6555 0194"),
                ("Devon Brooks", "harborfintech.co", "Harbor Fintech", "AMER", "+1 212 555 0162"),
                ("Chloe Martin", "oakridgeagency.com", "Oakridge Agency", "AMER", "+1 312 555 0149"),
                ("Oliver Grant", "luminahealth.co.uk", "Lumina Care", "EMEA", "+44 20 7946 0211"),
                ("Tariq Hassan", "kestrelcloud.io", "Kestrel Cloud", "EMEA", "+971 4 555 0120"),
                ("Hannah Park", "novapay.io", "NovaPay", "APAC", "+65 6555 0148"),
                ("Lucas Silva", "meridianstaff.com", "Meridian Staffing", "AMER", "+1 512 555 0133"),
                ("Samira Al-Mansoor", "redwoodbuild.com", "Redwood Build", "EMEA", "+44 20 7946 0844"),
            ]
            intents = [
                "We have approved Q2 budget for an enterprise website overhaul and monthly retainer. Need a proposal ASAP.",
                "Looking for a quote on B2B lead generation and HubSpot onboarding this month.",
                "Booked a call to review a marketing retainer for our regional expansion. Demo requested.",
                "Hi, exploring options for redesigning our client portal later this year, no rush yet.",
                "Reaching out to see if your team handles multi-region B2B campaigns in Q3.",
            ]
            name, dom, comp, reg, phone = random.choice(contacts)
            src = random.choice(["form", "booking", "email", "webhook"])
            msg = random.choice(intents)
            slug = name.lower().split()[0]
            rand_id = random.randint(100, 999)
            return rt.ingest(
                {
                    "source": src,
                    "payload": {
                        "full_name": name,
                        "email": f"{slug}.{rand_id}@{dom}",
                        "company": comp,
                        "website": dom,
                        "phone": phone,
                        "region": reg,
                        "message": msg,
                    },
                }
            )
        if scenario not in scenarios:
            raise HTTPException(status_code=404, detail=f"Unknown scenario: {scenario}")
        if scenario == "duplicate":
            rt.ingest(scenarios["duplicate"])
            res = rt.ingest({**scenarios["duplicate"], "id": f"DUP2-{ts}"})
        else:
            res = rt.ingest(scenarios[scenario])
        return res

    @app.post("/api/slack/{lead_id}/claim")
    async def claim_slack(lead_id: str, request: Request):
        rt = _get_rt(app)
        body = await _parse_optional_json(request)
        lead = rt.store.get_lead(lead_id)
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        by = body.get("by") or lead.get("owner") or "Sales Rep"
        rt.store.claim_slack_lead(lead_id, by)
        rt.logger.log(lead_id, "sla", "claimed", by=by)
        return {"lead_id": lead_id, "claimed_by": by, "sla": rt.store.get_lead(lead_id)["sla"]}

    @app.post("/api/slack/{lead_id}/status")
    async def update_slack_status(lead_id: str, request: Request):
        rt = _get_rt(app)
        body = await _parse_optional_json(request)
        status = body.get("status") or "qualified"
        rt.store.update_slack_status(lead_id, status)
        rt.logger.log(lead_id, "slack", "status_updated", status=status)
        return {"lead_id": lead_id, "status": status}

    @app.post("/api/review/{lead_id}/approve")
    async def approve_review(lead_id: str, request: Request):
        rt = _get_rt(app)
        body = await _parse_optional_json(request)
        with rt.lock:
            existing = rt.store.get_lead(lead_id)
            if not existing:
                raise HTTPException(status_code=404, detail="Lead not found")
            new_tier = body.get("tier") or existing["tier"]
            new_owner = body.get("owner") or existing["owner"]
            updated = rt.store.approve_review(lead_id, new_tier=new_tier, new_owner=new_owner)
            if existing.get("email"):
                lead_obj = {
                    "lead_id": lead_id,
                    "email": existing["email"],
                    "name": existing.get("name"),
                    "company": existing.get("company"),
                    "source": existing.get("source") or "review",
                }
                try:
                    rt.crm.upsert(lead_obj, new_owner, existing.get("score") or 0, new_tier)
                except Exception:
                    pass
                rt.pipe.email.draft(lead_obj, new_tier, new_owner)
                if new_tier == "enterprise" and existing.get("tier") != "enterprise":
                    rt.slack.alert(lead_obj, new_tier, existing.get("score") or 0, new_owner, ["REVIEW PROMOTED"])
            rt.logger.log(lead_id, "review", "approved", tier=updated["tier"], owner=updated["owner"])
            return updated

    @app.post("/api/leads/{lead_id}/escalate")
    async def escalate_lead_now(lead_id: str):
        rt = _get_rt(app)
        with rt.lock:
            lead = rt.store.get_lead(lead_id)
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")
            rt.store.force_sla_expired(lead_id)
            escalated = rt.check_expired_slas()
            return {"lead_id": lead_id, "escalated": escalated, "lead": rt.store.get_lead(lead_id)}

    @app.post("/api/email/{lead_id}/send")
    async def send_email_draft(lead_id: str, request: Request):
        rt = _get_rt(app)
        body = await _parse_optional_json(request)
        with rt.lock:
            draft = rt.store.get_email_draft(lead_id)
            if not draft:
                raise HTTPException(status_code=404, detail="Email draft not found")
            subj = body.get("subject", draft["subject"])
            text = body.get("body", draft["body"])
            updated = rt.store.mark_email_sent(lead_id, subject=subj, body=text, sent=True)
            rt.logger.log(lead_id, "outreach", "email_sent", to=draft["to_email"])
            return updated

    @app.get("/api/export/leads.csv")
    async def export_leads_csv():
        rt = _get_rt(app)
        leads = rt.store.list_leads(limit=1000)
        cols = ["lead_id", "source", "name", "email", "company", "region", "status", "enrichment", "score", "tier", "owner", "crm_id", "slack", "email_status", "sla", "retries", "latency_ms", "note"]
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols)
        writer.writeheader()
        for l in leads:
            writer.writerow({c: l.get(c) for c in cols})
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="lead-router-export.csv"'},
        )

    @app.post("/api/dlq/{lead_id}/retry")
    async def retry_dlq(lead_id: str):
        res = _get_rt(app).retry_dlq_item(lead_id)
        if not res:
            raise HTTPException(status_code=404, detail="DLQ item not found")
        return res

    @app.post("/api/sla/tick")
    async def sla_tick():
        return {"escalated": _get_rt(app).check_expired_slas()}

    @app.get("/api/report/monthly")
    async def monthly_report(deal_value: int = 5000, manual_hours: float = 4.0):
        rt = _get_rt(app)
        with rt.lock:
            summary, md = build_monthly_report(
                rt.store.list_leads(limit=1000),
                rt.store.list_events(limit=2000),
                rt.store.list_dlq(include_resolved=True),
                avg_deal_value=deal_value,
                manual_response_hours=manual_hours,
            )
            return {"summary": summary, "markdown": md}

    @app.post("/api/config/{section}")
    async def update_config(section: str, request: Request):
        rt = _get_rt(app)
        body = await request.json()
        with rt.lock:
            try:
                save_config(rt.root, section, body)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            rt.logger.close()
            rt._init_pipeline(live=rt.live)
            return {"status": "saved", "section": section}

    @app.post("/api/templates/{tier}")
    async def update_template(tier: str, request: Request):
        rt = _get_rt(app)
        if tier not in ("enterprise", "mid_market", "nurture"):
            raise HTTPException(status_code=400, detail="Invalid tier")
        body = await request.json()
        content = body.get("content", "")
        path = os.path.join(rt.root, "config", "email-templates", f"{tier}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return {"status": "saved", "tier": tier}

    @app.post("/api/integrations/slack/config")
    async def configure_slack_webhook(request: Request):
        rt = _get_rt(app)
        body = await request.json()
        url = (body.get("webhook_url") or "").strip()
        if url and not url.startswith("https://hooks.slack.com/"):
            raise HTTPException(status_code=400, detail="Webhook URL must start with https://hooks.slack.com/")
        os.environ["SLACK_WEBHOOK_URL"] = url
        with rt.lock:
            rt.logger.close()
            rt._init_pipeline(live=rt.live)
            sent_test = False
            if url and body.get("send_test"):
                res = rt.slack.alert(
                    {"lead_id": "TEST-SLACK", "name": "Live Test Lead", "company": "Test Workspace", "email": "test@acmecorp.com", "source": "form"},
                    "enterprise",
                    92,
                    "Dana",
                    ["LIVE TEST"],
                )
                sent_test = res == "posted"
        return {"connected": bool(url), "slack_mode": type(rt.slack).__name__, "sent_test": sent_test}

    return app


def _verify_webhook_secret(request: Request):
    secret = os.getenv("WEBHOOK_API_KEY", "").strip()
    if not secret:
        return
    provided = request.headers.get("x-api-key") or request.query_params.get("api_key") or ""
    if provided != secret:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


async def _parse_request_body(request: Request):
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
        form = await request.form()
        return {k: v for k, v in form.items()}
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def _parse_optional_json(request: Request):
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pick_free_port(preferred):
    for port in [preferred] + list(range(8001, 8025)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


app = create_app()

if __name__ == "__main__":
    import uvicorn

    requested = int(os.getenv("PORT", "8000"))
    chosen = _pick_free_port(requested)
    if chosen != requested:
        print(f"Port {requested} is busy; starting Lead Router on http://127.0.0.1:{chosen}")
    else:
        print(f"Starting Lead Router on http://127.0.0.1:{chosen}")
    uvicorn.run(app, host="127.0.0.1", port=chosen)
