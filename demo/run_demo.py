"""Run the full demo:  python3 demo/run_demo.py"""
import json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from leadrouter.app import check_answer_key, run_demo  # noqa: E402

OUT = os.path.join(ROOT, "demo", "output")


def main():
    results, metrics = run_demo(ROOT, OUT)
    cols = ["lead_id", "status", "enrichment", "score", "tier", "owner", "crm_id", "slack", "email", "sla"]
    widths = [max(len(c), *(len(str(r.get(c))) for r in results)) for c in cols]
    line = lambda vals: "  ".join(str(v).ljust(w) for v, w in zip(vals, widths))
    print(line(cols)); print(line(["-" * w for w in widths]))
    for r in results:
        print(line([("-" if r.get(c) is None else r.get(c)) for c in cols]))
    print("\nMETRICS:", json.dumps(metrics, indent=2))
    with open(os.path.join(ROOT, "demo", "answer-key.json"), encoding="utf-8") as f:
        problems = check_answer_key(results, json.load(f))
    print("\nANSWER KEY CHECK:", "ALL MATCH" if not problems else problems)
    print(f"\nOutputs written to {OUT}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
