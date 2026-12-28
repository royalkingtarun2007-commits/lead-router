# Routing and SLA rules (config/routing-config.json, config/sla-config.json)

1. Candidates = owners covering the lead's region with spare capacity.
2. Enterprise leads prefer senior owners.
3. Pick the lowest load/weight (ties by name). No candidate, or no region -> manager overflow.
4. Existing CRM contact -> keep the existing owner.
5. SLA to claim: Enterprise 5 min, Mid-Market 15 min, Nurture 60 min. Unclaimed past the limit -> escalate to manager.
