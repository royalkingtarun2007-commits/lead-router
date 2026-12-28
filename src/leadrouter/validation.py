"""Stage 2a: email / domain / phone checks."""
import re

EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@([a-z0-9-]+\.)+[a-z]{2,}$")


def validate(lead, free_domains):
    errors, warnings = [], []
    email = lead.get("email")
    if not email:
        errors.append("missing_email")
    elif not EMAIL_RE.match(email):
        errors.append("invalid_email")
    if not lead.get("name"):
        warnings.append("missing_name")

    lead["phone_valid"] = False
    if lead.get("phone"):
        digits = re.sub(r"\D", "", lead["phone"])
        if 7 <= len(digits) <= 15:
            lead["phone_valid"] = True
        else:
            warnings.append("invalid_phone")

    email_domain = email.split("@")[1] if email and not errors else None
    lead["free_email"] = bool(email_domain and email_domain in free_domains)
    if not lead.get("domain") and email_domain and not lead["free_email"]:
        lead["domain"] = email_domain
    if not lead.get("domain"):
        warnings.append("missing_domain")
    return errors, warnings
