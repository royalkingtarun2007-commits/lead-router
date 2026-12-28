import json
import os
import sys
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from leadrouter.app import check_answer_key  # noqa: E402
from leadrouter.server import create_app  # noqa: E402


class TestServerAndPersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.out_dir = os.path.join(self.tmp.name, "out")
        self.app = create_app(
            root=ROOT,
            db_path=self.db_path,
            out_dir=self.out_dir,
            live=True,
            start_watchdog=False,
        )
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_ui_and_health(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Lead Router", r.text)
        ro = self.client.get("/offer")
        self.assertEqual(ro.status_code, 200)
        self.assertIn("Reply to every new inquiry in under 5 minutes", ro.text)
        h = self.client.get("/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["status"], "ok")

    def test_live_webhook_dedup_claim_and_sla_escalation(self):
        lead = {
            "full_name": "Nina Patel",
            "email": "nina@acmecorp.com",
            "company": "Acme Corp",
            "website": "acmecorp.com",
            "phone": "+1 415 555 0101",
            "region": "AMER",
            "message": "Budget approved for website redesign ASAP.",
        }
        r1 = self.client.post("/webhooks/form", json=lead)
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["status"], "processed")
        self.assertEqual(d1["tier"], "enterprise")
        self.assertEqual(d1["sla"], "pending")

        # Exact duplicate blocked by SQLite-backed idempotency WITHOUT overwriting original lead
        r2 = self.client.post("/webhooks/form", json=lead)
        d2 = r2.json()
        self.assertEqual(d2["status"], "duplicate_skipped")
        self.assertNotEqual(d1["lead_id"], d2["lead_id"])
        dash = self.client.get("/api/dashboard").json()
        statuses = {x["lead_id"]: x["status"] for x in dash["leads"]}
        self.assertEqual(statuses[d1["lead_id"]], "processed")
        self.assertEqual(statuses[d2["lead_id"]], "duplicate_skipped")

        # Claiming marks SLA met
        rc = self.client.post(f"/api/slack/{d1['lead_id']}/claim", json={"by": "Dana"})
        self.assertEqual(rc.status_code, 200)
        self.assertEqual(rc.json()["sla"], "met")

        # Email edit + send works
        es = self.client.post(f"/api/email/{d1['lead_id']}/send", json={"subject": "Custom Subject", "body": "Hello Nina"})
        self.assertEqual(es.status_code, 200)
        self.assertEqual(es.json()["sent"], 1)
        self.assertEqual(es.json()["subject"], "Custom Subject")

        # CSV export works
        csv_res = self.client.get("/api/export/leads.csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("nina@acmecorp.com", csv_res.text)

        # Second lead left unclaimed past deadline escalates via /escalate endpoint
        lead2 = {
            **lead,
            "email": "erik@globex.com",
            "company": "Globex",
            "website": "globex.com",
            "region": "EMEA",
            "message": "Urgent enterprise quote needed this month.",
        }
        r3 = self.client.post("/webhooks/booking", json=lead2)
        lid2 = r3.json()["lead_id"]
        esc_res = self.client.post(f"/api/leads/{lid2}/escalate")
        self.assertEqual(esc_res.status_code, 200)
        self.assertIn(lid2, esc_res.json()["escalated"])
        self.assertEqual(esc_res.json()["lead"]["sla"], "escalated")
        self.assertEqual(esc_res.json()["lead"]["owner"], "Rita")

    def test_ambiguous_review_approve_syncs_and_promotes(self):
        r = self.client.post("/api/demo/simulate/ambiguous_review")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["review_flag"])
        app_res = self.client.post(f"/api/review/{d['lead_id']}/approve", json={"tier": "enterprise"})
        self.assertEqual(app_res.status_code, 200)
        self.assertEqual(app_res.json()["tier"], "enterprise")
        self.assertEqual(app_res.json()["review_status"], "approved")

    def test_dlq_simulation_and_retry_recovery(self):
        r = self.client.post("/api/demo/simulate/crm_failure")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["status"], "dead_letter")

        rep = self.client.post(f"/api/dlq/{d['lead_id']}/retry")
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.json()["status"], "processed")

        dash = self.client.get("/api/dashboard").json()
        self.assertEqual(dash["metrics"]["dead_letter_pending"], 0)

    def test_demo_run_and_monthly_report(self):
        r = self.client.post("/api/demo/run")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["count"], 20)

        rep = self.client.get("/api/report/monthly?deal_value=6000")
        self.assertEqual(rep.status_code, 200)
        body = rep.json()
        self.assertEqual(body["summary"]["total_inquiries"], 20)
        self.assertEqual(body["summary"]["duplicates_prevented"], 1)
        # 15 valid leads (4 enterprise + 5 mid_market = 9 high_value) * 10% = 0.9 * 6000 = 5400
        self.assertEqual(
            body["summary"]["estimated_pipeline_saved"],
            round(body["summary"]["high_value_leads"] * 0.10 * 6000),
        )
        self.assertIn("x 10% save rate =", body["summary"]["roi_formula"])
        self.assertIn("Monthly Lead Response & Reliability Report", body["markdown"])

    def test_same_lead_across_all_four_sources_changes_score(self):
        base_payload = {
            "full_name": "Alex Morgan",
            "company": "Acme Corp",
            "website": "acmecorp.com",
            "phone": "+1 415 555 0192",
            "region": "AMER",
            "message": "We need a new website and a marketing retainer. Budget is approved and we want to start this month.",
        }
        expected = {"form": 83, "email": 80, "booking": 90, "webhook": 80}
        observed = {}
        for src in ("form", "email", "booking", "webhook"):
            payload = {**base_payload, "email": f"alex.{src}@acmecorp.com"}
            res = self.client.post("/api/leads/ingest", json={"source": src, "payload": payload})
            self.assertEqual(res.status_code, 200)
            observed[src] = res.json()["score"]
        self.assertEqual(observed, expected)

    def test_double_run_reset_compare_duplicate_reset_compare(self):
        with open(os.path.join(ROOT, "demo", "answer-key.json"), encoding="utf-8") as f:
            key = json.load(f)

        # 1. Reset -> Run -> Compare to answer key
        self.assertEqual(self.client.post("/api/demo/reset").status_code, 200)
        run1 = self.client.post("/api/demo/run").json()
        self.assertEqual(run1["count"], 20)
        self.assertEqual(check_answer_key(run1["results"], key), [])

        dash = self.client.get("/api/dashboard").json()
        self.assertEqual(dash["metrics"]["retry_events"], 6)
        self.assertEqual(dash["metrics"]["retries_recovered"], 1)
        self.assertEqual(dash["metrics"]["merged_existing"], 3)
        self.assertEqual(dash["metrics"]["duplicates_prevented"], 1)

        # 2. Run again without reset -> all 20 blocked as duplicates
        run2 = self.client.post("/api/demo/run?reset=false").json()
        self.assertEqual(run2["count"], 20)
        self.assertTrue(all(r["status"] == "duplicate_skipped" for r in run2["results"]))

        # 3. Reset -> Run -> Compare to answer key again
        self.assertEqual(self.client.post("/api/demo/reset").status_code, 200)
        run3 = self.client.post("/api/demo/run").json()
        self.assertEqual(run3["count"], 20)
        self.assertEqual(check_answer_key(run3["results"], key), [])

    def test_random_simulation_versatility(self):
        for _ in range(5):
            r = self.client.post("/api/demo/simulate/random")
            self.assertEqual(r.status_code, 200)
            self.assertIn(r.json()["status"], ("processed", "updated_existing"))


if __name__ == "__main__":
    unittest.main()
