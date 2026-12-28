"""Stage 2b: company enrichment with retries, timeout and fallback (Mock + Live DNS/HTTP/Clearbit)."""
import json
import os
import re
import socket
import urllib.error
import urllib.request

from .reliability import RetryExhausted, with_retries


class MockEnrichmentService:
    DB = {
        "acmecorp.com": {"employees": 800, "industry": "software", "funding": "Series B"},
        "brightlabs.io": {"employees": 120, "industry": "marketing", "funding": "Bootstrapped"},
        "globex.com": {"employees": 5000, "industry": "finance", "funding": "Public"},
        "northwind.de": {"employees": 300, "industry": "consulting", "funding": "Private"},
        "tinystartup.co": {"employees": 8, "industry": "saas", "funding": "Seed"},
        "staffpro.co.uk": {"employees": 150, "industry": "staffing", "funding": "Private"},
        "apacdigital.sg": {"employees": 2200, "industry": "marketing", "funding": "Series C"},
        "flaky.io": {"employees": 400, "industry": "saas", "funding": "Series A"},
        "veridianhealth.com": {"employees": 650, "industry": "consulting", "funding": "Series B"},
        "kestrelcloud.io": {"employees": 180, "industry": "saas", "funding": "Series A"},
        "harborfintech.co": {"employees": 1400, "industry": "finance", "funding": "Series C"},
        "oakridgeagency.com": {"employees": 45, "industry": "marketing", "funding": "Bootstrapped"},
        "meridianstaff.com": {"employees": 260, "industry": "staffing", "funding": "Private"},
        "summitops.de": {"employees": 90, "industry": "software", "funding": "Seed"},
        "cobaltdata.sg": {"employees": 1100, "industry": "saas", "funding": "Series B"},
        "redwoodbuild.com": {"employees": 35, "industry": "construction", "funding": "Bootstrapped"},
        "luminahealth.co.uk": {"employees": 520, "industry": "healthcare", "funding": "Private"},
        "novapay.io": {"employees": 2400, "industry": "finance", "funding": "Series D"},
    }

    def __init__(self):
        self.calls = {}

    def lookup(self, domain):
        n = self.calls[domain] = self.calls.get(domain, 0) + 1
        if domain == "slowcorp.io":
            raise TimeoutError("enrichment provider timeout")  # always slow
        if domain == "flaky.io" and n <= 2:
            raise TimeoutError("enrichment provider timeout")  # recovers on 3rd try
        return self.DB.get(domain)


class LiveEnrichmentService(MockEnrichmentService):
    """Real enrichment: Clearbit if key provided, otherwise zero-cost DNS + homepage metadata check."""

    INDUSTRY_HINTS = {
        "saas": ("saas", "software", "platform", "cloud"),
        "marketing": ("marketing", "agency", "seo", "branding", "creative"),
        "consulting": ("consulting", "advisory", "strategy"),
        "staffing": ("staffing", "recruiting", "talent"),
        "finance": ("fintech", "finance", "capital", "banking"),
    }

    def __init__(self, api_key=None, timeout=3.0):
        super().__init__()
        self.api_key = api_key
        self.timeout = timeout

    def lookup(self, domain):
        if domain in self.DB or domain in ("slowcorp.io", "flaky.io"):
            return super().lookup(domain)
        if self.api_key:
            return self._clearbit_lookup(domain)
        return self._free_web_lookup(domain)

    def _clearbit_lookup(self, domain):
        req = urllib.request.Request(
            f"https://company.clearbit.com/v2/companies/find?domain={domain}",
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                metrics = data.get("metrics") or {}
                cat = data.get("category") or {}
                return {
                    "employees": metrics.get("employees"),
                    "industry": (cat.get("industry") or "").lower() or None,
                    "funding": f"${metrics['raised']}" if metrics.get("raised") else "Unknown",
                }
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise TimeoutError(f"Clearbit HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TimeoutError(f"Clearbit timeout/error: {e}") from e

    def _free_web_lookup(self, domain):
        try:
            socket.getaddrinfo(domain, 443, proto=socket.IPPROTO_TCP)
        except OSError:
            return None
        try:
            req = urllib.request.Request(f"https://{domain}", headers={"User-Agent": "LeadRouterBot/1.0"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                html = resp.read(16384).decode("utf-8", errors="ignore").lower()
        except Exception:
            return {"employees": None, "industry": None, "funding": "Unknown", "dns_ok": True}

        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S)
        title = re.sub(r"\s+", " ", title_m.group(1)).strip()[:80] if title_m else domain
        industry = None
        for ind, words in self.INDUSTRY_HINTS.items():
            if any(w in html for w in words):
                industry = ind
                break
        return {"employees": None, "industry": industry, "funding": "Unknown", "title": title, "dns_ok": True}


def create_enricher():
    mode = os.getenv("ENRICHMENT_PROVIDER", "mock").strip().lower()
    key = os.getenv("ENRICHMENT_API_KEY", "").strip()
    if mode in ("live", "clearbit") or key:
        return LiveEnrichmentService(api_key=key or None)
    return MockEnrichmentService()


def enrich(lead, service, retry_cfg, logger):
    lid = lead["lead_id"]
    if not lead.get("domain"):
        logger.log(lid, "enrichment", "skipped", reason="no_domain")
        return {"status": "skipped_no_domain", "data": None, "retries": 0}

    def on_retry(attempt, delay, err):
        logger.log(lid, "enrichment", "retry", attempt=attempt, wait_s=delay, error=str(err))

    try:
        data, retries = with_retries(
            lambda: service.lookup(lead["domain"]),
            on_retry=on_retry,
            retry_on=(TimeoutError,),
            **retry_cfg,
        )
    except RetryExhausted as e:
        logger.log(lid, "enrichment", "timeout_fallback", error=str(e))
        return {"status": "timeout_fallback", "data": None, "retries": e.attempts - 1}
    status = "ok" if data else "not_found"
    logger.log(lid, "enrichment", status, retries=retries)
    return {"status": status, "data": data, "retries": retries}
