"""Slack integrations: Mock/SQLite interactive alerts + real Slack Incoming Webhook / Block Kit."""
import json
import os
import urllib.error
import urllib.request


class MockSlack:
    def __init__(self, store=None):
        self.messages = []
        self.store = store

    def alert(self, lead, tier, score, owner, flags):
        text = (
            f"New {tier.upper()} lead: {lead.get('name') or 'Unknown'} "
            f"({lead.get('company') or 'n/a'}) | score {score} | owner {owner}"
        )
        if flags:
            text += " | " + ", ".join(flags)
        actions = ["Claim", "Update status"]
        msg = {"channel": "#new-leads", "lead_id": lead["lead_id"], "text": text, "actions": actions}
        self.messages.append(msg)
        if self.store is not None:
            self.store.add_slack_message("#new-leads", lead["lead_id"], text, actions)
        return "posted"

    def escalate(self, lead, manager, limit_min):
        text = (
            f"SLA ESCALATION: {lead.get('name') or 'Unknown'} ({lead.get('company') or 'n/a'}) "
            f"unclaimed past {limit_min}m SLA -> reassigned to {manager}"
        )
        actions = ["Claim", "Update status"]
        msg = {"channel": "#new-leads", "lead_id": lead["lead_id"], "text": text, "actions": actions}
        self.messages.append(msg)
        if self.store is not None:
            self.store.add_slack_message("#new-leads", lead["lead_id"], text, actions, status="escalated")
        return "posted"


class WebhookSlack(MockSlack):
    """Posts Block Kit cards to a real Slack Incoming Webhook while mirroring to local store."""

    def __init__(self, webhook_url, store=None, timeout=5.0):
        super().__init__(store=store)
        self.webhook_url = webhook_url
        self.timeout = timeout

    def _post_webhook(self, payload):
        req = urllib.request.Request(
            self.webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            return False

    def alert(self, lead, tier, score, owner, flags):
        super().alert(lead, tier, score, owner, flags)
        badge = " | ".join(flags) if flags else "Ready for outreach"
        blocks = [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"New {tier.upper()} Lead: {lead.get('company') or lead.get('name') or 'Inbound'}"},
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Contact:*\n{lead.get('name') or 'Unknown'} ({lead.get('email')})"},
                    {"type": "mrkdwn", "text": f"*Score / Tier:*\n{score}/100 ({tier})"},
                    {"type": "mrkdwn", "text": f"*Owner:*\n{owner}"},
                    {"type": "mrkdwn", "text": f"*Source / Flags:*\n{lead.get('source')} — {badge}"},
                ],
            },
            {
                "type": "actions",
                "elements": [
                    {"type": "button", "text": {"type": "plain_text", "text": "Claim Lead"}, "style": "primary", "action_id": "claim_lead", "value": lead["lead_id"]},
                    {"type": "button", "text": {"type": "plain_text", "text": "Mark Qualified"}, "action_id": "qualify_lead", "value": lead["lead_id"]},
                ],
            },
        ]
        ok = self._post_webhook({"text": f"New {tier} lead assigned to {owner}", "blocks": blocks})
        return "posted" if ok else "webhook_failed"


def create_slack(store=None):
    webhook_url = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if webhook_url:
        return WebhookSlack(webhook_url, store=store)
    return MockSlack(store=store)
