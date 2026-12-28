"""Monthly client performance report & ROI summary generator (Section 16 metrics)."""
from datetime import datetime, timezone


def build_monthly_report(leads, events, dlq_items, avg_deal_value=5000, manual_response_hours=4.2):
    total = len(leads)
    valid = [l for l in leads if l["status"] in ("processed", "updated_existing")]
    duplicates = sum(1 for l in leads if l["status"] == "duplicate_skipped")
    rejected = sum(1 for l in leads if l["status"] in ("rejected_invalid", "rejected_spam"))
    dlq_pending = sum(1 for d in dlq_items if d["status"] == "pending")
    dlq_resolved = sum(1 for d in dlq_items if d["status"] == "resolved")
    retries = sum(1 for e in events if e.get("status") == "retry")
    reviews = sum(1 for l in leads if l.get("review_flag") or l.get("review_status") == "approved")

    sla_checked = [l for l in leads if l.get("sla") in ("met", "escalated")]
    sla_met = sum(1 for l in sla_checked if l.get("sla") == "met")
    sla_escalated = sum(1 for l in sla_checked if l.get("sla") == "escalated")
    sla_rate = round((sla_met / len(sla_checked)) * 100, 1) if sla_checked else 100.0

    latencies = [l.get("latency_ms") or 0 for l in leads if l.get("latency_ms") is not None]
    avg_latency_ms = round(sum(latencies) / len(latencies), 2) if latencies else 0.0

    tiers = {"enterprise": 0, "mid_market": 0, "nurture": 0}
    for l in valid:
        t = l.get("tier")
        if t in tiers:
            tiers[t] += 1

    # Transparent arithmetic: exact 10% save rate with no silent rounding up
    save_rate = 0.10
    high_value_leads = tiers["enterprise"] + tiers["mid_market"]
    estimated_saved_deals = round(high_value_leads * save_rate, 2)
    estimated_pipeline_saved = round(estimated_saved_deals * avg_deal_value)
    roi_formula = f"{high_value_leads} high-priority leads x 10% save rate = {estimated_saved_deals:g} deals x ${avg_deal_value:,} = ${estimated_pipeline_saved:,}"

    summary = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "total_inquiries": total,
        "qualified_routed": len(valid),
        "duplicates_prevented": duplicates,
        "invalid_or_spam_filtered": rejected,
        "avg_pipeline_latency_ms": avg_latency_ms,
        "manual_baseline_hours": manual_response_hours,
        "sla_compliance_pct": sla_rate,
        "sla_met": sla_met,
        "sla_escalated": sla_escalated,
        "human_review_flagged": reviews,
        "transient_retries_recovered": retries,
        "dlq_pending": dlq_pending,
        "dlq_resolved": dlq_resolved,
        "tiers": tiers,
        "high_value_leads": high_value_leads,
        "save_rate_pct": 10,
        "estimated_saved_deals": estimated_saved_deals,
        "avg_deal_value": avg_deal_value,
        "estimated_pipeline_saved": estimated_pipeline_saved,
        "roi_formula": roi_formula,
    }

    md = f"""# Monthly Lead Response & Reliability Report
Generated: {summary['generated_at']}

## Executive Summary
- **Speed-to-Lead:** Pipeline processed inquiries in **{avg_latency_ms} ms** on average (vs. ~{manual_response_hours} hours example manual baseline).
- **SLA Compliance:** **{sla_rate}%** claimed within target window ({sla_met} met, {sla_escalated} escalated to manager).
- **Zero-Duplicate Protection:** **{duplicates}** duplicate submission(s) blocked; **{rejected}** invalid/spam entries filtered cleanly.
- **Reliability & Recovery:** **{retries}** transient API retry attempts; **{dlq_resolved}** dead-letter item(s) recovered; **{dlq_pending}** pending review.
- **Human Review Safety Net:** **{reviews}** ambiguous/low-confidence inquiry(ies) flagged for human verification.

## Lead Tier Breakdown
- **Enterprise:** {tiers['enterprise']}
- **Mid-Market:** {tiers['mid_market']}
- **Nurture:** {tiers['nurture']}

## Estimated Business Impact (Example Estimate — Not a Guarantee)
- High-priority inquiries routed (Enterprise + Mid-Market): **{high_value_leads}**
- Example average deal value assumption: **${avg_deal_value:,}**
- Example estimate formula (10% save rate): **{roi_formula}**
"""
    return summary, md
