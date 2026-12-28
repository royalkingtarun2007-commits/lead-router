"""Stage 1: normalize any source into one schema + idempotency key."""
import hashlib, json, re, uuid

ALIASES = {
    "email": ["email", "work_email", "from", "e-mail", "email_address", "lead_email"],
    "name": ["full_name", "name", "contact_name", "first_name"],
    "company": ["company", "organization", "org", "company_name"],
    "domain": ["domain", "website", "company_domain", "url"],
    "phone": ["phone", "tel", "mobile", "phone_number"],
    "message": ["message", "notes", "body", "details", "inquiry", "comments"],
    "region": ["region", "territory", "country"],
}


def _pick(payload, keys):
    for k in keys:
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def make_key(lead, raw_payload=None):
    msg = re.sub(r"\s+", " ", (lead.get("message") or "").lower()).strip()
    base = (lead.get("email") or "") + "|" + msg
    if not lead.get("email"):  # no email: key on the whole payload so unrelated bad leads never collide
        base += "|" + json.dumps(raw_payload, sort_keys=True, default=str)
    return hashlib.sha256(base.encode()).hexdigest()[:16]


def normalize(raw):
    raw = raw if isinstance(raw, dict) else {}
    if "payload" in raw:
        p = raw.get("payload") or {}
        if not isinstance(p, dict):
            p = {}
    else:
        p = raw
    lead = {field: _pick(p, keys) for field, keys in ALIASES.items()}
    if not lead["name"] and isinstance(p.get("first_name"), str) and isinstance(p.get("last_name"), str):
        lead["name"] = f"{p['first_name'].strip()} {p['last_name'].strip()}".strip()
    if lead["email"]:
        lead["email"] = lead["email"].lower()
    if lead["domain"]:
        d = re.sub(r"^https?://", "", lead["domain"].lower()).split("/")[0]
        lead["domain"] = d[4:] if d.startswith("www.") else d
    lead["source"] = raw.get("source", "unknown")
    lead["has_sim_claim"] = "sim_claim_minutes" in raw
    lead["sim_claim_minutes"] = raw.get("sim_claim_minutes", 3)
    lead["idempotency_key"] = make_key(lead, raw)
    lead["lead_id"] = raw.get("id") or "ld_" + uuid.uuid4().hex[:8]
    return lead


class IdempotencyStore:
    def __init__(self, store=None):
        self._seen = set()
        self.store = store

    def check_and_add(self, key, lead_id=None):
        """True if the key is new (process it); False if it was already seen."""
        if self.store is not None:
            return self.store.check_and_add_key(key, lead_id=lead_id)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True
