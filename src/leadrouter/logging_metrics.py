"""Structured JSON logs + run metrics."""
import json, os, time


class RunLogger:
    def __init__(self, path, append=False, store=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.store = store
        self._f = open(path, "a" if append else "w", encoding="utf-8")
        self.events = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def log(self, lead_id, step, status, **extra):
        rec = {"ts": round(time.time(), 3), "lead_id": lead_id, "step": step, "status": status, **extra}
        self.events.append(rec)
        if self._f and not self._f.closed:
            self._f.write(json.dumps(rec) + "\n")
            self._f.flush()
        if self.store is not None:
            self.store.add_event(rec["ts"], lead_id, step, status, extra)

    def close(self):
        if self._f and not self._f.closed:
            self._f.close()


def summarize(results, events):
    total = len(results)
    by_status = {}
    for r in results:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    lat = sorted(r["latency_ms"] for r in results) or [0]
    p95 = lat[min(len(lat) - 1, int(0.95 * len(lat)))]
    return {
        "total_leads": total,
        "by_status": by_status,
        "avg_latency_ms": round(sum(lat) / len(lat), 2),
        "p95_latency_ms": p95,
        "retry_events": sum(1 for e in events if e["status"] == "retry"),
        "retries_recovered": sum(1 for r in results if (r.get("retries") or 0) > 0 and r.get("enrichment") == "ok" and r.get("status") != "dead_letter"),
        "merged_existing": by_status.get("updated_existing", 0),
        "dead_letter_count": by_status.get("dead_letter", 0),
        "error_rate": round(by_status.get("dead_letter", 0) / total, 3) if total else 0,
        "sla_escalations": sum(1 for r in results if r["sla"] == "escalated"),
        "human_review_flags": sum(1 for r in results if r["review_flag"]),
    }
