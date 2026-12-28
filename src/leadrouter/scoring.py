"""Stage 3: deterministic 0-100 score + optional LLM intent pass (PII-redacted) + tiering."""
import json
import os
import urllib.error
import urllib.request


def rule_score(lead, enrich_data, cfg):
    pts = {}
    size = (enrich_data or {}).get("employees")
    if size is None:
        pts["company_size"] = cfg["unknown_size_points"]
    else:
        pts["company_size"] = next((t["pts"] for t in cfg["size_points"] if size >= t["min"]), 0)
    pts["email_quality"] = 0 if lead.get("free_email") else cfg["corporate_email_points"]
    pts["phone"] = cfg["valid_phone_points"] if lead.get("phone_valid") else 0
    pts["source"] = cfg["source_points"].get(lead["source"], 0)
    industry = (enrich_data or {}).get("industry")
    pts["industry_fit"] = cfg["industry_points"] if industry in cfg["target_industries"] else 0
    msg = (lead.get("message") or "").lower()
    pos = min(sum(v for k, v in cfg["intent_positive"].items() if k in msg), cfg["intent_cap"])
    neg = sum(v for k, v in cfg["intent_negative"].items() if k in msg)
    pts["intent"] = pos + neg
    spam = any(t in msg for t in cfg["spam_terms"])
    if spam:
        pts["spam_penalty"] = cfg["spam_penalty"]
    total = max(0, min(100, sum(pts.values())))
    return total, pts, spam


def classify(score, lead, cfg):
    if lead.get("domain") in cfg.get("vip_domains", []) or score >= cfg["tiers"]["enterprise"]:
        return "enterprise"
    return "mid_market" if score >= cfg["tiers"]["mid_market"] else "nurture"


def mock_intent(redacted_message, cfg):
    """Deterministic fallback intent classifier. Receives PII-redacted text only."""
    m = redacted_message.lower()
    pos = sum(1 for k in cfg["intent_positive"] if k in m)
    if any(k in m for k in cfg["intent_negative"]):
        return {"intent": "low", "confidence": 0.8, "engine": "rules"}
    if pos >= 2:
        return {"intent": "high", "confidence": 0.9, "engine": "rules"}
    if pos == 1:
        return {"intent": "medium", "confidence": 0.7, "engine": "rules"}
    if len(m) < 40:
        return {"intent": "low", "confidence": 0.5, "engine": "rules"}
    return {"intent": "medium", "confidence": 0.5, "engine": "rules"}  # ambiguous -> human review


def llm_intent(redacted_message, cfg):
    """Optional real LLM intent pass (OpenAI or Gemini) strictly using PII-redacted text."""
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key or not redacted_message.strip():
        return mock_intent(redacted_message, cfg)

    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower()
    prompt = (
        "Classify buyer purchase intent from this PII-redacted inquiry message. "
        'Reply ONLY with JSON: {"intent": "high"|"medium"|"low", "confidence": 0.0-1.0, "summary": "short phrase"}.\n\n'
        f"Message: {redacted_message[:1200]}"
    )
    try:
        if provider == "gemini":
            model = os.getenv("LLM_MODEL", "gemini-2.0-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}}
            req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                txt = raw["candidates"][0]["content"]["parts"][0]["text"]
        else:
            model = os.getenv("LLM_MODEL", "gpt-4o-mini")
            body = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "temperature": 0,
            }
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                txt = raw["choices"][0]["message"]["content"]

        parsed = json.loads(txt)
        intent = parsed.get("intent", "medium")
        conf = float(parsed.get("confidence", 0.5))
        return {"intent": intent, "confidence": round(max(0.0, min(1.0, conf)), 2), "summary": parsed.get("summary", ""), "engine": provider}
    except Exception:
        return mock_intent(redacted_message, cfg)
