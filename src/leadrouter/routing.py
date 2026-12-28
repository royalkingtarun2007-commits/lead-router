"""Stage 4: owner assignment (territory + capacity + weighted balance) and SLA check."""


class Router:
    def __init__(self, team, store=None):
        self.owners = team["owners"]
        self.manager = team["manager"]
        self.store = store
        persisted = store.get_loads() if store is not None else {}
        self.load = {o["name"]: persisted.get(o["name"], 0) for o in self.owners}

    def assign(self, lead, tier):
        region = lead.get("region")
        cands = [o for o in self.owners if region in o["regions"] and self.load[o["name"]] < o["capacity"]]
        if tier == "enterprise":
            cands = [o for o in cands if o["senior"]] or cands
        if not cands:
            return self.manager, "overflow_or_no_territory"
        pick = min(cands, key=lambda o: (self.load[o["name"]] / o["weight"], o["name"]))
        self.load[pick["name"]] += 1
        if self.store is not None:
            self.store.set_load(pick["name"], self.load[pick["name"]])
        return pick["name"], "territory_weighted"

    def release(self, owner):
        if owner in self.load and self.load[owner] > 0:
            self.load[owner] -= 1
            if self.store is not None:
                self.store.set_load(owner, self.load[owner])


def check_sla(tier, claim_minutes, sla_cfg):
    limit = sla_cfg[tier]
    return ("escalated" if claim_minutes > limit else "met"), limit
