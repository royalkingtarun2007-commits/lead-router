"""Wiring: load/save config, build pipeline (mock or live), run batch demo, write outputs."""
import csv
import json
import os

from .enrichment import MockEnrichmentService, create_enricher
from .integrations.crm import MockCRM, create_crm
from .integrations.email import MockEmail, create_email
from .integrations.slack import MockSlack, create_slack
from .logging_metrics import RunLogger, summarize
from .pipeline import LeadPipeline
from .reliability import DeadLetterQueue

COLS = [
    "lead_id",
    "source",
    "status",
    "enrichment",
    "score",
    "tier",
    "owner",
    "crm_id",
    "slack",
    "email",
    "review_flag",
    "sla",
    "retries",
    "latency_ms",
    "note",
]


def load_config(root):
    def j(p):
        with open(os.path.join(root, p), encoding="utf-8") as f:
            return json.load(f)

    return {
        "scoring": j("config/scoring-config.json"),
        "routing": j("config/routing-config.json"),
        "sla": j("config/sla-config.json"),
        "retry": j("config/retry-config.json"),
    }


def save_config(root, section, data):
    mapping = {
        "scoring": "config/scoring-config.json",
        "routing": "config/routing-config.json",
        "sla": "config/sla-config.json",
        "retry": "config/retry-config.json",
    }
    if section not in mapping:
        raise ValueError(f"Unknown config section: {section}")
    path = os.path.join(root, mapping[section])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def build(root, out_dir, store=None, live=False):
    cfg = load_config(root)
    os.makedirs(os.path.join(out_dir, "logs"), exist_ok=True)
    logger = RunLogger(os.path.join(out_dir, "logs", "run.jsonl"), append=live, store=store)
    dlq = DeadLetterQueue(store=store)
    with open(os.path.join(root, "demo/fixtures/crm-seed.json"), encoding="utf-8") as f:
        seed = json.load(f)
    if live:
        crm = create_crm(seed=seed, store=store)
        slack = create_slack(store=store)
        email = create_email(os.path.join(root, "config/email-templates"), out_dir, store=store)
        enricher = create_enricher()
    else:
        crm = MockCRM(seed, store=store)
        slack = MockSlack(store=store)
        email = MockEmail(os.path.join(root, "config/email-templates"), out_dir, store=store)
        enricher = MockEnrichmentService()
    pipe = LeadPipeline(cfg, crm, slack, email, enricher, logger, dlq, store=store, live_sla=live, use_llm=live)
    return pipe, crm, slack, dlq, logger


def run_demo(root, out_dir):
    with open(os.path.join(root, "demo/fixtures/leads.json"), encoding="utf-8") as f:
        leads = json.load(f)
    pipe, crm, slack, dlq, logger = build(root, out_dir)
    try:
        results = pipe.run(leads)
    finally:
        logger.close()
    metrics = summarize(results, logger.events)

    with open(os.path.join(out_dir, "run_table.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows({c: r.get(c) for c in COLS} for r in results)
    with open(os.path.join(out_dir, "run_table.md"), "w", encoding="utf-8") as f:
        f.write("| " + " | ".join(COLS) + " |\n|" + "---|" * len(COLS) + "\n")
        for r in results:
            f.write("| " + " | ".join(str(r.get(c, "")) for c in COLS) + " |\n")
    for name, obj in (
        ("metrics.json", metrics),
        ("slack_messages.json", slack.messages),
        ("crm_state.json", list(crm.records.values())),
    ):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2)
    dlq.save(os.path.join(out_dir, "dead_letter.json"))
    return results, metrics


def check_answer_key(results, key):
    """Returns list of mismatches between real results and the hand-written expectations."""
    by_id = {r["lead_id"]: r for r in results}
    problems = []
    for lid, exp in key.items():
        got = by_id.get(lid)
        if not got:
            problems.append(f"{lid}: missing from results")
            continue
        for field, want in exp.items():
            if got.get(field) != want:
                problems.append(f"{lid}: {field} expected {want!r}, got {got.get(field)!r}")
    return problems
