import json, os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from leadrouter.app import check_answer_key, run_demo  # noqa: E402
from leadrouter.ingestion import IdempotencyStore, normalize  # noqa: E402
from leadrouter.privacy import redact  # noqa: E402
from leadrouter.reliability import RetryExhausted, with_retries  # noqa: E402
from leadrouter.routing import Router  # noqa: E402
from leadrouter.validation import validate  # noqa: E402


class TestUnits(unittest.TestCase):
    def test_idempotency_blocks_repeat(self):
        raw = {"id": "X", "source": "form", "payload": {"email": "a@b.com", "message": "hi"}}
        store = IdempotencyStore()
        self.assertTrue(store.check_and_add(normalize(raw)["idempotency_key"]))
        self.assertFalse(store.check_and_add(normalize(raw)["idempotency_key"]))

    def test_validation_flags_bad_email_and_missing_email(self):
        self.assertIn("invalid_email", validate({"email": "x@@y"}, [])[0])
        self.assertIn("missing_email", validate({}, [])[0])

    def test_retry_succeeds_then_exhausts(self):
        calls = {"n": 0}
        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise TimeoutError("slow")
            return "ok"
        self.assertEqual(with_retries(flaky, retry_on=(TimeoutError,)), ("ok", 2))
        with self.assertRaises(RetryExhausted):
            with_retries(lambda: (_ for _ in ()).throw(TimeoutError("x")), retry_on=(TimeoutError,))

    def test_router_respects_capacity_and_overflows_to_manager(self):
        team = {"manager": "Boss", "owners": [{"name": "A", "regions": ["X"], "weight": 1, "capacity": 1, "senior": True}]}
        r = Router(team)
        self.assertEqual(r.assign({"region": "X"}, "nurture")[0], "A")
        self.assertEqual(r.assign({"region": "X"}, "nurture")[0], "Boss")

    def test_redaction_removes_pii(self):
        out = redact("Mail me at jo@acme.com or +1 415 555 0134")
        self.assertNotIn("jo@acme.com", out); self.assertNotIn("555", out)


class TestEndToEnd(unittest.TestCase):
    def test_demo_matches_answer_key(self):
        with tempfile.TemporaryDirectory() as out:
            results, metrics = run_demo(ROOT, out)
            with open(os.path.join(ROOT, "demo", "answer-key.json"), encoding="utf-8") as f:
                self.assertEqual(check_answer_key(results, json.load(f)), [])
            self.assertEqual(metrics["total_leads"], 20)
            self.assertEqual(metrics["dead_letter_count"], 1)

    def test_pipeline_never_crashes_on_garbage(self):
        from leadrouter.app import build
        with tempfile.TemporaryDirectory() as out:
            pipe, *_, logger = build(ROOT, out)
            try:
                res = pipe.run([{"source": "weird", "payload": {}}, {"payload": None}, {}])
                self.assertTrue(all(r["status"] == "rejected_invalid" for r in res))
            finally:
                logger.close()


if __name__ == "__main__":
    unittest.main()
