"""Email integrations: tailored template drafter + Resend/SMTP real sender."""
from email.message import EmailMessage
import json
import os
import smtplib
import urllib.error
import urllib.request


class MockEmail:
    def __init__(self, template_dir, out_dir, store=None):
        self.template_dir = template_dir
        self.out_dir = os.path.join(out_dir, "email_drafts")
        self.store = store
        os.makedirs(self.out_dir, exist_ok=True)

    def _render(self, lead, tier, owner):
        with open(os.path.join(self.template_dir, f"{tier}.txt"), encoding="utf-8") as f:
            tpl = f.read()
        first = (lead.get("name") or "there").split()[0]
        body = tpl.format(
            name=first,
            company=lead.get("company") or "your company",
            owner=owner or "our team",
            source=lead.get("source") or "your inquiry",
        )
        subject = f"Following up on your inquiry — {lead.get('company') or 'Northlight Digital'}"
        lines = body.splitlines()
        if lines and lines[0].lower().startswith("subject:"):
            subject = lines[0].split(":", 1)[1].strip()
            body = "\n".join(lines[1:]).lstrip()
        return subject, body

    def draft(self, lead, tier, owner):
        subject, body = self._render(lead, tier, owner)
        with open(os.path.join(self.out_dir, f"{lead['lead_id']}.txt"), "w", encoding="utf-8") as f:
            f.write(f"To: {lead['email']}\n\n{body}")
        if self.store is not None:
            self.store.save_email_draft(lead["lead_id"], lead["email"], subject, body, mode="draft", sent=False)
        return "draft_saved"


class ResendEmail(MockEmail):
    """Uses Resend API when EMAIL_MODE=send and RESEND_API_KEY is configured."""

    def __init__(self, template_dir, out_dir, api_key, from_email, send=False, store=None):
        super().__init__(template_dir, out_dir, store=store)
        self.api_key = api_key
        self.from_email = from_email
        self.send = send

    def draft(self, lead, tier, owner):
        subject, body = self._render(lead, tier, owner)
        with open(os.path.join(self.out_dir, f"{lead['lead_id']}.txt"), "w", encoding="utf-8") as f:
            f.write(f"To: {lead['email']}\nSubject: {subject}\n\n{body}")
        if not self.send:
            if self.store is not None:
                self.store.save_email_draft(lead["lead_id"], lead["email"], subject, body, mode="draft", sent=False)
            return "draft_saved"

        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=json.dumps(
                {
                    "from": self.from_email,
                    "to": [lead["email"]],
                    "subject": subject,
                    "text": body,
                }
            ).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                sent = 200 <= resp.status < 300
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            sent = False
        if self.store is not None:
            self.store.save_email_draft(lead["lead_id"], lead["email"], subject, body, mode="send", sent=sent)
        return "sent" if sent else "send_failed_draft_saved"


class SMTPEmail(MockEmail):
    """Standard SMTP sender when EMAIL_PROVIDER=smtp and EMAIL_MODE=send."""

    def __init__(self, template_dir, out_dir, host, port, user, password, from_email, send=False, store=None):
        super().__init__(template_dir, out_dir, store=store)
        self.host, self.port = host, int(port)
        self.user, self.password = user, password
        self.from_email = from_email
        self.send = send

    def draft(self, lead, tier, owner):
        subject, body = self._render(lead, tier, owner)
        with open(os.path.join(self.out_dir, f"{lead['lead_id']}.txt"), "w", encoding="utf-8") as f:
            f.write(f"To: {lead['email']}\nSubject: {subject}\n\n{body}")
        if not self.send:
            if self.store is not None:
                self.store.save_email_draft(lead["lead_id"], lead["email"], subject, body, mode="draft", sent=False)
            return "draft_saved"
        msg = EmailMessage()
        msg["From"] = self.from_email
        msg["To"] = lead["email"]
        msg["Subject"] = subject
        msg.set_content(body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=5.0) as s:
                s.starttls()
                if self.user and self.password:
                    s.login(self.user, self.password)
                s.send_message(msg)
            sent = True
        except Exception:
            sent = False
        if self.store is not None:
            self.store.save_email_draft(lead["lead_id"], lead["email"], subject, body, mode="send", sent=sent)
        return "sent" if sent else "send_failed_draft_saved"


def create_email(template_dir, out_dir, store=None):
    provider = os.getenv("EMAIL_PROVIDER", "mock").strip().lower()
    send = os.getenv("EMAIL_MODE", "draft").strip().lower() == "send"
    from_email = os.getenv("EMAIL_FROM", "onboarding@example.com")
    if provider == "resend" and os.getenv("RESEND_API_KEY"):
        return ResendEmail(template_dir, out_dir, os.getenv("RESEND_API_KEY"), from_email, send=send, store=store)
    if provider == "smtp" and os.getenv("SMTP_HOST"):
        return SMTPEmail(
            template_dir,
            out_dir,
            os.getenv("SMTP_HOST"),
            os.getenv("SMTP_PORT", "587"),
            os.getenv("SMTP_USER", ""),
            os.getenv("SMTP_PASS", ""),
            from_email,
            send=send,
            store=store,
        )
    return MockEmail(template_dir, out_dir, store=store)
