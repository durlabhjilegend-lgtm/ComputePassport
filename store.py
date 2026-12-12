"""SQLite storage shared by the dashboard, billing runner and webhook receiver."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from compute_passport import ROOT, canonical


class Store:
    def __init__(self, path=None):
        self.path = Path(path or os.environ.get("CP_DB_PATH") or ROOT / "data" / "passport.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS passports (
                    id TEXT PRIMARY KEY, document TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS attacks (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, passport_id TEXT NOT NULL
                    REFERENCES passports(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS billing (
                    passport_id TEXT PRIMARY KEY REFERENCES passports(id), document TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS webhooks (
                    id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    stripe_created INTEGER NOT NULL, received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS compute_instances (
                    id TEXT PRIMARY KEY, started_at TEXT NOT NULL, terminated_at TEXT
                );
                CREATE TABLE IF NOT EXISTS compute_runs (
                    id TEXT PRIMARY KEY, instance_id TEXT NOT NULL REFERENCES compute_instances(id),
                    started_at TEXT NOT NULL, document TEXT NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def billing_lock(self):
        # Keep a separate SQLite write lock so each remote result can checkpoint independently.
        db = sqlite3.connect(f"{self.path}.billing-lock", timeout=3)
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            db.close()
            raise RuntimeError("A billing operation is already running. Retry after it completes.") from exc
        try:
            yield
        finally:
            db.close()

    def save_passport(self, report, attack=None):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO passports(id, document) VALUES (?, ?)",
                       (report["passport_id"], canonical(report).decode()))
            if attack:
                db.execute("INSERT INTO attacks(name, passport_id) VALUES (?, ?)", (attack, report["passport_id"]))

    def read_passport(self, passport_id):
        with self.connect() as db:
            row = db.execute("SELECT document FROM passports WHERE id = ?", (passport_id,)).fetchone()
        return json.loads(row["document"]) if row else None

    def attacks(self):
        with self.connect() as db:
            rows = db.execute("SELECT name, passport_id, created_at FROM attacks ORDER BY id DESC LIMIT 30")
            return [dict(row) for row in rows]

    def billing(self, passport_id):
        with self.connect() as db:
            row = db.execute("SELECT document FROM billing WHERE passport_id = ?", (passport_id,)).fetchone()
        return json.loads(row["document"]) if row else {}

    def save_billing(self, passport_id, state):
        with self.connect() as db:
            db.execute("""
                INSERT INTO billing(passport_id, document) VALUES (?, ?)
                ON CONFLICT(passport_id) DO UPDATE SET document = excluded.document, updated_at = CURRENT_TIMESTAMP
            """, (passport_id, canonical(state).decode()))

    def record_webhook(self, event_id, invoice_id, event_type, created):
        with self.connect() as db:
            return db.execute("""
                INSERT OR IGNORE INTO webhooks(id, invoice_id, event_type, stripe_created)
                VALUES (?, ?, ?, ?)
            """, (event_id, invoice_id, event_type, created)).rowcount == 1

    def webhooks(self, invoice_id):
        with self.connect() as db:
            rows = db.execute("""
                SELECT id AS event_id, invoice_id, event_type, stripe_created, received_at
                FROM webhooks WHERE invoice_id = ? ORDER BY stripe_created DESC, rowid DESC
            """, (invoice_id,))
            return [dict(row) for row in rows]

    def start_compute_instance(self):
        instance_id = f"local-{uuid4().hex[:12]}"
        with self.connect() as db:
            db.execute("INSERT INTO compute_instances(id, started_at) VALUES (?, ?)",
                       (instance_id, datetime.now(timezone.utc).isoformat()))
        return instance_id

    def terminate_compute_instance(self, instance_id):
        with self.connect() as db:
            db.execute("UPDATE compute_instances SET terminated_at = ? WHERE id = ? AND terminated_at IS NULL",
                       (datetime.now(timezone.utc).isoformat(), instance_id))

    def compute_instance(self, instance_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM compute_instances WHERE id = ?", (instance_id,)).fetchone()
        return dict(row) if row else None

    def compute_instances(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM compute_instances ORDER BY started_at DESC")]

    def save_compute_run(self, run):
        measurement = run["measurement"]
        with self.connect() as db:
            db.execute("INSERT INTO compute_runs VALUES (?, ?, ?, ?)",
                       (measurement["run_id"], measurement["instance_id"], measurement["started_at"],
                        canonical(run).decode()))

    def compute_run(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT document FROM compute_runs WHERE id = ?", (run_id,)).fetchone()
        return json.loads(row["document"]) if row else None

    def compute_runs(self, instance_id):
        with self.connect() as db:
            rows = db.execute("SELECT document FROM compute_runs WHERE instance_id = ? ORDER BY started_at DESC",
                              (instance_id,))
            return [json.loads(row["document"])["measurement"] for row in rows]
