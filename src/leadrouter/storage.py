"""Thread-safe SQLite persistence for live operations, demos, SLA timers, and DLQ replay."""
import json
import os
import sqlite3
import threading
import time


class LeadStore:
    """Persists idempotency keys, leads, CRM cache, Slack alerts, email drafts, DLQ, and audit logs."""

    def __init__(self, db_path):
        self.db_path = db_path
        if db_path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY,
                    lead_id TEXT,
                    created_at REAL
                );
                CREATE TABLE IF NOT EXISTS leads (
                    lead_id TEXT PRIMARY KEY,
                    idempotency_key TEXT,
                    source TEXT,
                    name TEXT,
                    email TEXT,
                    company TEXT,
                    domain TEXT,
                    phone TEXT,
                    region TEXT,
                    message TEXT,
                    status TEXT,
                    enrichment TEXT,
                    enrichment_data_json TEXT,
                    score INTEGER,
                    breakdown_json TEXT,
                    intent_json TEXT,
                    tier TEXT,
                    owner TEXT,
                    crm_id TEXT,
                    slack TEXT,
                    email_status TEXT,
                    review_flag INTEGER DEFAULT 0,
                    review_status TEXT DEFAULT 'none',
                    sla TEXT,
                    sla_deadline_ts REAL,
                    claimed_at REAL,
                    claimed_by TEXT,
                    retries INTEGER DEFAULT 0,
                    latency_ms REAL DEFAULT 0,
                    note TEXT,
                    raw_json TEXT,
                    created_at REAL,
                    updated_at REAL
                );
                CREATE TABLE IF NOT EXISTS crm_records (
                    email TEXT PRIMARY KEY,
                    crm_id TEXT,
                    name TEXT,
                    company TEXT,
                    owner TEXT,
                    score INTEGER,
                    tier TEXT,
                    sources_json TEXT,
                    external_id TEXT,
                    updated_at REAL
                );
                CREATE TABLE IF NOT EXISTS slack_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel TEXT,
                    lead_id TEXT,
                    text TEXT,
                    actions_json TEXT,
                    status TEXT DEFAULT 'open',
                    claimed_by TEXT,
                    created_at REAL
                );
                CREATE TABLE IF NOT EXISTS email_drafts (
                    lead_id TEXT PRIMARY KEY,
                    to_email TEXT,
                    subject TEXT,
                    body TEXT,
                    mode TEXT DEFAULT 'draft',
                    sent INTEGER DEFAULT 0,
                    created_at REAL
                );
                CREATE TABLE IF NOT EXISTS dlq_items (
                    lead_id TEXT PRIMARY KEY,
                    step TEXT,
                    error TEXT,
                    payload_json TEXT,
                    raw_json TEXT,
                    status TEXT DEFAULT 'pending',
                    attempts INTEGER DEFAULT 1,
                    created_at REAL,
                    resolved_at REAL
                );
                CREATE TABLE IF NOT EXISTS router_loads (
                    owner TEXT PRIMARY KEY,
                    load_count INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL,
                    lead_id TEXT,
                    step TEXT,
                    status TEXT,
                    extra_json TEXT
                );
                """
            )
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def reset_all(self):
        """Clear operational tables for a fresh demo replay."""
        with self._lock:
            for tbl in (
                "idempotency_keys",
                "leads",
                "crm_records",
                "slack_messages",
                "email_drafts",
                "dlq_items",
                "router_loads",
                "events",
            ):
                self._conn.execute(f"DELETE FROM {tbl}")
            self._conn.commit()

    # --- Idempotency ---
    def check_and_add_key(self, key, lead_id=None):
        with self._lock:
            cur = self._conn.execute("SELECT 1 FROM idempotency_keys WHERE key = ?", (key,))
            if cur.fetchone():
                return False
            self._conn.execute(
                "INSERT INTO idempotency_keys (key, lead_id, created_at) VALUES (?, ?, ?)",
                (key, lead_id, time.time()),
            )
            self._conn.commit()
            return True

    # --- Router Load ---
    def get_loads(self):
        with self._lock:
            rows = self._conn.execute("SELECT owner, load_count FROM router_loads").fetchall()
            return {r["owner"]: r["load_count"] for r in rows}

    def set_load(self, owner, count):
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO router_loads (owner, load_count) VALUES (?, ?)
                ON CONFLICT(owner) DO UPDATE SET load_count = excluded.load_count
                """,
                (owner, max(0, int(count))),
            )
            self._conn.commit()

    # --- CRM ---
    def find_crm_by_email(self, email):
        with self._lock:
            row = self._conn.execute("SELECT * FROM crm_records WHERE email = ?", (email,)).fetchone()
            if not row:
                return None
            return {
                "crm_id": row["crm_id"],
                "email": row["email"],
                "name": row["name"],
                "company": row["company"],
                "owner": row["owner"],
                "score": row["score"],
                "tier": row["tier"],
                "sources": json.loads(row["sources_json"] or "[]"),
                "external_id": row["external_id"],
            }

    def next_crm_number(self):
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM crm_records").fetchone()
            return (row["c"] if row else 0) + 1

    def upsert_crm_record(self, rec):
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO crm_records (email, crm_id, name, company, owner, score, tier, sources_json, external_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(email) DO UPDATE SET
                    crm_id = excluded.crm_id,
                    name = COALESCE(excluded.name, crm_records.name),
                    company = COALESCE(excluded.company, crm_records.company),
                    owner = COALESCE(excluded.owner, crm_records.owner),
                    score = excluded.score,
                    tier = excluded.tier,
                    sources_json = excluded.sources_json,
                    external_id = COALESCE(excluded.external_id, crm_records.external_id),
                    updated_at = excluded.updated_at
                """,
                (
                    rec["email"],
                    rec["crm_id"],
                    rec.get("name"),
                    rec.get("company"),
                    rec.get("owner"),
                    rec.get("score"),
                    rec.get("tier"),
                    json.dumps(rec.get("sources") or []),
                    rec.get("external_id"),
                    time.time(),
                ),
            )
            self._conn.commit()

    def list_crm_records(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM crm_records ORDER BY crm_id ASC").fetchall()
            return [
                {
                    "crm_id": r["crm_id"],
                    "email": r["email"],
                    "name": r["name"],
                    "company": r["company"],
                    "owner": r["owner"],
                    "score": r["score"],
                    "tier": r["tier"],
                    "sources": json.loads(r["sources_json"] or "[]"),
                    "external_id": r["external_id"],
                }
                for r in rows
            ]

    # --- Slack ---
    def add_slack_message(self, channel, lead_id, text, actions, status="open", claimed_by=None):
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO slack_messages (channel, lead_id, text, actions_json, status, claimed_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (channel, lead_id, text, json.dumps(actions), status, claimed_by, time.time()),
            )
            self._conn.commit()

    def list_slack_messages(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM slack_messages ORDER BY id DESC").fetchall()
            return [
                {
                    "id": r["id"],
                    "channel": r["channel"],
                    "lead_id": r["lead_id"],
                    "text": r["text"],
                    "actions": json.loads(r["actions_json"] or "[]"),
                    "status": r["status"],
                    "claimed_by": r["claimed_by"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def claim_slack_lead(self, lead_id, claimed_by):
        with self._lock:
            now = time.time()
            self._conn.execute(
                "UPDATE slack_messages SET status = 'claimed', claimed_by = ? WHERE lead_id = ?",
                (claimed_by, lead_id),
            )
            self._conn.execute(
                """
                UPDATE leads
                SET sla = CASE WHEN sla = 'escalated' THEN 'escalated' ELSE 'met' END,
                    claimed_at = COALESCE(claimed_at, ?),
                    claimed_by = COALESCE(claimed_by, ?),
                    updated_at = ?
                WHERE lead_id = ?
                """,
                (now, claimed_by, now, lead_id),
            )
            self._conn.commit()

    def update_slack_status(self, lead_id, new_status):
        with self._lock:
            self._conn.execute(
                "UPDATE slack_messages SET status = ? WHERE lead_id = ?",
                (new_status, lead_id),
            )
            self._conn.commit()

    # --- Email drafts ---
    def save_email_draft(self, lead_id, to_email, subject, body, mode="draft", sent=False):
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO email_drafts (lead_id, to_email, subject, body, mode, sent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lead_id) DO UPDATE SET
                    to_email = excluded.to_email,
                    subject = excluded.subject,
                    body = excluded.body,
                    mode = excluded.mode,
                    sent = excluded.sent,
                    created_at = excluded.created_at
                """,
                (lead_id, to_email, subject, body, mode, 1 if sent else 0, time.time()),
            )
            self._conn.commit()

    def get_email_draft(self, lead_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM email_drafts WHERE lead_id = ?", (lead_id,)).fetchone()
            return dict(row) if row else None

    def mark_email_sent(self, lead_id, subject=None, body=None, sent=True):
        with self._lock:
            row = self._conn.execute("SELECT * FROM email_drafts WHERE lead_id = ?", (lead_id,)).fetchone()
            if not row:
                return None
            new_subj = subject if subject is not None else row["subject"]
            new_body = body if body is not None else row["body"]
            self._conn.execute(
                "UPDATE email_drafts SET subject = ?, body = ?, mode = 'send', sent = ? WHERE lead_id = ?",
                (new_subj, new_body, 1 if sent else 0, lead_id),
            )
            self._conn.execute(
                "UPDATE leads SET email_status = ?, updated_at = ? WHERE lead_id = ?",
                ("sent" if sent else "draft_saved", time.time(), lead_id),
            )
            self._conn.commit()
            return self.get_email_draft(lead_id)

    def list_email_drafts(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM email_drafts ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    # --- DLQ ---
    def add_dlq(self, lead_id, step, error, payload, raw=None):
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dlq_items (lead_id, step, error, payload_json, raw_json, status, attempts, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', 1, ?)
                ON CONFLICT(lead_id) DO UPDATE SET
                    step = excluded.step,
                    error = excluded.error,
                    payload_json = excluded.payload_json,
                    raw_json = COALESCE(excluded.raw_json, dlq_items.raw_json),
                    status = 'pending',
                    attempts = dlq_items.attempts + 1
                """,
                (lead_id, step, str(error), json.dumps(payload), json.dumps(raw) if raw else None, time.time()),
            )
            self._conn.commit()

    def resolve_dlq(self, lead_id):
        with self._lock:
            self._conn.execute(
                "UPDATE dlq_items SET status = 'resolved', resolved_at = ? WHERE lead_id = ?",
                (time.time(), lead_id),
            )
            self._conn.commit()

    def list_dlq(self, include_resolved=True):
        with self._lock:
            q = "SELECT * FROM dlq_items" + ("" if include_resolved else " WHERE status = 'pending'") + " ORDER BY created_at DESC"
            rows = self._conn.execute(q).fetchall()
            out = []
            for r in rows:
                out.append(
                    {
                        "lead_id": r["lead_id"],
                        "step": r["step"],
                        "error": r["error"],
                        "payload": json.loads(r["payload_json"] or "{}"),
                        "raw": json.loads(r["raw_json"]) if r["raw_json"] else None,
                        "status": r["status"],
                        "attempts": r["attempts"],
                        "created_at": r["created_at"],
                        "resolved_at": r["resolved_at"],
                    }
                )
            return out

    # --- Leads ---
    def save_lead_result(self, rec, lead=None, breakdown=None, intent=None, enrichment_data=None, raw=None, sla_deadline_ts=None):
        now = time.time()
        lead = lead or {}
        review_status = "pending" if rec.get("review_flag") else "none"
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO leads (
                    lead_id, idempotency_key, source, name, email, company, domain, phone, region, message,
                    status, enrichment, enrichment_data_json, score, breakdown_json, intent_json, tier, owner,
                    crm_id, slack, email_status, review_flag, review_status, sla, sla_deadline_ts,
                    retries, latency_ms, note, raw_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lead_id) DO UPDATE SET
                    status = excluded.status,
                    enrichment = excluded.enrichment,
                    enrichment_data_json = excluded.enrichment_data_json,
                    score = excluded.score,
                    breakdown_json = excluded.breakdown_json,
                    intent_json = excluded.intent_json,
                    tier = excluded.tier,
                    owner = excluded.owner,
                    crm_id = excluded.crm_id,
                    slack = excluded.slack,
                    email_status = excluded.email_status,
                    review_flag = excluded.review_flag,
                    review_status = excluded.review_status,
                    sla = excluded.sla,
                    sla_deadline_ts = COALESCE(excluded.sla_deadline_ts, leads.sla_deadline_ts),
                    retries = excluded.retries,
                    latency_ms = excluded.latency_ms,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (
                    rec["lead_id"],
                    lead.get("idempotency_key"),
                    rec.get("source"),
                    lead.get("name"),
                    lead.get("email"),
                    lead.get("company"),
                    lead.get("domain"),
                    lead.get("phone"),
                    lead.get("region"),
                    lead.get("message"),
                    rec.get("status"),
                    rec.get("enrichment"),
                    json.dumps(enrichment_data) if enrichment_data else None,
                    rec.get("score"),
                    json.dumps(breakdown) if breakdown else None,
                    json.dumps(intent) if intent else None,
                    rec.get("tier"),
                    rec.get("owner"),
                    rec.get("crm_id"),
                    rec.get("slack"),
                    rec.get("email"),
                    1 if rec.get("review_flag") else 0,
                    review_status,
                    rec.get("sla"),
                    sla_deadline_ts,
                    rec.get("retries", 0),
                    rec.get("latency_ms", 0),
                    rec.get("note", ""),
                    json.dumps(raw) if raw is not None else None,
                    now,
                    now,
                ),
            )
            self._conn.commit()

    def get_lead(self, lead_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM leads WHERE lead_id = ?", (lead_id,)).fetchone()
            return self._row_to_lead(row) if row else None

    def list_leads(self, limit=200):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM leads ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
            return [self._row_to_lead(r) for r in rows]

    def _row_to_lead(self, r):
        return {
            "lead_id": r["lead_id"],
            "idempotency_key": r["idempotency_key"],
            "source": r["source"],
            "name": r["name"],
            "email": r["email"],
            "company": r["company"],
            "domain": r["domain"],
            "phone": r["phone"],
            "region": r["region"],
            "message": r["message"],
            "status": r["status"],
            "enrichment": r["enrichment"],
            "enrichment_data": json.loads(r["enrichment_data_json"]) if r["enrichment_data_json"] else None,
            "score": r["score"],
            "breakdown": json.loads(r["breakdown_json"]) if r["breakdown_json"] else None,
            "intent": json.loads(r["intent_json"]) if r["intent_json"] else None,
            "tier": r["tier"],
            "owner": r["owner"],
            "crm_id": r["crm_id"],
            "slack": r["slack"],
            "email_status": r["email_status"],
            "review_flag": bool(r["review_flag"]),
            "review_status": r["review_status"],
            "sla": r["sla"],
            "sla_deadline_ts": r["sla_deadline_ts"],
            "claimed_at": r["claimed_at"],
            "claimed_by": r["claimed_by"],
            "retries": r["retries"],
            "latency_ms": r["latency_ms"],
            "note": r["note"],
            "raw": json.loads(r["raw_json"]) if r["raw_json"] else None,
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def approve_review(self, lead_id, new_tier=None, new_owner=None):
        with self._lock:
            now = time.time()
            row = self._conn.execute("SELECT tier, owner FROM leads WHERE lead_id = ?", (lead_id,)).fetchone()
            if not row:
                return None
            tier = new_tier or row["tier"]
            owner = new_owner or row["owner"]
            self._conn.execute(
                """
                UPDATE leads SET tier = ?, owner = ?, review_status = 'approved', review_flag = 0, updated_at = ?
                WHERE lead_id = ?
                """,
                (tier, owner, now, lead_id),
            )
            self._conn.commit()
            return self.get_lead(lead_id)

    def find_expired_unclaimed_leads(self, now=None):
        now = now or time.time()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM leads
                WHERE sla = 'pending' AND claimed_at IS NULL AND sla_deadline_ts IS NOT NULL AND sla_deadline_ts <= ?
                """,
                (now,),
            ).fetchall()
            return [self._row_to_lead(r) for r in rows]

    def mark_sla_escalated(self, lead_id, manager):
        with self._lock:
            self._conn.execute(
                "UPDATE leads SET sla = 'escalated', owner = ?, updated_at = ? WHERE lead_id = ?",
                (manager, time.time(), lead_id),
            )
            self._conn.commit()

    def force_sla_expired(self, lead_id):
        with self._lock:
            self._conn.execute(
                "UPDATE leads SET sla = 'pending', claimed_at = NULL, sla_deadline_ts = ? WHERE lead_id = ?",
                (time.time() - 5, lead_id),
            )
            self._conn.commit()

    # --- Events ---
    def add_event(self, ts, lead_id, step, status, extra=None):
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (ts, lead_id, step, status, extra_json) VALUES (?, ?, ?, ?, ?)",
                (ts, lead_id, step, status, json.dumps(extra or {})),
            )
            self._conn.commit()

    def list_events(self, limit=250):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                extra = json.loads(r["extra_json"] or "{}")
                out.append({"ts": r["ts"], "lead_id": r["lead_id"], "step": r["step"], "status": r["status"], **extra})
            return out
