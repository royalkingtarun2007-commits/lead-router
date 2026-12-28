"""CRM integrations: Mock/SQLite for demos + HubSpot & Generic Webhook adapters for real clients."""
import json
import os
import urllib.error
import urllib.request


class MockCRM:
    def __init__(self, seed=None, store=None):
        self.store = store
        self.records, self.n = {}, 0
        for s in seed or []:
            if store is not None:
                existing = store.find_crm_by_email(s["email"])
                if not existing:
                    self._create(s["email"], s)
            else:
                self._create(s["email"], s)

    def _create(self, email, data):
        if self.store is not None:
            n = self.store.next_crm_number()
            rec = {"crm_id": f"CRM-{n:04d}", "email": email, **data}
            self.store.upsert_crm_record(rec)
            self.records[email] = rec
            return rec
        self.n += 1
        self.records[email] = {"crm_id": f"CRM-{self.n:04d}", "email": email, **data}
        return self.records[email]

    def find_by_email(self, email):
        if self.store is not None:
            return self.store.find_crm_by_email(email)
        return self.records.get(email)

    def upsert(self, lead, owner, score, tier):
        if lead["email"].endswith("@crmfail.test"):
            raise ConnectionError("CRM API unavailable")  # deliberate failure for the demo
        if self.store is not None:
            rec = self.store.find_crm_by_email(lead["email"])
            if rec:
                sources = list(rec.get("sources") or [])
                sources.append(lead["source"])
                rec.update(score=score, tier=tier, sources=sources)
                self.store.upsert_crm_record(rec)
                self.records[lead["email"]] = rec
                return rec["crm_id"], False
            rec = self._create(
                lead["email"],
                {
                    "name": lead.get("name"),
                    "company": lead.get("company"),
                    "owner": owner,
                    "score": score,
                    "tier": tier,
                    "sources": [lead["source"]],
                },
            )
            return rec["crm_id"], True

        rec = self.records.get(lead["email"])
        if rec:
            rec.update(score=score, tier=tier)
            rec.setdefault("sources", []).append(lead["source"])
            return rec["crm_id"], False
        rec = self._create(
            lead["email"],
            {
                "name": lead.get("name"),
                "company": lead.get("company"),
                "owner": owner,
                "score": score,
                "tier": tier,
                "sources": [lead["source"]],
            },
        )
        return rec["crm_id"], True


class HubSpotCRM:
    """Real HubSpot v3 Contacts adapter with email deduplication and local store mirroring."""

    BASE = "https://api.hubapi.com/crm/v3/objects/contacts"

    def __init__(self, api_key, store=None, timeout=5.0):
        self.api_key = api_key
        self.store = store
        self.timeout = timeout
        self._cache = MockCRM(store=store)

    def _req(self, method, url, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code >= 500 or e.code == 429:
                raise ConnectionError(f"HubSpot transient HTTP {e.code}") from e
            raise ConnectionError(f"HubSpot HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ConnectionError(f"HubSpot network error: {e}") from e

    def find_by_email(self, email):
        cached = self._cache.find_by_email(email)
        if cached:
            return cached
        res = self._req(
            "POST",
            f"{self.BASE}/search",
            {
                "filterGroups": [{"filters": [{"propertyName": "email", "operator": "EQ", "value": email}]}],
                "properties": ["email", "firstname", "lastname", "company", "hs_lead_status"],
                "limit": 1,
            },
        )
        results = res.get("results") or []
        if not results:
            return None
        hit = results[0]
        return {
            "crm_id": f"HS-{hit['id']}",
            "external_id": hit["id"],
            "email": email,
            "owner": None,
            "score": 0,
            "sources": [],
        }

    def upsert(self, lead, owner, score, tier):
        existing = self.find_by_email(lead["email"])
        parts = (lead.get("name") or "").split(" ", 1)
        props = {
            "email": lead["email"],
            "firstname": parts[0] if parts and parts[0] else "",
            "lastname": parts[1] if len(parts) > 1 else "",
            "company": lead.get("company") or "",
            "phone": lead.get("phone") or "",
            "hs_lead_status": "OPEN" if tier == "enterprise" else "NEW",
        }
        if existing and existing.get("external_id"):
            self._req("PATCH", f"{self.BASE}/{existing['external_id']}", {"properties": props})
            crm_id, _ = self._cache.upsert(lead, owner, score, tier)
            return existing.get("crm_id") or crm_id, False
        created = self._req("POST", self.BASE, {"properties": props})
        ext_id = created.get("id", "")
        crm_id = f"HS-{ext_id}" if ext_id else self._cache.upsert(lead, owner, score, tier)[0]
        if self.store is not None:
            self.store.upsert_crm_record(
                {
                    "crm_id": crm_id,
                    "external_id": ext_id,
                    "email": lead["email"],
                    "name": lead.get("name"),
                    "company": lead.get("company"),
                    "owner": owner,
                    "score": score,
                    "tier": tier,
                    "sources": [lead["source"]],
                }
            )
        return crm_id, True


class WebhookCRM:
    """Generic JSON webhook CRM adapter (works with Pipedrive, Zoho, Airtable, Make, Zapier)."""

    def __init__(self, webhook_url, api_key=None, store=None, timeout=5.0):
        self.webhook_url = webhook_url
        self.api_key = api_key
        self.store = store
        self.timeout = timeout
        self._cache = MockCRM(store=store)

    def find_by_email(self, email):
        return self._cache.find_by_email(email)

    def upsert(self, lead, owner, score, tier):
        payload = {"lead": lead, "owner": owner, "score": score, "tier": tier}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            self.webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status >= 400:
                    raise ConnectionError(f"Webhook CRM HTTP {resp.status}")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
            raise ConnectionError(f"Webhook CRM failed: {e}") from e
        return self._cache.upsert(lead, owner, score, tier)


def create_crm(seed=None, store=None):
    provider = os.getenv("CRM_PROVIDER", "mock").strip().lower()
    api_key = os.getenv("HUBSPOT_ACCESS_TOKEN") or os.getenv("CRM_API_KEY") or ""
    webhook_url = os.getenv("CRM_WEBHOOK_URL") or ""
    if provider == "hubspot" and api_key:
        return HubSpotCRM(api_key, store=store)
    if provider == "webhook" and webhook_url:
        return WebhookCRM(webhook_url, api_key=api_key or None, store=store)
    return MockCRM(seed=seed, store=store)
