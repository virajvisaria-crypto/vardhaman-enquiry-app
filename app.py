import os
import sqlite3
import smtplib
import csv
import io
import re
import json
import secrets
import time
import tempfile
import difflib
import string
import uuid
import math
import hashlib
from collections import defaultdict
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from email.mime.text import MIMEText
from functools import wraps
from urllib.parse import quote as urlquote

from flask import Flask, g, render_template, request, redirect, url_for, session, flash, Response, abort, send_file, jsonify
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Secret key: fail loudly in production if not explicitly configured.
# In development (no RAILWAY_ENVIRONMENT), fall back to a dev-only value.
# ---------------------------------------------------------------------------
_secret_key = os.environ.get("SECRET_KEY")
if not _secret_key:
    if os.environ.get("RAILWAY_ENVIRONMENT"):
        raise RuntimeError(
            "SECRET_KEY environment variable must be set in production. "
            "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
        )
    _secret_key = "dev-only-not-for-production"

app.secret_key = _secret_key
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",  # stops other sites from making the browser submit forms here
    SESSION_COOKIE_SECURE=bool(os.environ.get("RAILWAY_ENVIRONMENT")),  # https-only on Railway
)

IST = ZoneInfo("Asia/Kolkata")


def today_ist():
    """Railway's server clock runs on UTC/US time by default, which is wrong
    for an India-based business, use this everywhere instead of date.today()."""
    return datetime.now(IST).date()


DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "vardhaman.db"))

DEFAULT_SETTINGS = {
    "company_name": "Vardhaman Elastomer LLP",
    "company_location": "Matunga, Mumbai",
    "gst_number": "27AAWFV2676B1ZP",
    "bank_account_name": "Vardhaman Elastomer LLP",
    "bank_account_number": "",
    "bank_ifsc": "",
    "bank_name": "",
    "advance_percent": "25",
    "balance_days": "30",
    # Phase 3 defaults
    "followup_days_after_sent": "3",
    "default_advance_pct": "0",
    "default_credit_days": "30",
    # Phase 4 defaults
    "monthly_target": "4166667",
    "v2_live_date": "",
    "high_value_enquiry_threshold": "50000",
    "customer_inactivity_days_warn": "60",
    "customer_inactivity_days_alert": "90",
    # Phase 5B defaults
    "tally_monthly_target": "0",
    # Phase 5C defaults
    "commission_new_sp_default_rate": "5.0",
    "commission_new_sp_monthly_salary": "20000",
    # Phase 6B defaults
    "weekly_email_enabled": "0",
    "weekly_email_day": "Monday",
    "weekly_email_time": "09:00",
    "weekly_email_recipients": "",
}


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _column_names(db, table):
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def init_db():
    """Create tables if they don't exist, then migrate in missing columns.

    Written to be safe to run against an existing production DB: it never
    drops or rewrites data, it only adds what's missing.
    """
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row

    db.execute(
        """CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            name TEXT,
            created_at TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS enquiries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT NOT NULL,
            company_name TEXT,
            phone TEXT NOT NULL,
            email TEXT,
            product_category TEXT,
            specs TEXT,
            delivery_date TEXT,
            rate REAL,
            rate_unit TEXT,
            partner_name TEXT NOT NULL,
            user_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL,
            status TEXT DEFAULT 'open',
            advance_received INTEGER DEFAULT 0,
            advance_received_date TEXT,
            balance_received INTEGER DEFAULT 0,
            balance_received_date TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (enquiry_id) REFERENCES enquiries (id)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS enquiry_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL,
            product_category TEXT,
            specs TEXT,
            rate REAL,
            rate_unit TEXT,
            quantity REAL DEFAULT 1,
            confirmed INTEGER DEFAULT 0,
            confirmed_date TEXT,
            advance_received INTEGER DEFAULT 0,
            advance_received_date TEXT,
            dispatched INTEGER DEFAULT 0,
            dispatched_date TEXT,
            balance_received INTEGER DEFAULT 0,
            balance_received_date TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (enquiry_id) REFERENCES enquiries (id)
        )"""
    )
    db.commit()

    # --- migrations: add columns that older deployments won't have yet ---
    user_cols = _column_names(db, "users")
    if "is_admin" not in user_cols:
        db.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
        db.commit()

    enquiry_cols = _column_names(db, "enquiries")
    if "quantity" not in enquiry_cols:
        db.execute("ALTER TABLE enquiries ADD COLUMN quantity REAL DEFAULT 1")
        db.commit()

    if "enquiry_date" not in enquiry_cols:
        db.execute("ALTER TABLE enquiries ADD COLUMN enquiry_date TEXT")
        # Existing enquiries get today's date as a clean starting point, not the
        # old created_at timestamp, since that may not reflect the real enquiry
        # date anyway (some of this data went through an earlier reset). Partners
        # can correct individual enquiries by editing them.
        db.execute(
            "UPDATE enquiries SET enquiry_date = ? WHERE enquiry_date IS NULL",
            (today_ist().isoformat(),),
        )
        db.commit()

    if "tax_invoice_no" not in enquiry_cols:
        db.execute("ALTER TABLE enquiries ADD COLUMN tax_invoice_no TEXT")
        db.execute("ALTER TABLE enquiries ADD COLUMN tax_invoice_date TEXT")
        db.commit()

    if "is_active" not in user_cols:
        db.execute("ALTER TABLE users ADD COLUMN is_active INTEGER DEFAULT 1")
        db.commit()

    order_cols = _column_names(db, "orders")
    if "confirmed" not in order_cols:
        db.execute("ALTER TABLE orders ADD COLUMN confirmed INTEGER DEFAULT 0")
        db.execute("ALTER TABLE orders ADD COLUMN confirmed_date TEXT")
        db.execute("ALTER TABLE orders ADD COLUMN dispatched INTEGER DEFAULT 0")
        db.execute("ALTER TABLE orders ADD COLUMN dispatched_date TEXT")
        db.commit()
        # Backfill: any order that already had advance or balance marked received
        # must logically have already been "confirmed", and anything with balance
        # received must have already been dispatched. Without this, every order
        # already in progress would silently vanish from the Orders page the
        # moment this deploys, since it now only shows confirmed orders.
        db.execute(
            "UPDATE orders SET confirmed = 1, confirmed_date = COALESCE(confirmed_date, advance_received_date, created_at) "
            "WHERE advance_received = 1 OR balance_received = 1"
        )
        db.execute(
            "UPDATE orders SET dispatched = 1, dispatched_date = COALESCE(dispatched_date, balance_received_date) "
            "WHERE balance_received = 1"
        )
        db.commit()

    # One-time migration to multi-product line items. Guarded by an explicit
    # flag (not "table is empty") since the table could legitimately become
    # empty later if someone deletes items, and emptiness would wrongly
    # re-trigger this and duplicate everything.
    already_migrated = db.execute(
        "SELECT value FROM settings WHERE key = '_migrated_items_v1'"
    ).fetchone()
    if already_migrated is None:
        old_enquiries = db.execute("SELECT * FROM enquiries").fetchall()
        for e in old_enquiries:
            old_order = db.execute(
                "SELECT * FROM orders WHERE enquiry_id = ?", (e["id"],)
            ).fetchone()
            db.execute(
                """INSERT INTO enquiry_items
                   (enquiry_id, product_category, specs, rate, rate_unit, quantity,
                    confirmed, confirmed_date, advance_received, advance_received_date,
                    dispatched, dispatched_date, balance_received, balance_received_date,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    e["id"], e["product_category"], e["specs"], e["rate"], e["rate_unit"], e["quantity"] or 1,
                    (old_order["confirmed"] if old_order else 0) or 0,
                    old_order["confirmed_date"] if old_order else None,
                    (old_order["advance_received"] if old_order else 0) or 0,
                    old_order["advance_received_date"] if old_order else None,
                    (old_order["dispatched"] if old_order else 0) or 0,
                    old_order["dispatched_date"] if old_order else None,
                    (old_order["balance_received"] if old_order else 0) or 0,
                    old_order["balance_received_date"] if old_order else None,
                    e["created_at"], e["updated_at"],
                ),
            )
        db.execute("INSERT INTO settings (key, value) VALUES ('_migrated_items_v1', '1')")
        db.commit()

    # make sure exactly one admin exists (earliest-created user, if none flagged)
    admin_row = db.execute("SELECT id FROM users WHERE is_admin = 1 LIMIT 1").fetchone()
    if admin_row is None:
        first_user = db.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
        if first_user:
            db.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (first_user["id"],))
            db.commit()

    # seed default settings values that don't exist yet
    for k, v in DEFAULT_SETTINGS.items():
        row = db.execute("SELECT key FROM settings WHERE key = ?", (k,)).fetchone()
        if row is None:
            db.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
    db.commit()

    # Run versioned migrations (new features added in V2+)
    _run_migrations(db)

    db.close()


# ---------------------------------------------------------------------------
# Versioned migration framework
# ---------------------------------------------------------------------------

def _run_migrations(db):
    """Apply any pending numbered migrations in order. Safe to re-run:
    each migration is recorded in schema_migrations and skipped thereafter."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version  INTEGER PRIMARY KEY,
            name     TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )"""
    )
    db.commit()

    applied = {r[0] for r in db.execute("SELECT version FROM schema_migrations")}

    for version, name, fn in _MIGRATIONS:
        if version not in applied:
            fn(db)
            db.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")),
            )
            db.commit()


def _migration_001_audit_log(db):
    """Create the audit_log table for recording important changes."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS audit_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER,
            user_name   TEXT,
            timestamp   TEXT NOT NULL,
            action      TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id   INTEGER,
            old_values  TEXT,
            new_values  TEXT
        )"""
    )


def _migration_002_indexes(db):
    """Add indexes that demonstrably help common queries."""
    db.execute("CREATE INDEX IF NOT EXISTS idx_enquiry_items_enquiry_id ON enquiry_items(enquiry_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_enquiries_enquiry_date   ON enquiries(enquiry_date)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_enquiries_partner        ON enquiries(partner_name)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_entity         ON audit_log(entity_type, entity_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_timestamp      ON audit_log(timestamp)")


def _migration_003_product_master(db):
    """Create product master tables and seed reference data."""
    db.execute("""CREATE TABLE IF NOT EXISTS product_categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        material TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 100,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(name COLLATE NOCASE)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS supply_types (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        is_active INTEGER NOT NULL DEFAULT 1
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS product_aliases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_category_id INTEGER NOT NULL REFERENCES product_categories(id),
        alias TEXT NOT NULL,
        UNIQUE(alias COLLATE NOCASE)
    )""")

    # Seed product_categories if empty
    if db.execute("SELECT COUNT(*) FROM product_categories").fetchone()[0] == 0:
        ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
        pu_items = [
            ("Wheels", "PU", 10),
            ("Rollers", "PU", 20),
            ("Sheets", "PU", 30),
            ("Pads", "PU", 35),
            ("Sleeves", "PU", 40),
            ("Pigs", "PU", 45),
            ("Rods & Bars", "PU", 50),
            ("Blocks", "PU", 55),
            ("Bushes", "PU", 57),
            ("Buffers & Bump Stops", "PU", 60),
            ("Seals & Gaskets", "PU", 62),
            ("Rings & Spacers", "PU", 64),
            ("Adhesives", "PU", 65),
            ("Brushes", "PU", 67),
            ("Custom Components", "PU", 70),
        ]
        other_items = [
            ("Cast Nylon", "Cast Nylon", 80),
            ("UHMWPE", "UHMWPE", 85),
            ("Other Products", "Other Products", 90),
            ("Freight & Other Charges", "Non-product", 100),
        ]
        for name, material, sort_order in pu_items + other_items:
            db.execute(
                "INSERT INTO product_categories (name, material, is_active, sort_order, created_at, updated_at) VALUES (?,?,1,?,?,?)",
                (name, material, sort_order, ts, ts),
            )

    # Seed supply_types if empty
    if db.execute("SELECT COUNT(*) FROM supply_types").fetchone()[0] == 0:
        for name in ["New Product", "Recoating", "Repair", "Regrinding", "Other Service"]:
            db.execute("INSERT INTO supply_types (name, is_active) VALUES (?, 1)", (name,))


def _migration_004_industries_customers(db):
    """Create industry and customer master tables."""
    db.execute("""CREATE TABLE IF NOT EXISTS industries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        is_active INTEGER NOT NULL DEFAULT 1
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS customers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_name TEXT NOT NULL,
        industry_id INTEGER REFERENCES industries(id),
        contact_person TEXT,
        phone TEXT,
        email TEXT,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS customer_aliases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        alias TEXT NOT NULL COLLATE NOCASE,
        UNIQUE(alias COLLATE NOCASE)
    )""")

    # Seed industries if empty
    if db.execute("SELECT COUNT(*) FROM industries").fetchone()[0] == 0:
        for name in [
            "Steel",
            "Offshore / Oil & Gas",
            "Material Handling Equipment",
            "Automotive Component Manufacturers",
            "Roller Skating",
            "Printing & Packaging",
            "Engineering & OEM",
            "Other",
        ]:
            db.execute("INSERT INTO industries (name, is_active) VALUES (?, 1)", (name,))


def _migration_005_supporting_masters(db):
    """Create units, lost_reasons, enquiry_sources, raw_materials tables."""
    db.execute("""CREATE TABLE IF NOT EXISTS units (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        is_active INTEGER NOT NULL DEFAULT 1
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS lost_reasons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        is_active INTEGER NOT NULL DEFAULT 1
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS enquiry_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        is_active INTEGER NOT NULL DEFAULT 1
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS raw_materials (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        unit TEXT,
        is_active INTEGER NOT NULL DEFAULT 1
    )""")

    if db.execute("SELECT COUNT(*) FROM units").fetchone()[0] == 0:
        for name in ["Nos.", "Kg", "Metres", "Sq. metres", "Set", "Job"]:
            db.execute("INSERT INTO units (name, is_active) VALUES (?, 1)", (name,))

    if db.execute("SELECT COUNT(*) FROM lost_reasons").fetchone()[0] == 0:
        for name in [
            "Pricing", "Competition", "Customer not responding",
            "Insufficient follow-up", "Technical requirements",
            "Delivery timeline", "Payment terms", "Other",
        ]:
            db.execute("INSERT INTO lost_reasons (name, is_active) VALUES (?, 1)", (name,))

    if db.execute("SELECT COUNT(*) FROM enquiry_sources").fetchone()[0] == 0:
        for name in [
            "IndiaMART", "Existing customer", "Sales representative",
            "Referral", "Cold calling", "Website", "Other",
        ]:
            db.execute("INSERT INTO enquiry_sources (name, is_active) VALUES (?, 1)", (name,))


def _migration_006_salespersons(db):
    """Create salesperson and commission rate tables."""
    db.execute("""CREATE TABLE IF NOT EXISTS salespersons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        monthly_salary REAL,
        quarterly_target REAL,
        default_commission_pct REAL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS salesperson_commission_rates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        salesperson_id INTEGER NOT NULL REFERENCES salespersons(id),
        customer_id INTEGER REFERENCES customers(id),
        commission_pct REAL NOT NULL,
        effective_from TEXT NOT NULL,
        effective_to TEXT,
        notes TEXT,
        created_at TEXT NOT NULL
    )""")


def _migration_007_historical_product_mappings(db):
    """Create historical product mappings table and populate from enquiry_items."""
    db.execute("""CREATE TABLE IF NOT EXISTS historical_product_mappings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        original_name TEXT NOT NULL UNIQUE,
        product_category_id INTEGER REFERENCES product_categories(id),
        supply_type_id INTEGER REFERENCES supply_types(id),
        status TEXT NOT NULL DEFAULT 'pending',
        review_required INTEGER NOT NULL DEFAULT 0,
        affected_lines INTEGER NOT NULL DEFAULT 0,
        confirmed_value REAL NOT NULL DEFAULT 0,
        suggestion_confidence TEXT,
        reviewed_by TEXT,
        reviewed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    # Populate/refresh from enquiry_items
    _refresh_historical_product_mappings(db)


def _migration_008_customer_merge_suggestions(db):
    """Create customer merge suggestions table."""
    db.execute("""CREATE TABLE IF NOT EXISTS customer_merge_suggestions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_a_id INTEGER NOT NULL REFERENCES customers(id),
        customer_b_id INTEGER NOT NULL REFERENCES customers(id),
        similarity_score REAL,
        status TEXT NOT NULL DEFAULT 'pending',
        reviewed_by TEXT,
        reviewed_at TEXT,
        created_at TEXT NOT NULL
    )""")


def _migration_009_link_items_to_product_master(db):
    """Add product_category_id and supply_type_id FK columns to enquiry_items."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(enquiry_items)")}
    if "product_category_id" not in cols:
        db.execute("ALTER TABLE enquiry_items ADD COLUMN product_category_id INTEGER REFERENCES product_categories(id)")
    if "supply_type_id" not in cols:
        db.execute("ALTER TABLE enquiry_items ADD COLUMN supply_type_id INTEGER REFERENCES supply_types(id)")


def _migration_010_link_enquiries_to_customer_master(db):
    """Add customer_id FK column to enquiries."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(enquiries)")}
    if "customer_id" not in cols:
        db.execute("ALTER TABLE enquiries ADD COLUMN customer_id INTEGER REFERENCES customers(id)")


# ---------------------------------------------------------------------------
# Phase 3 migrations (11-18)
# ---------------------------------------------------------------------------

def _migration_011_enquiry_workflow_fields(db):
    """Add workflow fields to enquiries table."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(enquiries)")}
    additions = [
        ("status", "TEXT DEFAULT 'qualified'"),
        ("enquiry_source_id", "INTEGER REFERENCES enquiry_sources(id)"),
        ("salesperson_id", "INTEGER REFERENCES salespersons(id)"),
        ("lost_reason_id", "INTEGER REFERENCES lost_reasons(id)"),
        ("lost_reason_text", "TEXT"),
        ("postponed_until", "TEXT"),
        ("next_followup_date", "TEXT"),
        ("is_legacy", "INTEGER DEFAULT 0"),
        ("payment_terms", "TEXT"),
        ("advance_pct", "REAL"),
    ]
    for col_name, col_def in additions:
        if col_name not in cols:
            db.execute(f"ALTER TABLE enquiries ADD COLUMN {col_name} {col_def}")
    db.commit()

    # Backfill is_legacy = 1 for all existing enquiries
    db.execute("UPDATE enquiries SET is_legacy = 1 WHERE is_legacy IS NULL OR is_legacy = 0")

    # Backfill status: if any item is confirmed -> 'confirmed', else 'qualified'
    db.execute("""
        UPDATE enquiries SET status = 'confirmed'
        WHERE id IN (
            SELECT DISTINCT enquiry_id FROM enquiry_items WHERE confirmed = 1
        ) AND (status IS NULL OR status = 'qualified')
    """)
    db.execute("UPDATE enquiries SET status = 'qualified' WHERE status IS NULL")
    db.commit()


def _migration_012_quotations(db):
    """Create quotations and quotation_items tables."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS quotations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL REFERENCES enquiries(id),
            version INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            sent_date TEXT,
            created_by_user_id INTEGER REFERENCES users(id),
            created_by_name TEXT,
            customer_snapshot TEXT,
            payment_terms TEXT,
            advance_pct REAL,
            balance_days INTEGER,
            delivery_date TEXT,
            notes TEXT,
            total_value REAL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(enquiry_id, version)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS quotation_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quotation_id INTEGER NOT NULL REFERENCES quotations(id),
            enquiry_item_id INTEGER REFERENCES enquiry_items(id),
            product_category TEXT,
            specs TEXT,
            quantity REAL,
            unit TEXT,
            rate REAL,
            rate_unit TEXT,
            line_value REAL,
            sort_order INTEGER DEFAULT 0
        )
    """)


def _migration_013_followups(db):
    """Create enquiry_followups table."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS enquiry_followups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL REFERENCES enquiries(id),
            followup_date TEXT NOT NULL,
            outcome TEXT,
            notes TEXT,
            next_followup_date TEXT,
            user_id INTEGER REFERENCES users(id),
            user_name TEXT,
            created_at TEXT NOT NULL
        )
    """)


def _migration_014_enquiry_items_extensions(db):
    """Add Phase 3 columns to enquiry_items."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(enquiry_items)")}
    additions = [
        ("confirmed_qty", "REAL"),
        ("unit_id", "INTEGER REFERENCES units(id)"),
        ("item_delivery_date", "TEXT"),
        ("confirmed_rate", "REAL"),
        ("confirmed_quotation_id", "INTEGER REFERENCES quotations(id)"),
        ("payment_terms", "TEXT"),
    ]
    for col_name, col_def in additions:
        if col_name not in cols:
            db.execute(f"ALTER TABLE enquiry_items ADD COLUMN {col_name} {col_def}")
    db.commit()

    # Backfill: for items where confirmed=1 and confirmed_qty IS NULL, set confirmed_qty = quantity
    db.execute("UPDATE enquiry_items SET confirmed_qty = quantity WHERE confirmed = 1 AND confirmed_qty IS NULL")
    db.commit()


def _migration_015_dispatches(db):
    """Create dispatches table and backfill from legacy dispatched flag."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS dispatches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL REFERENCES enquiries(id),
            enquiry_item_id INTEGER NOT NULL REFERENCES enquiry_items(id),
            dispatch_date TEXT NOT NULL,
            quantity REAL NOT NULL,
            dispatch_ref TEXT,
            user_id INTEGER REFERENCES users(id),
            user_name TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.commit()

    # Backfill: for items where dispatched=1 and no dispatch record exists, insert one
    items = db.execute(
        "SELECT * FROM enquiry_items WHERE dispatched = 1"
    ).fetchall()
    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    for item in items:
        existing = db.execute(
            "SELECT id FROM dispatches WHERE enquiry_item_id = ?", (item["id"],)
        ).fetchone()
        if not existing:
            qty = item["confirmed_qty"] if item["confirmed_qty"] else (item["quantity"] or 1)
            dispatch_date = item["dispatched_date"] or ts[:10]
            db.execute(
                """INSERT INTO dispatches
                   (enquiry_id, enquiry_item_id, dispatch_date, quantity, dispatch_ref, created_at)
                   VALUES (?, ?, ?, ?, 'legacy', ?)""",
                (item["enquiry_id"], item["id"], dispatch_date, qty, ts),
            )
    db.commit()


def _migration_016_invoices(db):
    """Create invoices table and backfill from legacy tax_invoice_no."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL REFERENCES enquiries(id),
            invoice_number TEXT,
            invoice_date TEXT,
            invoice_amount REAL,
            taxable_amount REAL,
            gst_amount REAL,
            due_date TEXT,
            payment_terms TEXT,
            notes TEXT,
            is_legacy INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    db.commit()

    # Backfill: for enquiries with tax_invoice_no, insert a legacy invoice row
    enquiries_with_inv = db.execute(
        "SELECT id, tax_invoice_no, tax_invoice_date FROM enquiries "
        "WHERE tax_invoice_no IS NOT NULL AND tax_invoice_no != ''"
    ).fetchall()
    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    for enq in enquiries_with_inv:
        existing = db.execute(
            "SELECT id FROM invoices WHERE enquiry_id = ? AND invoice_number = ?",
            (enq["id"], enq["tax_invoice_no"])
        ).fetchone()
        if not existing:
            db.execute(
                """INSERT INTO invoices
                   (enquiry_id, invoice_number, invoice_date, is_legacy, created_at, updated_at)
                   VALUES (?, ?, ?, 1, ?, ?)""",
                (enq["id"], enq["tax_invoice_no"], enq["tax_invoice_date"], ts, ts),
            )
    db.commit()


def _migration_017_enquiry_reviews(db):
    """Create enquiry_reviews table for historical reconciliation."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS enquiry_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enquiry_id INTEGER NOT NULL UNIQUE REFERENCES enquiries(id),
            action TEXT,
            resolved_by TEXT,
            resolved_at TEXT,
            notes TEXT,
            linked_enquiry_id INTEGER REFERENCES enquiries(id),
            created_at TEXT NOT NULL
        )
    """)


def _migration_018_phase3_indexes(db):
    """Add Phase 3 performance indexes."""
    db.execute("CREATE INDEX IF NOT EXISTS idx_enquiries_status ON enquiries(status)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_enquiries_next_followup ON enquiries(next_followup_date)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_enquiry_followups_enquiry ON enquiry_followups(enquiry_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_quotations_enquiry ON quotations(enquiry_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_dispatches_item ON dispatches(enquiry_item_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_invoices_enquiry ON invoices(enquiry_id)")


# ---------------------------------------------------------------------------
# Phase 4 migrations (19-21)
# ---------------------------------------------------------------------------

def _migration_019_dashboard_settings(db):
    """Seed Phase 4 dashboard/reporting settings."""
    phase4_defaults = {
        "monthly_target": "4166667",
        "v2_live_date": "",
        "high_value_enquiry_threshold": "50000",
        "customer_inactivity_days_warn": "60",
        "customer_inactivity_days_alert": "90",
    }
    for k, v in phase4_defaults.items():
        row = db.execute("SELECT key FROM settings WHERE key = ?", (k,)).fetchone()
        if row is None:
            db.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
    db.commit()


def _migration_020_salesperson_quarterly_targets(db):
    """Create salesperson_quarterly_targets table."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS salesperson_quarterly_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            salesperson_id INTEGER NOT NULL REFERENCES salespersons(id),
            year INTEGER NOT NULL,
            quarter INTEGER NOT NULL CHECK(quarter BETWEEN 1 AND 4),
            target_amount REAL NOT NULL DEFAULT 5000000,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(salesperson_id, year, quarter)
        )
    """)
    db.commit()


def _migration_021_feedback(db):
    """Create feedback, feedback_attachments, feedback_status_history tables."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submitted_by INTEGER NOT NULL REFERENCES users(id),
            feedback_type TEXT NOT NULL CHECK(feedback_type IN ('not_working','confusing','info_needed','feature_suggestion')),
            description TEXT NOT NULL,
            page_url TEXT,
            record_ref TEXT,
            status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','under_review','planned','resolved','not_required')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            resolved_at TEXT,
            resolution_notes TEXT
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS feedback_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feedback_id INTEGER NOT NULL REFERENCES feedback(id),
            filename TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS feedback_status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feedback_id INTEGER NOT NULL REFERENCES feedback(id),
            changed_by INTEGER NOT NULL REFERENCES users(id),
            old_status TEXT,
            new_status TEXT NOT NULL,
            notes TEXT,
            changed_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_feedback_submitted_by ON feedback(submitted_by)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_feedback_status ON feedback(status)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_feedback_attachments_fid ON feedback_attachments(feedback_id)")
    db.commit()


def _migration_022_tally_import_batches(db):
    """Import batch metadata and source tracking for Tally finance imports."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_import_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_type TEXT NOT NULL CHECK(report_type IN ('sales_register','bills_receivable')),
            source_filename TEXT NOT NULL,
            stored_filename TEXT NOT NULL,
            file_checksum TEXT NOT NULL,
            report_period_start TEXT,
            report_period_end TEXT,
            snapshot_date TEXT,
            financial_year TEXT,
            source_total_paise INTEGER,
            calc_total_paise INTEGER,
            row_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
            validation_warnings TEXT,
            submitted_by INTEGER REFERENCES users(id),
            approved_by INTEGER REFERENCES users(id),
            submitted_at TEXT NOT NULL,
            approved_at TEXT,
            rejection_reason TEXT
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_tib_status ON tally_import_batches(status)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tib_report_type ON tally_import_batches(report_type)")
    db.commit()


def _migration_023_tally_sales_vouchers(db):
    """Sales voucher rows imported from Tally Sales Register."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_sales_vouchers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL REFERENCES tally_import_batches(id),
            voucher_date TEXT NOT NULL,
            customer_name_raw TEXT NOT NULL,
            voucher_type TEXT NOT NULL,
            voucher_no TEXT NOT NULL,
            debit_paise INTEGER NOT NULL DEFAULT 0,
            credit_paise INTEGER NOT NULL DEFAULT 0,
            financial_year TEXT NOT NULL,
            identity_hash TEXT NOT NULL,
            customer_id INTEGER REFERENCES customers(id),
            match_confidence TEXT,
            is_duplicate INTEGER NOT NULL DEFAULT 0,
            duplicate_of_id INTEGER REFERENCES tally_sales_vouchers(id),
            created_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_tsv_batch ON tally_sales_vouchers(batch_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tsv_identity ON tally_sales_vouchers(identity_hash)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tsv_customer ON tally_sales_vouchers(customer_id)")
    db.commit()


def _migration_024_tally_receivables(db):
    """Receivable snapshots from Tally Bills Receivable reports."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_receivable_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL REFERENCES tally_import_batches(id),
            snapshot_date TEXT NOT NULL,
            report_period_start TEXT,
            report_period_end TEXT,
            source_total_paise INTEGER,
            calc_total_paise INTEGER,
            is_current INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_receivable_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_id INTEGER NOT NULL REFERENCES tally_receivable_snapshots(id),
            invoice_date TEXT NOT NULL,
            ref_no TEXT NOT NULL,
            customer_name_raw TEXT NOT NULL,
            pending_paise INTEGER NOT NULL DEFAULT 0,
            due_date TEXT,
            overdue_days INTEGER,
            financial_year TEXT NOT NULL,
            customer_id INTEGER REFERENCES customers(id),
            match_confidence TEXT,
            invoice_id INTEGER REFERENCES invoices(id),
            invoice_match_confidence TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_trs_batch ON tally_receivable_snapshots(batch_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tri_snapshot ON tally_receivable_items(snapshot_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tri_customer ON tally_receivable_items(customer_id)")
    db.commit()


def _migration_025_tally_customer_matches(db):
    """Customer match suggestions for Tally names."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_customer_match_suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tally_name_raw TEXT NOT NULL,
            tally_name_normalized TEXT NOT NULL,
            suggested_customer_id INTEGER REFERENCES customers(id),
            confidence TEXT NOT NULL CHECK(confidence IN ('exact','alias','fuzzy','none')),
            similarity_score REAL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
            reviewed_by INTEGER REFERENCES users(id),
            reviewed_at TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_tcms_norm ON tally_customer_match_suggestions(tally_name_normalized)"
    )
    db.commit()


def _migration_026_tally_import_audit(db):
    """Audit trail for finance import approvals and changes."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_import_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL REFERENCES tally_import_batches(id),
            action TEXT NOT NULL,
            actor_id INTEGER REFERENCES users(id),
            details TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_tia_batch ON tally_import_audit(batch_id)")
    db.commit()


def _migration_027_tally_invoice_matches(db):
    """Links Tally sales voucher rows to app invoice records."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS tally_invoice_matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            voucher_id INTEGER NOT NULL REFERENCES tally_sales_vouchers(id),
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            match_basis TEXT NOT NULL DEFAULT 'manual',
            matched_by INTEGER REFERENCES users(id),
            matched_at TEXT NOT NULL,
            notes TEXT,
            UNIQUE(voucher_id, invoice_id)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_tim_voucher ON tally_invoice_matches(voucher_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tim_invoice ON tally_invoice_matches(invoice_id)")
    db.commit()


def _migration_028_phase5b_settings(db):
    """Phase 5B: add tally_monthly_target to settings if missing."""
    existing = {row["key"] for row in db.execute("SELECT key FROM settings")}
    if "tally_monthly_target" not in existing:
        db.execute(
            "INSERT INTO settings (key, value) VALUES ('tally_monthly_target', '0')"
        )
    db.commit()


def _migration_029_tally_match_suggestions_v2(db):
    """Phase 5B: add resolved_customer_id column to tally_customer_match_suggestions."""
    cols = {row["name"] for row in db.execute(
        "PRAGMA table_info(tally_customer_match_suggestions)"
    )}
    if "resolved_customer_id" not in cols:
        db.execute(
            "ALTER TABLE tally_customer_match_suggestions "
            "ADD COLUMN resolved_customer_id INTEGER REFERENCES customers(id)"
        )
    db.commit()


def _migration_030_payment_receipts(db):
    """Phase 5C: payment receipt verification and allocations tables."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS payment_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER REFERENCES customers(id),
            customer_name_raw TEXT NOT NULL,
            payment_date TEXT NOT NULL,
            total_amount_paise INTEGER NOT NULL,
            payment_reference TEXT,
            notes TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK(status IN ('draft','pending_approval','approved','reversed')),
            submitted_by INTEGER REFERENCES users(id),
            approved_by INTEGER REFERENCES users(id),
            approved_at TEXT,
            reversed_by INTEGER REFERENCES users(id),
            reversed_at TEXT,
            reversal_reason TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS payment_receipt_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            receipt_id INTEGER NOT NULL REFERENCES payment_receipts(id),
            voucher_id INTEGER REFERENCES tally_sales_vouchers(id),
            invoice_ref TEXT NOT NULL,
            allocated_amount_paise INTEGER NOT NULL,
            eligible_amount_paise INTEGER NOT NULL,
            gst_rate_pct REAL,
            gst_basis TEXT CHECK(gst_basis IN ('manual','rate_applied',NULL)),
            salesperson_id INTEGER REFERENCES salespersons(id),
            commission_rate_id INTEGER REFERENCES salesperson_commission_rates(id),
            commission_pct REAL,
            commission_basis TEXT NOT NULL DEFAULT 'manual'
                CHECK(commission_basis IN ('manual','rate_lookup')),
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_pra_receipt ON payment_receipt_allocations(receipt_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_pra_voucher ON payment_receipt_allocations(voucher_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_pr_customer ON payment_receipts(customer_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_pr_date ON payment_receipts(payment_date)")
    db.commit()


def _migration_031_commission_entries(db):
    """Phase 5C: derived commission entries per allocation."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS commission_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            allocation_id INTEGER NOT NULL UNIQUE REFERENCES payment_receipt_allocations(id),
            salesperson_id INTEGER NOT NULL REFERENCES salespersons(id),
            financial_year TEXT NOT NULL,
            quarter TEXT NOT NULL CHECK(quarter IN ('Q1','Q2','Q3','Q4')),
            commission_pct REAL NOT NULL,
            eligible_amount_paise INTEGER NOT NULL,
            commission_amount_paise INTEGER NOT NULL,
            rounding_note TEXT,
            status TEXT NOT NULL DEFAULT 'pending_approval'
                CHECK(status IN ('pending_approval','approved','paid','reversed')),
            approved_by INTEGER REFERENCES users(id),
            approved_at TEXT,
            paid_by INTEGER REFERENCES users(id),
            paid_at TEXT,
            payment_ref TEXT,
            reversed_by INTEGER REFERENCES users(id),
            reversed_at TEXT,
            reversal_reason TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ce_sp ON commission_entries(salesperson_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ce_fy ON commission_entries(financial_year)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ce_status ON commission_entries(status)")
    db.commit()


def _migration_032_phase5c_settings(db):
    """Phase 5C: insert new default settings."""
    for key, val in [
        ("commission_new_sp_default_rate", "5.0"),
        ("commission_new_sp_monthly_salary", "20000"),
    ]:
        db.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, val)
        )
    db.commit()


# ---------------------------------------------------------------------------
# Phase 6A migrations (33–34)
# ---------------------------------------------------------------------------

def _migration_033_inventory(db):
    """Phase 6A: extend raw_materials + create stock count tables."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(raw_materials)")}
    if "grade" not in cols:
        # Recreate raw_materials with extended schema (no FK references to it).
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("""
            CREATE TABLE raw_materials_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                grade TEXT,
                supplier TEXT,
                category TEXT,
                packaging_type TEXT CHECK(packaging_type IN ('drum','tin','bag','loose','other')),
                net_weight_kg REAL,
                purchase_rate REAL,
                unit TEXT,
                low_stock_threshold_kg REAL,
                notes TEXT,
                is_active INTEGER NOT NULL DEFAULT 1
            )
        """)
        db.execute("""
            INSERT INTO raw_materials_new (id, name, unit, is_active)
            SELECT id, name, unit, is_active FROM raw_materials
        """)
        db.execute("DROP TABLE raw_materials")
        db.execute("ALTER TABLE raw_materials_new RENAME TO raw_materials")
        db.execute("""
            CREATE UNIQUE INDEX idx_rm_name_grade
            ON raw_materials(LOWER(TRIM(name)), LOWER(TRIM(COALESCE(grade,''))))
        """)
        db.execute("PRAGMA foreign_keys = ON")

    db.execute("""
        CREATE TABLE IF NOT EXISTS raw_material_stock_counts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            count_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK(status IN ('draft','approved')),
            notes TEXT,
            submitted_by INTEGER REFERENCES users(id),
            approved_by INTEGER REFERENCES users(id),
            approved_at TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_rmsc_date   ON raw_material_stock_counts(count_date)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_rmsc_status ON raw_material_stock_counts(status)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS raw_material_stock_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            count_id  INTEGER NOT NULL REFERENCES raw_material_stock_counts(id),
            material_id INTEGER NOT NULL REFERENCES raw_materials(id),
            sealed_packages  INTEGER NOT NULL DEFAULT 0,
            colour_mixed_kg  REAL    NOT NULL DEFAULT 0,
            loose_kg         REAL    NOT NULL DEFAULT 0,
            colour_label     TEXT,
            purchase_rate_override REAL,
            notes TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(count_id, material_id)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_rmsi_count    ON raw_material_stock_items(count_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_rmsi_material ON raw_material_stock_items(material_id)")

    db.execute("""
        CREATE TABLE IF NOT EXISTS raw_material_open_drums (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id  INTEGER NOT NULL REFERENCES raw_material_stock_items(id),
            weight_kg REAL NOT NULL,
            drum_label TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_rmod_item ON raw_material_open_drums(item_id)")
    db.commit()


def _migration_034_inventory_settings(db):
    """Phase 6A: no new settings required; placeholder for consistency."""
    pass


# ---------------------------------------------------------------------------
# Phase 6B migration (35)
# ---------------------------------------------------------------------------

def _migration_035_weekly_email(db):
    """Phase 6B: weekly email log and settings."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS weekly_email_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            week_start  TEXT NOT NULL,
            sent_at     TEXT NOT NULL,
            recipients  TEXT,
            status      TEXT NOT NULL CHECK(status IN ('sent','failed')),
            error_message TEXT,
            triggered_by  TEXT NOT NULL,
            UNIQUE(week_start)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_wel_sent ON weekly_email_log(sent_at)")
    for key, val in [
        ("weekly_email_enabled",    "0"),
        ("weekly_email_day",        "Monday"),
        ("weekly_email_time",       "09:00"),
        ("weekly_email_recipients", ""),
    ]:
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, val))
    db.commit()


def _migration_036_onboarding(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS user_onboarding (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL REFERENCES users(id),
            tour_version    INTEGER NOT NULL DEFAULT 1,
            tour_status     TEXT    NOT NULL DEFAULT 'pending'
                            CHECK(tour_status IN ('pending','completed','dismissed')),
            checklist_hidden INTEGER NOT NULL DEFAULT 0,
            updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            UNIQUE(user_id, tour_version)
        )
    """)
    db.commit()


# Ordered list of (version, name, callable).  Add new migrations here.
_MIGRATIONS = [
    (1, "audit_log table",   _migration_001_audit_log),
    (2, "performance indexes", _migration_002_indexes),
    (3, "product master tables", _migration_003_product_master),
    (4, "industries and customer master", _migration_004_industries_customers),
    (5, "supporting masters", _migration_005_supporting_masters),
    (6, "salesperson master", _migration_006_salespersons),
    (7, "historical product mappings", _migration_007_historical_product_mappings),
    (8, "customer merge suggestions", _migration_008_customer_merge_suggestions),
    (9, "link items to product master", _migration_009_link_items_to_product_master),
    (10, "link enquiries to customer master", _migration_010_link_enquiries_to_customer_master),
    # Phase 3
    (11, "enquiry workflow fields", _migration_011_enquiry_workflow_fields),
    (12, "quotations tables", _migration_012_quotations),
    (13, "enquiry followups", _migration_013_followups),
    (14, "enquiry_items extensions", _migration_014_enquiry_items_extensions),
    (15, "dispatches table", _migration_015_dispatches),
    (16, "invoices table", _migration_016_invoices),
    (17, "enquiry reviews", _migration_017_enquiry_reviews),
    (18, "phase3 indexes", _migration_018_phase3_indexes),
    # Phase 4
    (19, "dashboard settings", _migration_019_dashboard_settings),
    (20, "salesperson quarterly targets", _migration_020_salesperson_quarterly_targets),
    (21, "feedback tables", _migration_021_feedback),
    # Phase 5A
    (22, "tally import batches", _migration_022_tally_import_batches),
    (23, "tally sales vouchers", _migration_023_tally_sales_vouchers),
    (24, "tally receivables", _migration_024_tally_receivables),
    (25, "tally customer matches", _migration_025_tally_customer_matches),
    (26, "tally import audit", _migration_026_tally_import_audit),
    # Phase 5B
    (27, "tally invoice matches", _migration_027_tally_invoice_matches),
    (28, "phase5b settings", _migration_028_phase5b_settings),
    (29, "tally match suggestions v2", _migration_029_tally_match_suggestions_v2),
    # Phase 5C
    (30, "payment receipts", _migration_030_payment_receipts),
    (31, "commission entries", _migration_031_commission_entries),
    (32, "phase5c settings", _migration_032_phase5c_settings),
    # Phase 6A
    (33, "inventory tables",   _migration_033_inventory),
    (34, "inventory settings", _migration_034_inventory_settings),
    # Phase 6B
    (35, "weekly email log",   _migration_035_weekly_email),
    # Onboarding
    (36, "user onboarding",    _migration_036_onboarding),
]


# ---------------------------------------------------------------------------
# Phase 2 helper functions: suggestion algorithm, reconciliation helpers
# ---------------------------------------------------------------------------

def _normalize_name(s):
    """Lowercase, strip, collapse whitespace, remove punctuation for matching."""
    if not s:
        return ""
    s = s.lower().strip()
    s = s.translate(str.maketrans("", "", string.punctuation))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _suggest_product_mapping(original_name, db):
    """Return (product_category_id, supply_type_id, confidence) for original_name."""
    if not original_name or not original_name.strip():
        return None, None, "manual"

    name_stripped = original_name.strip()
    if len(name_stripped) < 3:
        return None, None, "manual"

    norm = name_stripped.upper()
    # Collapse extra spaces
    norm = re.sub(r"\s+", " ", norm).strip()

    # --- Supply type detection ---
    supply_name = "New Product"
    if re.search(r"\bREGRIND(ING)?\b", norm):
        supply_name = "Regrinding"
    elif re.search(r"\bRECOAT(ING)?\b", norm):
        supply_name = "Recoating"
    elif re.search(r"\bREPAIR\b", norm):
        supply_name = "Repair"

    supply_row = db.execute("SELECT id FROM supply_types WHERE name = ?", (supply_name,)).fetchone()
    supply_type_id = supply_row["id"] if supply_row else None

    # --- Material hint ---
    material_hint = None
    if re.search(r"\bUHMWPE\b", norm):
        material_hint = "UHMWPE"
    elif re.search(r"\b(CAST\s+)?NYLON\b", norm):
        material_hint = "Cast Nylon"
    elif re.search(r"\b(PU|POLYURETHANE)\b", norm):
        material_hint = "PU"

    # --- Product category keyword matching ---
    category_name = None
    confidence = "low"

    # Check in priority order
    if re.search(r"\b(FREIGHT|TRANSPORT(ATION)?|DELIVERY\s+CHARGE|CHARGES)\b", norm):
        category_name = "Freight & Other Charges"
        confidence = "high"
    elif re.search(r"\bCAST\s+NYLON\b", norm):
        category_name = "Cast Nylon"
        confidence = "high"
    elif material_hint == "UHMWPE" and re.search(r"\bSHEET(S)?\b", norm):
        category_name = "UHMWPE"
        confidence = "high"
    elif material_hint == "UHMWPE":
        category_name = "UHMWPE"
        confidence = "high"
    elif material_hint == "Cast Nylon":
        category_name = "Cast Nylon"
        confidence = "high"
    elif re.search(r"\bADHESIVE(S)?\b", norm):
        category_name = "Adhesives"
        confidence = "high"
    elif re.search(r"\bBRUSH(ES)?\b", norm):
        category_name = "Brushes"
        confidence = "high"
    elif re.search(r"\bBUFF?ER(S)?\b|\bBUMP\s+STOP(S)?\b", norm):
        category_name = "Buffers & Bump Stops"
        confidence = "high"
    elif re.search(r"\bSEAL(S)?\b|\bGASKET(S)?\b", norm):
        category_name = "Seals & Gaskets"
        confidence = "high"
    elif re.search(r"\bRING(S)?\b|\bSPACER(S)?\b", norm):
        category_name = "Rings & Spacers"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bBUSH(ING|ES)?\b", norm):
        category_name = "Bushes"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bPIG(S)?\b", norm):
        category_name = "Pigs"
        confidence = "high"
    elif re.search(r"\bBLOCK(S)?\b", norm):
        category_name = "Blocks"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bSLEEVE(S)?\b", norm):
        category_name = "Sleeves"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bPAD(S)?\b", norm):
        category_name = "Pads"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bROD(S)?\b|\bBAR(S)?\b", norm):
        category_name = "Rods & Bars"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bSHEET(S)?\b", norm):
        if material_hint == "PU":
            category_name = "Sheets"
            confidence = "high"
        else:
            category_name = "Sheets"
            confidence = "medium"
    elif re.search(r"\bROLLER(S)?\b", norm):
        category_name = "Rollers"
        confidence = "high" if material_hint else "medium"
    elif re.search(r"\bWHEEL(S)?\b", norm):
        category_name = "Wheels"
        confidence = "high" if material_hint else "medium"

    if category_name is None:
        return None, supply_type_id, "low"

    # Look up the product_category_id
    pc_row = db.execute("SELECT id FROM product_categories WHERE name = ?", (category_name,)).fetchone()
    product_category_id = pc_row["id"] if pc_row else None

    return product_category_id, supply_type_id, confidence


def _refresh_historical_product_mappings(db):
    """Scan enquiry_items for distinct product_category values and upsert into
    historical_product_mappings. Never overwrites approved rows."""
    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")

    distinct_rows = db.execute(
        """SELECT product_category,
                  COUNT(*) as affected_lines,
                  COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) as confirmed_value
           FROM enquiry_items
           WHERE product_category IS NOT NULL AND product_category != ''
           GROUP BY product_category"""
    ).fetchall()

    for row in distinct_rows:
        orig = row["product_category"]
        affected = row["affected_lines"]
        conf_val = row["confirmed_value"] or 0.0

        existing = db.execute(
            "SELECT id, status FROM historical_product_mappings WHERE original_name = ?", (orig,)
        ).fetchone()

        if existing:
            # Always update stats; only regenerate suggestion if still pending
            db.execute(
                "UPDATE historical_product_mappings SET affected_lines=?, confirmed_value=?, updated_at=? WHERE id=?",
                (affected, conf_val, ts, existing["id"]),
            )
        else:
            # New entry: generate suggestion
            pc_id, st_id, confidence = _suggest_product_mapping(orig, db)
            norm = orig.upper()
            review_required = 1 if confidence in ("low", "manual") else 0
            db.execute(
                """INSERT INTO historical_product_mappings
                   (original_name, product_category_id, supply_type_id, status, review_required,
                    affected_lines, confirmed_value, suggestion_confidence, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (orig, pc_id, st_id, "pending", review_required,
                 affected, conf_val, confidence, ts, ts),
            )


def _generate_customer_merge_suggestions(db):
    """Find similar customer names and insert merge suggestions."""
    _LEGAL_SUFFIXES = re.compile(
        r"\b(pvt\.?\s*ltd\.?|private\s+limited|llp|limited|ltd\.?|co\.?|inc\.?|and\s+co\.?)\b",
        re.IGNORECASE,
    )

    def _normalize_customer_name(name):
        n = name.lower().strip()
        n = _LEGAL_SUFFIXES.sub("", n)
        n = n.translate(str.maketrans("", "", string.punctuation))
        n = re.sub(r"\s+", " ", n).strip()
        return n

    customers = db.execute(
        "SELECT id, company_name FROM customers WHERE is_active = 1"
    ).fetchall()

    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    customers = list(customers)
    for i in range(len(customers)):
        for j in range(i + 1, len(customers)):
            a = customers[i]
            b = customers[j]
            na = _normalize_customer_name(a["company_name"])
            nb = _normalize_customer_name(b["company_name"])
            if not na or not nb:
                continue
            ratio = difflib.SequenceMatcher(None, na, nb).ratio()
            if ratio >= 0.8:
                # Check not already exists (in either order)
                existing = db.execute(
                    """SELECT id FROM customer_merge_suggestions
                       WHERE (customer_a_id=? AND customer_b_id=?) OR (customer_a_id=? AND customer_b_id=?)""",
                    (a["id"], b["id"], b["id"], a["id"]),
                ).fetchone()
                if not existing:
                    db.execute(
                        """INSERT INTO customer_merge_suggestions
                           (customer_a_id, customer_b_id, similarity_score, status, created_at)
                           VALUES (?,?,?,?,?)""",
                        (a["id"], b["id"], round(ratio, 4), "pending", ts),
                    )
    db.commit()


# ---------------------------------------------------------------------------
# Audit logging helpers
# ---------------------------------------------------------------------------

_SENSITIVE_KEYS = frozenset({"password", "password_hash", "token", "secret", "csrf_token"})


def _scrub(d: dict) -> dict:
    """Remove sensitive keys before writing to audit log."""
    return {k: v for k, v in d.items() if k.lower() not in _SENSITIVE_KEYS}


def log_audit(action: str, entity_type: str, entity_id=None, old_values=None, new_values=None):
    """Write a row to audit_log. Call inside a request context."""
    try:
        db = get_db()
        uid = session.get("user_id")
        user_name = None
        if uid:
            u = db.execute("SELECT name FROM users WHERE id = ?", (uid,)).fetchone()
            user_name = u["name"] if u else None
        db.execute(
            """INSERT INTO audit_log (user_id, user_name, timestamp, action, entity_type, entity_id, old_values, new_values)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                uid,
                user_name,
                datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                action,
                entity_type,
                entity_id,
                json.dumps(_scrub(old_values)) if old_values else None,
                json.dumps(_scrub(new_values)) if new_values else None,
            ),
        )
        db.commit()
    except Exception:  # noqa: BLE001 — audit failure must never break the main operation
        pass


def get_settings():
    db = get_db()
    rows = db.execute("SELECT key, value FROM settings").fetchall()
    out = dict(DEFAULT_SETTINGS)
    for r in rows:
        out[r["key"]] = r["value"]
    return out


_STAGING_MODE = bool(os.environ.get("STAGING"))


@app.context_processor
def inject_globals():
    return {
        "current_user": get_current_user(),
        "settings": get_settings() if "user_id" in session else DEFAULT_SETTINGS,
        "csrf_token": _get_csrf_token(),
        "is_admin": bool(session.get("is_admin", False)),
        "staging_mode": _STAGING_MODE,
    }


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def get_current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    db = get_db()
    return db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        user = get_current_user()
        if user is None or not user["is_active"]:
            session.clear()
            flash("Your access has been disabled. Contact your admin.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user:
            return redirect(url_for("login"))
        if not user["is_admin"]:
            flash("Only an admin partner can do that.", "error")
            return redirect(url_for("enquiries"))
        return view(*args, **kwargs)
    return wrapped


# ---------------------------------------------------------------------------
# CSRF protection
# ---------------------------------------------------------------------------

def _get_csrf_token():
    """Return (and lazily create) a per-session CSRF token."""
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(32)
    return session["_csrf_token"]


def _validate_csrf():
    """Abort 403 if the submitted CSRF token doesn't match the session token."""
    token = session.get("_csrf_token")
    submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not token or not submitted or not secrets.compare_digest(token, submitted):
        abort(403)


@app.before_request
def csrf_protect():
    """Validate CSRF token on all state-changing requests."""
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        _validate_csrf()


# ---------------------------------------------------------------------------
# Login rate limiting  (simple in-memory, per IP)
# ---------------------------------------------------------------------------

_login_attempts: dict = defaultdict(list)
_LOGIN_MAX_ATTEMPTS = 10   # max failed logins
_LOGIN_WINDOW_SECS = 300   # per 5 minutes


def _is_rate_limited(ip: str) -> bool:
    """Return True if the IP has exceeded the allowed failed login attempts."""
    now = time.monotonic()
    attempts = [t for t in _login_attempts[ip] if now - t < _LOGIN_WINDOW_SECS]
    _login_attempts[ip] = attempts
    return len(attempts) >= _LOGIN_MAX_ATTEMPTS


def _record_failed_login(ip: str) -> None:
    _login_attempts[ip].append(time.monotonic())


def _clear_failed_logins(ip: str) -> None:
    _login_attempts.pop(ip, None)


def now_str():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def fdate(value):
    """2026-12-05 (or a timestamp) -> '5 Dec 2026'. Anything else is shown as typed."""
    if not value:
        return "-"
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{d.day} {d.strftime('%b %Y')}"


def inr(value):
    """Indian digit grouping: 683450 -> 6,83,450 (paise shown only when present)."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "0"
    sign = "-" if n < 0 else ""
    n = abs(n)
    whole, _, frac = (f"{n:.2f}").partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts) + "," + tail
    return sign + whole + ("" if frac == "00" else "." + frac)


app.add_template_filter(fdate, "fdate")
app.add_template_filter(inr, "inr")


def fmt_inr(paise):
    """Format an integer paise value as Indian rupees with Indian number grouping.
    E.g. 1234567800 paise -> '1,23,45,678' (no paise shown; always whole rupees).
    """
    if paise is None:
        return "0"
    rupees = int(paise) // 100
    sign = "-" if rupees < 0 else ""
    rupees = abs(rupees)
    s = str(rupees)
    if len(s) <= 3:
        return sign + s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return sign + ",".join(parts) + "," + tail


app.add_template_filter(fmt_inr, "fmt_inr")


def _to_float(value, default=0.0):
    """Forgiving number reader for display and quote maths, so one bad value
    already sitting in the database can never crash a page."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _advance_pct(settings):
    pct = _to_float(settings.get("advance_percent"), 25.0)
    return pct if 0 <= pct <= 100 else 25.0


def _safe_next(target, fallback):
    """Only allow redirects to a page inside this app."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return fallback


_PLAIN_NUMBER = re.compile(r"^[+-]?[\d\s()-]+$")


def _csv_cell(value):
    """Stop Excel/Sheets from running a cell as a formula (a name starting with
    '=' or '@', say). Phone numbers like +91 98... are left alone."""
    if value is None:
        return ""
    text = str(value)
    if text and (text[0] in "=@\t\r" or (text[0] in "+-" and not _PLAIN_NUMBER.match(text))):
        return "'" + text
    return text


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route("/register", methods=["GET", "POST"])
def register():
    """Bootstrap-only. Works exactly once, when the users table is empty, so the
    very first admin account can be created without touching the database by
    hand. After that it always redirects to login. New partners are added by an
    admin from Settings > Partners instead of self-signup.

    Set DISABLE_REGISTRATION=1 to block registration entirely (staging/production
    safety: prevents open first-user signup on a fresh database).
    """
    if os.environ.get("DISABLE_REGISTRATION"):
        flash("Registration is disabled on this server.", "error")
        return redirect(url_for("login"))

    db = get_db()
    any_user = db.execute("SELECT id FROM users LIMIT 1").fetchone()
    if any_user is not None:
        flash("Sign-up is closed. Ask your admin to create your account from Settings.", "error")
        return redirect(url_for("login"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        name = request.form.get("name", "").strip()
        if not email or not password or not name:
            flash("Name, email and password are all required.", "error")
            return render_template("register.html")
        db.execute(
            "INSERT INTO users (email, password, name, created_at, is_admin, is_active) VALUES (?, ?, ?, ?, 1, 1)",
            (email, generate_password_hash(password), name, now_str()),
        )
        db.commit()
        flash("Admin account created. Please log in.", "success")
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        if _is_rate_limited(ip):
            flash("Too many failed login attempts. Please wait a few minutes and try again.", "error")
            return render_template("login.html")
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is None or not check_password_hash(user["password"], password):
            _record_failed_login(ip)
            log_audit("login_failed", "user", None, new_values={"email": email, "ip": ip})
            flash("Incorrect email or password.", "error")
            return render_template("login.html")
        if not user["is_active"]:
            flash("Your access has been disabled. Contact your admin.", "error")
            return render_template("login.html")
        _clear_failed_logins(ip)
        session["user_id"] = user["id"]
        log_audit("login", "user", user["id"], new_values={"ip": ip})
        return redirect(url_for("enquiries"))
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/account/password", methods=["GET", "POST"])
@login_required
def account_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        user = get_current_user()
        if not check_password_hash(user["password"], current):
            flash("Current password is incorrect.", "error")
        elif len(new) < 6:
            flash("New password must be at least 6 characters.", "error")
        elif new != confirm:
            flash("New password and confirmation don't match.", "error")
        else:
            db = get_db()
            db.execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(new), user["id"]))
            db.commit()
            log_audit("password_change", "user", user["id"])
            flash("Password updated.", "success")
            return redirect(url_for("enquiries"))
    return render_template("account_password.html")


# ---------------------------------------------------------------------------
# Enquiries
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return redirect(url_for("dashboard"))


ARCHIVE_DAYS = 180  # ~6 months


@app.route("/enquiries")
@login_required
def enquiries():
    q = request.args.get("q", "").strip()
    product_filter = request.args.get("product", "").strip()
    delivery_from = request.args.get("delivery_from", "").strip()
    delivery_to = request.args.get("delivery_to", "").strip()
    sort = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "asc")
    status_filter = request.args.get("status", "").strip()
    partner_filter = request.args.get("partner", "").strip()
    salesperson_id = request.args.get("salesperson_id", "").strip()
    followup_due = request.args.get("followup_due", "").strip()
    source_filter = request.args.get("source", "").strip()

    results = _query_enquiries(q, product_filter, delivery_from, delivery_to, sort, sort_dir,
                               bucket="active", status_filter=status_filter, partner_filter=partner_filter,
                               salesperson_id=salesperson_id, followup_due=followup_due, source_filter=source_filter)

    db = get_db()
    all_categories = [
        r["product_category"] for r in db.execute(
            "SELECT DISTINCT product_category FROM enquiry_items "
            "WHERE product_category IS NOT NULL AND product_category != '' ORDER BY product_category"
        ).fetchall()
    ]
    all_salespeople = db.execute("SELECT * FROM salespersons WHERE is_active=1 ORDER BY name").fetchall()
    all_sources = db.execute("SELECT * FROM enquiry_sources WHERE is_active=1 ORDER BY name").fetchall()

    def sort_link(col):
        next_dir = "desc" if sort == col and sort_dir == "asc" else "asc"
        return url_for("enquiries", q=q or None, product=product_filter or None,
                        delivery_from=delivery_from or None, delivery_to=delivery_to or None,
                        sort=col, dir=next_dir)

    # Pagination
    page_size = 25
    total_count = len(results)
    total_pages = max(1, math.ceil(total_count / page_size))
    try:
        page = int(request.args.get("page", "1"))
    except (ValueError, TypeError):
        page = 1
    page = max(1, min(page, total_pages))
    paginated = results[(page - 1) * page_size : page * page_size]

    return render_template(
        "list.html", enquiries=paginated, q=q, product_filter=product_filter,
        delivery_from=delivery_from, delivery_to=delivery_to, all_categories=all_categories,
        sort=sort, sort_dir=sort_dir, sort_link=sort_link, archive=False,
        status_filter=status_filter, partner_filter=partner_filter,
        salesperson_id=salesperson_id, followup_due=followup_due, source_filter=source_filter,
        all_salespeople=all_salespeople, all_sources=all_sources,
        page=page, total_pages=total_pages, total_count=total_count,
    )


@app.route("/enquiries/archive")
@login_required
def enquiries_archive():
    q = request.args.get("q", "").strip()
    product_filter = request.args.get("product", "").strip()
    delivery_from = request.args.get("delivery_from", "").strip()
    delivery_to = request.args.get("delivery_to", "").strip()
    sort = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "asc")

    results = _query_enquiries(q, product_filter, delivery_from, delivery_to, sort, sort_dir, bucket="archive")

    db = get_db()
    all_categories = [
        r["product_category"] for r in db.execute(
            "SELECT DISTINCT product_category FROM enquiry_items "
            "WHERE product_category IS NOT NULL AND product_category != '' ORDER BY product_category"
        ).fetchall()
    ]

    def sort_link(col):
        next_dir = "desc" if sort == col and sort_dir == "asc" else "asc"
        return url_for("enquiries_archive", q=q or None, product=product_filter or None,
                        delivery_from=delivery_from or None, delivery_to=delivery_to or None,
                        sort=col, dir=next_dir)

    return render_template(
        "list.html", enquiries=results, q=q, product_filter=product_filter,
        delivery_from=delivery_from, delivery_to=delivery_to, all_categories=all_categories,
        sort=sort, sort_dir=sort_dir, sort_link=sort_link, archive=True,
        status_filter="", partner_filter="", salesperson_id="", followup_due="", source_filter="",
        all_salespeople=[], all_sources=[],
    )


@app.route("/enquiries/export")
@login_required
def enquiries_export():
    q = request.args.get("q", "").strip()
    product_filter = request.args.get("product", "").strip()
    delivery_from = request.args.get("delivery_from", "").strip()
    delivery_to = request.args.get("delivery_to", "").strip()
    sort = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "asc")
    bucket = "archive" if request.args.get("archive") == "1" else "active"
    results = _query_enquiries(q, product_filter, delivery_from, delivery_to, sort, sort_dir, bucket=bucket)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Customer", "Company", "Phone", "Email", "Enquiry Date", "Delivery Date", "Products", "Partner", "Order"])
    for r in results:
        e = r["e"]
        writer.writerow([_csv_cell(v) for v in [
            e["customer_name"], e["company_name"] or "", e["phone"], e["email"] or "",
            e["enquiry_date"] or "", e["delivery_date"] or "", r["product_summary"],
            e["partner_name"], "Yes" if r["confirmed"] else "No",
        ]])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={'archive' if bucket == 'archive' else 'enquiries'}.csv"},
    )


MAX_ITEMS = 10


def _parse_item_slots(form):
    """Read item_1_* .. item_10_* fields from a submitted form. A slot counts
    as filled if it has a product category or a rate, empty trailing slots
    (from the "+ Add another product" UI) are simply ignored.
    Extended in Phase 3 to also read supply_type_id, unit_id, item_delivery_date,
    product_category_id — backward-compatible (new fields default to None)."""
    slots = []
    for n in range(1, MAX_ITEMS + 1):
        category = form.get(f"item_{n}_product_category", "").strip()
        rate = form.get(f"item_{n}_rate", "").strip()
        if not category and not rate:
            continue
        qty_raw = form.get(f"item_{n}_quantity", "").strip()
        try:
            rate_val = float(rate) if rate else None
            qty_val = float(qty_raw) if qty_raw else 1.0
        except ValueError:
            raise ValueError(f"Product {n}: rate and quantity must be numbers.")
        if (rate_val is not None and rate_val < 0) or qty_val <= 0:
            raise ValueError(f"Product {n}: rate can't be negative and quantity must be above zero.")

        def _int_or_none(key):
            v = form.get(key, "").strip()
            try:
                return int(v) if v else None
            except ValueError:
                return None

        slots.append({
            "item_id": form.get(f"item_{n}_id", "").strip(),
            "product_category": category,
            "specs": form.get(f"item_{n}_specs", "").strip(),
            "rate": rate_val,
            "rate_unit": form.get(f"item_{n}_rate_unit", "").strip(),
            "quantity": qty_val,
            "delete": form.get(f"item_{n}_delete") == "1",
            # Phase 3 fields
            "supply_type_id": _int_or_none(f"item_{n}_supply_type_id"),
            "unit_id": _int_or_none(f"item_{n}_unit_id"),
            "item_delivery_date": form.get(f"item_{n}_item_delivery_date", "").strip() or None,
            "product_category_id": _int_or_none(f"item_{n}_product_category_id"),
        })
    return slots


def _check_enquiry_form(form):
    """Server-side backstop for the form. Returns (items, error_message)."""
    for field, label in (("customer_name", "Customer name"), ("phone", "Phone"), ("partner_name", "Partner name")):
        if not form.get(field, "").strip():
            return None, f"{label} is required."
    try:
        return _parse_item_slots(form), None
    except ValueError as exc:
        return None, str(exc)


@app.route("/enquiry/add", methods=["GET", "POST"])
@login_required
def enquiry_add():
    if request.method == "POST":
        parsed_items, error = _check_enquiry_form(request.form)
        if error:
            flash(error + " Nothing was saved, please try again.", "error")
            return redirect(url_for("enquiry_add"))
        db = get_db()
        ts = now_str()

        def _int_field(name):
            v = request.form.get(name, "").strip()
            try:
                return int(v) if v else None
            except ValueError:
                return None

        cur = db.execute(
            """INSERT INTO enquiries
               (customer_name, company_name, phone, email, delivery_date, enquiry_date,
                partner_name, user_id, created_at, updated_at,
                customer_id, enquiry_source_id, salesperson_id, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'qualified')""",
            (
                request.form.get("customer_name", "").strip(),
                request.form.get("company_name", "").strip(),
                request.form.get("phone", "").strip(),
                request.form.get("email", "").strip(),
                request.form.get("delivery_date", "").strip(),
                request.form.get("enquiry_date", "").strip() or today_ist().isoformat(),
                request.form.get("partner_name", "").strip(),
                session["user_id"],
                ts,
                ts,
                _int_field("customer_id"),
                _int_field("enquiry_source_id"),
                _int_field("salesperson_id"),
            ),
        )
        eid = cur.lastrowid

        items = parsed_items
        if not items:
            # Nobody filled in even one product, keep the old single-field
            # behaviour so this still works exactly like before for the
            # common case of one product.
            items = [{
                "product_category": "", "specs": "", "rate": None,
                "rate_unit": "", "quantity": 1,
                "supply_type_id": None, "unit_id": None,
                "item_delivery_date": None, "product_category_id": None,
            }]
        for item in items:
            db.execute(
                """INSERT INTO enquiry_items
                   (enquiry_id, product_category, specs, rate, rate_unit, quantity,
                    supply_type_id, unit_id, item_delivery_date, product_category_id,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (eid, item["product_category"], item["specs"], item["rate"],
                 item["rate_unit"], item["quantity"],
                 item.get("supply_type_id"), item.get("unit_id"),
                 item.get("item_delivery_date"), item.get("product_category_id"),
                 ts, ts),
            )
        db.commit()
        log_audit("enquiry_create", "enquiry", eid,
                  new_values={"customer_name": request.form.get("customer_name", "").strip(),
                              "partner_name": request.form.get("partner_name", "").strip()})
        flash("Enquiry added.", "success")
        return redirect(url_for("enquiries"))
    db = get_db()
    product_categories = db.execute(
        "SELECT * FROM product_categories WHERE is_active=1 ORDER BY material, sort_order, name"
    ).fetchall()
    enquiry_sources = db.execute("SELECT * FROM enquiry_sources WHERE is_active=1 ORDER BY name").fetchall()
    salespeople = db.execute("SELECT * FROM salespersons WHERE is_active=1 ORDER BY name").fetchall()
    supply_types = db.execute("SELECT * FROM supply_types WHERE is_active=1 ORDER BY name").fetchall()
    units = db.execute("SELECT * FROM units WHERE is_active=1 ORDER BY name").fetchall()
    return render_template("form.html", enquiry=None, items=[], today=today_ist().isoformat(),
                           product_categories=product_categories,
                           enquiry_sources=enquiry_sources, salespeople=salespeople,
                           supply_types=supply_types, units=units)


@app.route("/enquiry/<int:eid>")
@login_required
def enquiry_detail(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ? ORDER BY id", (eid,)).fetchall()
    items_with_stage = [{"item": i, "stage": _current_stage(i) if i["confirmed"] else None} for i in items]

    # Phase 3: gather extra data for the enhanced detail view
    quotations = db.execute(
        "SELECT * FROM quotations WHERE enquiry_id = ? ORDER BY version DESC", (eid,)
    ).fetchall()
    followups = db.execute(
        "SELECT * FROM enquiry_followups WHERE enquiry_id = ? ORDER BY followup_date DESC", (eid,)
    ).fetchall()
    invoices_list = db.execute(
        "SELECT * FROM invoices WHERE enquiry_id = ? ORDER BY invoice_date DESC, id DESC", (eid,)
    ).fetchall()
    # Dispatch records per item
    dispatch_map = {}
    for item in items:
        dispatch_map[item["id"]] = db.execute(
            "SELECT * FROM dispatches WHERE enquiry_item_id = ? ORDER BY dispatch_date", (item["id"],)
        ).fetchall()
    # Lost reasons and other master data for action forms
    lost_reasons = db.execute("SELECT * FROM lost_reasons WHERE is_active=1 ORDER BY name").fetchall()
    status_label = _enquiry_status_label(enquiry["status"] if enquiry["status"] else "qualified")

    return render_template(
        "detail.html", enquiry=enquiry, items=items_with_stage,
        quotations=quotations, followups=followups, invoices_list=invoices_list,
        dispatch_map=dispatch_map, lost_reasons=lost_reasons, status_label=status_label,
    )


@app.route("/enquiry/<int:eid>/invoice", methods=["POST"])
@login_required
def enquiry_invoice_update(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    new_inv_no = request.form.get("tax_invoice_no", "").strip()
    new_inv_date = request.form.get("tax_invoice_date", "").strip()
    old_vals = {"tax_invoice_no": enquiry["tax_invoice_no"], "tax_invoice_date": enquiry["tax_invoice_date"]}
    db.execute(
        "UPDATE enquiries SET tax_invoice_no = ?, tax_invoice_date = ?, updated_at = ? WHERE id = ?",
        (new_inv_no, new_inv_date, now_str(), eid),
    )
    db.commit()
    log_audit("invoice_update", "enquiry", eid,
              old_values=old_vals,
              new_values={"tax_invoice_no": new_inv_no, "tax_invoice_date": new_inv_date})
    flash("Tax invoice number updated.", "success")
    return redirect(url_for("enquiry_detail", eid=eid))


@app.route("/enquiry/<int:eid>/edit", methods=["GET", "POST"])
@login_required
def enquiry_edit(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    if request.method == "POST":
        parsed_items, error = _check_enquiry_form(request.form)
        if error:
            flash(error + " Nothing was saved, please try again.", "error")
            return redirect(url_for("enquiry_edit", eid=eid))
        old_vals = {
            "customer_name": enquiry["customer_name"],
            "company_name": enquiry["company_name"],
            "phone": enquiry["phone"],
            "email": enquiry["email"],
            "delivery_date": enquiry["delivery_date"],
            "enquiry_date": enquiry["enquiry_date"],
            "partner_name": enquiry["partner_name"],
        }
        new_customer = request.form.get("customer_name", "").strip()
        new_company  = request.form.get("company_name", "").strip()
        new_phone    = request.form.get("phone", "").strip()
        new_email    = request.form.get("email", "").strip()
        new_delivery = request.form.get("delivery_date", "").strip()
        new_enq_date = request.form.get("enquiry_date", "").strip() or enquiry["enquiry_date"] or today_ist().isoformat()
        new_partner  = request.form.get("partner_name", "").strip()

        def _int_field(name):
            v = request.form.get(name, "").strip()
            try:
                return int(v) if v else None
            except ValueError:
                return None

        new_customer_id = _int_field("customer_id")
        new_source_id   = _int_field("enquiry_source_id")
        new_sp_id       = _int_field("salesperson_id")

        db.execute(
            """UPDATE enquiries SET customer_name=?, company_name=?, phone=?, email=?,
               delivery_date=?, enquiry_date=?, partner_name=?,
               customer_id=?, enquiry_source_id=?, salesperson_id=?,
               updated_at=? WHERE id=?""",
            (new_customer, new_company, new_phone, new_email,
             new_delivery, new_enq_date, new_partner,
             new_customer_id, new_source_id, new_sp_id,
             now_str(), eid),
        )
        ts = now_str()
        for item in parsed_items:
            if item["item_id"]:
                if item["delete"]:
                    db.execute("DELETE FROM enquiry_items WHERE id = ? AND enquiry_id = ?", (item["item_id"], eid))
                else:
                    db.execute(
                        """UPDATE enquiry_items SET product_category=?, specs=?, rate=?, rate_unit=?,
                           quantity=?, supply_type_id=?, unit_id=?, item_delivery_date=?,
                           product_category_id=?, updated_at=? WHERE id=? AND enquiry_id=?""",
                        (item["product_category"], item["specs"], item["rate"], item["rate_unit"],
                         item["quantity"],
                         item.get("supply_type_id"), item.get("unit_id"),
                         item.get("item_delivery_date"), item.get("product_category_id"),
                         ts, item["item_id"], eid),
                    )
            elif not item["delete"]:
                db.execute(
                    """INSERT INTO enquiry_items
                       (enquiry_id, product_category, specs, rate, rate_unit, quantity,
                        supply_type_id, unit_id, item_delivery_date, product_category_id,
                        created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (eid, item["product_category"], item["specs"], item["rate"],
                     item["rate_unit"], item["quantity"],
                     item.get("supply_type_id"), item.get("unit_id"),
                     item.get("item_delivery_date"), item.get("product_category_id"),
                     ts, ts),
                )
        db.commit()
        log_audit("enquiry_edit", "enquiry", eid,
                  old_values=old_vals,
                  new_values={"customer_name": new_customer, "company_name": new_company,
                              "phone": new_phone, "email": new_email,
                              "delivery_date": new_delivery, "enquiry_date": new_enq_date,
                              "partner_name": new_partner})
        flash("Enquiry updated.", "success")
        return redirect(url_for("enquiry_detail", eid=eid))
    items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ? ORDER BY id", (eid,)).fetchall()
    product_categories = db.execute(
        "SELECT * FROM product_categories WHERE is_active=1 ORDER BY material, sort_order, name"
    ).fetchall()
    enquiry_sources = db.execute("SELECT * FROM enquiry_sources WHERE is_active=1 ORDER BY name").fetchall()
    salespeople = db.execute("SELECT * FROM salespersons WHERE is_active=1 ORDER BY name").fetchall()
    supply_types = db.execute("SELECT * FROM supply_types WHERE is_active=1 ORDER BY name").fetchall()
    units = db.execute("SELECT * FROM units WHERE is_active=1 ORDER BY name").fetchall()
    return render_template("form.html", enquiry=enquiry, items=items, today=today_ist().isoformat(),
                           product_categories=product_categories,
                           enquiry_sources=enquiry_sources, salespeople=salespeople,
                           supply_types=supply_types, units=units)


@app.route("/enquiry/<int:eid>/delete", methods=["POST"])
@login_required
@admin_required
def enquiry_delete(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    old_vals = {"customer_name": enquiry["customer_name"], "company_name": enquiry["company_name"],
                "phone": enquiry["phone"], "partner_name": enquiry["partner_name"]}
    db.execute("DELETE FROM enquiry_items WHERE enquiry_id = ?", (eid,))
    db.execute("DELETE FROM orders WHERE enquiry_id = ?", (eid,))
    db.execute("DELETE FROM enquiries WHERE id = ?", (eid,))
    db.commit()
    log_audit("enquiry_delete", "enquiry", eid, old_values=old_vals)
    flash(f"Deleted enquiry for {enquiry['customer_name']}.", "success")
    return redirect(url_for("enquiries"))


# ---------------------------------------------------------------------------
# Orders (payment tracking) - per product line, with a bulk "whole order" action
# ---------------------------------------------------------------------------

STAGE_ORDER = ["confirmed", "advance", "dispatched", "balance"]
STAGE_RANK = {"confirmed": 0, "advance": 1, "dispatched": 2, "balance": 3}
STAGE_LABEL = {"confirmed": "Confirmed", "advance": "Advance", "dispatched": "Dispatched", "balance": "Balance"}
NEXT_ACTION_LABEL = {
    "confirmed": "Mark advance received",
    "advance": "Mark dispatched",
    "dispatched": "Mark balance received",
    "balance": None,
}


def _current_stage(item):
    """Which pipeline stage an already-confirmed item is currently sitting at,
    waiting to move to the next one. Works on any row with the 4 stage flags,
    an enquiry_items row here."""
    if not item["balance_received"]:
        if not item["dispatched"]:
            if not item["advance_received"]:
                return "confirmed"
            return "advance"
        return "dispatched"
    return "balance"


def _advance_item(db, item, ts):
    stage = _current_stage(item)
    if stage == "confirmed":
        db.execute("UPDATE enquiry_items SET advance_received=1, advance_received_date=?, updated_at=? WHERE id=?", (ts, ts, item["id"]))
    elif stage == "advance":
        db.execute("UPDATE enquiry_items SET dispatched=1, dispatched_date=?, updated_at=? WHERE id=?", (ts, ts, item["id"]))
    elif stage == "dispatched":
        db.execute("UPDATE enquiry_items SET balance_received=1, balance_received_date=?, updated_at=? WHERE id=?", (ts, ts, item["id"]))


@app.route("/enquiry/<int:eid>/item/<int:item_id>/order", methods=["POST"])
@login_required
def item_order_update(eid, item_id):
    db = get_db()
    item = db.execute("SELECT * FROM enquiry_items WHERE id = ? AND enquiry_id = ?", (item_id, eid)).fetchone()
    if item is None:
        flash("Product line not found.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))

    confirmed = 1 if request.form.get("confirmed") else 0
    advance_received = 1 if request.form.get("advance_received") else 0
    dispatched = 1 if request.form.get("dispatched") else 0
    balance_received = 1 if request.form.get("balance_received") else 0

    # Phase 3: Forward cascade REMOVED per spec. Each flag is now set independently.
    # Historical data with existing cascade is preserved; new updates do not cascade.
    # Note: the advance-stage button (item_order_advance_stage) still advances one step at a time.

    ts = now_str()
    db.execute(
        """UPDATE enquiry_items SET confirmed=?, confirmed_date=?, advance_received=?, advance_received_date=?,
           dispatched=?, dispatched_date=?, balance_received=?, balance_received_date=?, updated_at=?
           WHERE id=?""",
        (
            confirmed,
            ts if confirmed and not item["confirmed"] else item["confirmed_date"],
            advance_received,
            ts if advance_received and not item["advance_received"] else item["advance_received_date"],
            dispatched,
            ts if dispatched and not item["dispatched"] else item["dispatched_date"],
            balance_received,
            ts if balance_received and not item["balance_received"] else item["balance_received_date"],
            ts,
            item["id"],
        ),
    )
    db.commit()
    log_audit("order_status_update", "enquiry_item", item_id,
              old_values={"confirmed": item["confirmed"], "advance_received": item["advance_received"],
                          "dispatched": item["dispatched"], "balance_received": item["balance_received"]},
              new_values={"confirmed": confirmed, "advance_received": advance_received,
                          "dispatched": dispatched, "balance_received": balance_received,
                          "enquiry_id": eid})
    flash("Product line status updated.", "success")
    return redirect(url_for("enquiry_detail", eid=eid))


@app.route("/enquiry/<int:eid>/order/advance-all", methods=["POST"])
@login_required
def order_advance_all(eid):
    """Bulk action: move every confirmed product line in this order forward
    one step, the "advance the entire order" option, as opposed to advancing
    one product line at a time from the enquiry detail page."""
    db = get_db()
    items = db.execute(
        "SELECT * FROM enquiry_items WHERE enquiry_id = ? AND confirmed = 1", (eid,)
    ).fetchall()
    if items:
        bottleneck = min(STAGE_RANK[_current_stage(i)] for i in items)
        ts = now_str()
        for i in items:
            if STAGE_RANK[_current_stage(i)] == bottleneck:
                _advance_item(db, i, ts)
        db.commit()
    return redirect(url_for("orders_page"))


def _query_orders(show_completed, sort, sort_dir):
    db = get_db()
    enquiry_rows = db.execute(
        """SELECT DISTINCT e.* FROM enquiries e
           JOIN enquiry_items i ON i.enquiry_id = e.id
           WHERE i.confirmed = 1"""
    ).fetchall()

    today_str = today_ist().isoformat()
    items = []
    for e in enquiry_rows:
        all_items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ?", (e["id"],)).fetchall()
        confirmed_items = [i for i in all_items if i["confirmed"]]
        stage = min((STAGE_RANK[_current_stage(i)] for i in confirmed_items), default=0)
        stage = STAGE_ORDER[stage]
        if stage == "balance" and not show_completed:
            continue
        overdue = (
            e["delivery_date"]
            and e["delivery_date"] < today_str
            and any(not i["balance_received"] for i in confirmed_items)
        )
        unconfirmed_items = [i for i in all_items if not i["confirmed"]]
        product_summary = ", ".join(i["product_category"] for i in confirmed_items if i["product_category"]) or "-"
        if unconfirmed_items:
            unconfirmed_names = ", ".join(i["product_category"] or "product" for i in unconfirmed_items)
            product_summary += f" (+ {unconfirmed_names}, not yet confirmed)"
        overdue_days = 0
        if overdue:
            try:
                overdue_days = (today_ist() - date.fromisoformat(e["delivery_date"][:10])).days
            except ValueError:
                overdue_days = 0
        items.append({
            "row": e,
            "overdue": overdue,
            "overdue_days": overdue_days,
            "stage_index": STAGE_RANK[stage],
            "stage": stage,
            "stage_label": STAGE_LABEL[stage],
            "next_label": NEXT_ACTION_LABEL[stage],
            "product_summary": product_summary,
            "item_count": len(confirmed_items),
            "has_unconfirmed": bool(unconfirmed_items),
            "mixed_stage": len({_current_stage(i) for i in confirmed_items}) > 1,
        })

    sort_keys = {
        "customer": lambda i: (i["row"]["customer_name"] or "").lower(),
        "product": lambda i: i["product_summary"].lower(),
        "delivery": lambda i: i["row"]["delivery_date"] or "9999-99-99",
        "stage": lambda i: STAGE_RANK[i["stage"]],
    }
    if sort in sort_keys:
        items.sort(key=sort_keys[sort], reverse=(sort_dir == "desc"))
    else:
        # Default: active stages first, then earliest delivery date within a stage.
        items.sort(key=lambda i: (STAGE_RANK[i["stage"]], i["row"]["delivery_date"] or "9999-99-99"))
    return items


@app.route("/orders")
@login_required
def orders_page():
    show_completed = request.args.get("show_completed") == "1"
    sort = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "asc")
    items = _query_orders(show_completed, sort, sort_dir)

    def sort_link(col):
        next_dir = "desc" if sort == col and sort_dir == "asc" else "asc"
        return url_for("orders_page", show_completed=1 if show_completed else None, sort=col, dir=next_dir)

    return render_template(
        "orders.html", items=items, show_completed=show_completed,
        sort=sort, sort_dir=sort_dir, sort_link=sort_link,
    )


@app.route("/orders/export")
@login_required
def orders_export():
    show_completed = request.args.get("show_completed") == "1"
    sort = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "asc")
    items = _query_orders(show_completed, sort, sort_dir)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Customer", "Company", "Products", "Delivery Date", "Stage", "Overdue", "Tax Invoice No.", "Tax Invoice Date"])
    for item in items:
        e = item["row"]
        writer.writerow([_csv_cell(v) for v in [
            e["customer_name"], e["company_name"] or "", item["product_summary"],
            e["delivery_date"] or "", item["stage_label"], "Yes" if item["overdue"] else "No",
            e["tax_invoice_no"] or "", e["tax_invoice_date"] or "",
        ]])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=orders.csv"},
    )


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

PERIODS = {
    "today": "Today",
    "week": "Last 7 days",
    "month": "This month",
    "year": "This year",
    "all": "All time",
}


def _period_range(period, today):
    if period == "today":
        return today, today
    if period == "week":
        return today - timedelta(days=6), today
    if period == "month":
        return today.replace(day=1), today
    if period == "year":
        return today.replace(month=1, day=1), today
    return None, None  # "all"


PIPELINE_LABELS = ["Confirmed", "Advance received", "Dispatched", "Balance received"]


# (Old dashboard and settings_page routes removed — replaced by Phase 4 versions below)


@app.route("/settings/partners")
@login_required
@admin_required
def partners_page():
    db = get_db()
    users = db.execute("SELECT * FROM users ORDER BY created_at ASC").fetchall()
    return render_template("partners.html", users=users)


@app.route("/settings/partners/add", methods=["POST"])
@login_required
@admin_required
def partners_add():
    db = get_db()
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    if not name or not email or not password:
        flash("Name, email and a temporary password are all required.", "error")
        return redirect(url_for("partners_page"))
    existing = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing:
        flash("That email already has an account.", "error")
        return redirect(url_for("partners_page"))
    db.execute(
        "INSERT INTO users (email, password, name, created_at, is_admin, is_active) VALUES (?, ?, ?, ?, 0, 1)",
        (email, generate_password_hash(password), name, now_str()),
    )
    db.commit()
    new_uid = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()["id"]
    log_audit("partner_add", "user", new_uid, new_values={"name": name, "email": email})
    flash(f"Account created for {name}. Share the temporary password with them directly, they can change it under Account.", "success")
    return redirect(url_for("partners_page"))


@app.route("/settings/partners/<int:uid>/toggle-active", methods=["POST"])
@login_required
@admin_required
def partners_toggle_active(uid):
    if uid == session.get("user_id"):
        flash("You can't disable your own account.", "error")
        return redirect(url_for("partners_page"))
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if user is None:
        flash("Account not found.", "error")
        return redirect(url_for("partners_page"))
    new_status = 0 if user["is_active"] else 1
    db.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_status, uid))
    db.commit()
    log_audit("partner_toggle_active", "user", uid,
              old_values={"is_active": user["is_active"], "name": user["name"]},
              new_values={"is_active": new_status})
    flash(f"{user['name']} {'enabled' if new_status else 'disabled'}.", "success")
    return redirect(url_for("partners_page"))


@app.route("/settings/partners/<int:uid>/toggle-admin", methods=["POST"])
@login_required
@admin_required
def partners_toggle_admin(uid):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if user is None:
        flash("Account not found.", "error")
        return redirect(url_for("partners_page"))
    if user["is_admin"]:
        admin_count = db.execute("SELECT COUNT(*) c FROM users WHERE is_admin = 1").fetchone()["c"]
        if admin_count <= 1:
            flash("Can't remove the last admin. Make someone else admin first.", "error")
            return redirect(url_for("partners_page"))
    new_status = 0 if user["is_admin"] else 1
    db.execute("UPDATE users SET is_admin = ? WHERE id = ?", (new_status, uid))
    db.commit()
    log_audit("partner_toggle_admin", "user", uid,
              old_values={"is_admin": user["is_admin"], "name": user["name"]},
              new_values={"is_admin": new_status})
    flash(f"{user['name']} {'is now' if new_status else 'is no longer'} an admin.", "success")
    return redirect(url_for("partners_page"))


@app.route("/settings/backup")
@login_required
@admin_required
def settings_backup():
    """Download a consistent copy of the whole database (admin only)."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect(DB_PATH)
        dst = sqlite3.connect(tmp_path)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp_path, "rb") as fh:
            data = fh.read()
    finally:
        os.remove(tmp_path)
    stamp = datetime.now(IST).strftime("%Y-%m-%d_%H%M")
    return Response(
        data,
        mimetype="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename=vardhaman-backup-{stamp}.db"},
    )


# ---------------------------------------------------------------------------
# Quotes
# ---------------------------------------------------------------------------

def build_quote_text(enquiry, items, settings):
    advance_pct = _advance_pct(settings)

    product_lines = []
    grand_total = 0
    for item in items:
        rate = _to_float(item["rate"])
        quantity = _to_float(item["quantity"], 1.0) or 1.0
        rate = int(rate) if rate == int(rate) else rate
        quantity = int(quantity) if quantity == int(quantity) else quantity
        subtotal = round(rate * quantity, 2)
        grand_total += subtotal
        raw_unit = (item["rate_unit"] or "unit").strip()
        unit_noun = raw_unit[4:].strip() if raw_unit.lower().startswith("per ") else raw_unit
        product_lines.append(f"- {item['product_category'] or 'Product'}: {quantity} {unit_noun} x Rs. {inr(rate)} = Rs. {inr(subtotal)}")
        if item["specs"]:
            product_lines.append(f"  Specs: {item['specs']}")

    grand_total = round(grand_total, 2)
    advance_amt = round(grand_total * advance_pct / 100, 2)
    balance_amt = round(grand_total - advance_amt, 2)

    lines = [
        settings.get("company_name", ""),
        settings.get("company_location", ""),
        f"GST: {settings.get('gst_number', '')}",
        "",
        f"Quote for: {enquiry['customer_name']}" + (f" ({enquiry['company_name']})" if enquiry["company_name"] else ""),
        "",
        "Products:",
        *product_lines,
        "",
        f"Total: Rs. {inr(grand_total)}",
        "",
        f"Advance ({advance_pct:.0f}%): Rs. {inr(advance_amt)}",
        f"Balance ({100 - advance_pct:.0f}%): Rs. {inr(balance_amt)}",
        f"Balance due within {settings.get('balance_days', '30')} days of delivery",
        "",
        f"Delivery: {fdate(enquiry['delivery_date']) if enquiry['delivery_date'] else 'TBD'}",
        "",
        "Bank details:",
        f"  A/c name: {settings.get('bank_account_name', '')}",
        f"  A/c no: {settings.get('bank_account_number', '') or 'not set in Settings'}",
        f"  IFSC: {settings.get('bank_ifsc', '') or 'not set in Settings'}",
        f"  Bank: {settings.get('bank_name', '') or 'not set in Settings'}",
    ]
    return "\n".join(lines), grand_total, advance_amt, balance_amt


@app.route("/enquiry/<int:eid>/quote")
@login_required
def enquiry_quote(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ? ORDER BY id", (eid,)).fetchall()
    settings = get_settings()
    quote_text, total, advance_amt, balance_amt = build_quote_text(enquiry, items, settings)
    whatsapp_url = "https://wa.me/?text=" + urlquote(quote_text)
    return render_template(
        "quote.html",
        enquiry=enquiry,
        quote_text=quote_text,
        total=total,
        advance_amt=advance_amt,
        balance_amt=balance_amt,
        whatsapp_url=whatsapp_url,
    )


@app.route("/enquiry/<int:eid>/quote/email", methods=["POST"])
@login_required
def enquiry_quote_email(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    if not enquiry["email"]:
        flash("This enquiry has no customer email on file.", "error")
        return redirect(url_for("enquiry_quote", eid=eid))

    smtp_host = os.environ.get("SMTP_HOST")
    smtp_port = os.environ.get("SMTP_PORT", "587")
    smtp_user = os.environ.get("SMTP_USER")
    smtp_pass = os.environ.get("SMTP_PASS")
    smtp_from = os.environ.get("SMTP_FROM", smtp_user)

    if not all([smtp_host, smtp_user, smtp_pass]):
        flash(
            "Email isn't configured yet. Set SMTP_HOST, SMTP_USER, SMTP_PASS "
            "(and optionally SMTP_PORT, SMTP_FROM) as Railway env vars first.",
            "error",
        )
        return redirect(url_for("enquiry_quote", eid=eid))

    items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ? ORDER BY id", (eid,)).fetchall()
    settings = get_settings()
    quote_text, *_ = build_quote_text(enquiry, items, settings)

    msg = MIMEText(quote_text)
    msg["Subject"] = f"Quote from {settings.get('company_name', 'Vardhaman Elastomer')}"
    msg["From"] = smtp_from
    msg["To"] = enquiry["email"]

    try:
        with smtplib.SMTP(smtp_host, int(smtp_port)) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.sendmail(smtp_from, [enquiry["email"]], msg.as_string())
        flash(f"Quote emailed to {enquiry['email']}.", "success")
    except Exception as exc:  # noqa: BLE001 - surface the real error to the admin
        flash(f"Email failed to send: {exc}", "error")

    return redirect(url_for("enquiry_quote", eid=eid))


# ---------------------------------------------------------------------------
# Phase 2 Routes: Master data management
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Product Categories Master
# ---------------------------------------------------------------------------

@app.route("/settings/masters/products")
@login_required
@admin_required
def masters_products():
    db = get_db()
    categories = db.execute(
        "SELECT * FROM product_categories ORDER BY material, sort_order, name"
    ).fetchall()
    aliases = db.execute(
        "SELECT pa.*, pc.name as category_name FROM product_aliases pa "
        "JOIN product_categories pc ON pc.id = pa.product_category_id"
    ).fetchall()
    supply_types = db.execute("SELECT * FROM supply_types ORDER BY name").fetchall()
    return render_template("masters_products.html",
                           categories=categories, aliases=aliases, supply_types=supply_types)


@app.route("/settings/masters/products/add", methods=["POST"])
@login_required
@admin_required
def masters_products_add():
    db = get_db()
    name = request.form.get("name", "").strip()
    material = request.form.get("material", "").strip()
    valid_materials = ["PU", "Cast Nylon", "UHMWPE", "Other Products", "Non-product"]
    if not name:
        flash("Product category name is required.", "error")
        return redirect(url_for("masters_products"))
    if material not in valid_materials:
        flash("Invalid material type.", "error")
        return redirect(url_for("masters_products"))
    try:
        sort_order = int(request.form.get("sort_order", "100") or "100")
    except ValueError:
        sort_order = 100
    # Case-insensitive duplicate check
    existing = db.execute(
        "SELECT id FROM product_categories WHERE name = ? COLLATE NOCASE", (name,)
    ).fetchone()
    if existing:
        flash(f"A product category named '{name}' already exists.", "error")
        return redirect(url_for("masters_products"))
    ts = now_str()
    cur = db.execute(
        "INSERT INTO product_categories (name, material, is_active, sort_order, created_at, updated_at) VALUES (?,?,1,?,?,?)",
        (name, material, sort_order, ts, ts),
    )
    db.commit()
    log_audit("product_category_add", "product_category", cur.lastrowid,
              new_values={"name": name, "material": material, "sort_order": sort_order})
    flash(f"Product category '{name}' added.", "success")
    return redirect(url_for("masters_products"))


@app.route("/settings/masters/products/<int:cid>/edit", methods=["POST"])
@login_required
@admin_required
def masters_products_edit(cid):
    db = get_db()
    category = db.execute("SELECT * FROM product_categories WHERE id = ?", (cid,)).fetchone()
    if not category:
        flash("Category not found.", "error")
        return redirect(url_for("masters_products"))
    name = request.form.get("name", "").strip()
    material = request.form.get("material", "").strip()
    valid_materials = ["PU", "Cast Nylon", "UHMWPE", "Other Products", "Non-product"]
    if not name or material not in valid_materials:
        flash("Name and valid material are required.", "error")
        return redirect(url_for("masters_products"))
    try:
        sort_order = int(request.form.get("sort_order", "100") or "100")
    except ValueError:
        sort_order = 100
    # Check no conflict with another record
    conflict = db.execute(
        "SELECT id FROM product_categories WHERE name = ? COLLATE NOCASE AND id != ?", (name, cid)
    ).fetchone()
    if conflict:
        flash(f"Another category named '{name}' already exists.", "error")
        return redirect(url_for("masters_products"))
    old_vals = {"name": category["name"], "material": category["material"], "sort_order": category["sort_order"]}
    db.execute(
        "UPDATE product_categories SET name=?, material=?, sort_order=?, updated_at=? WHERE id=?",
        (name, material, sort_order, now_str(), cid),
    )
    db.commit()
    log_audit("product_category_edit", "product_category", cid,
              old_values=old_vals, new_values={"name": name, "material": material, "sort_order": sort_order})
    flash("Category updated.", "success")
    return redirect(url_for("masters_products"))


@app.route("/settings/masters/products/<int:cid>/toggle", methods=["POST"])
@login_required
@admin_required
def masters_products_toggle(cid):
    db = get_db()
    category = db.execute("SELECT * FROM product_categories WHERE id = ?", (cid,)).fetchone()
    if not category:
        flash("Category not found.", "error")
        return redirect(url_for("masters_products"))
    new_status = 0 if category["is_active"] else 1
    db.execute("UPDATE product_categories SET is_active=?, updated_at=? WHERE id=?",
               (new_status, now_str(), cid))
    db.commit()
    log_audit("product_category_toggle", "product_category", cid,
              old_values={"is_active": category["is_active"]},
              new_values={"is_active": new_status})
    flash(f"Category {'activated' if new_status else 'deactivated'}.", "success")
    return redirect(url_for("masters_products"))


@app.route("/settings/masters/products/<int:cid>/alias/add", methods=["POST"])
@login_required
@admin_required
def masters_products_alias_add(cid):
    db = get_db()
    alias = request.form.get("alias", "").strip()
    if not alias:
        flash("Alias cannot be empty.", "error")
        return redirect(url_for("masters_products"))
    existing = db.execute(
        "SELECT id FROM product_aliases WHERE alias = ? COLLATE NOCASE", (alias,)
    ).fetchone()
    if existing:
        flash(f"Alias '{alias}' already exists.", "error")
        return redirect(url_for("masters_products"))
    db.execute("INSERT INTO product_aliases (product_category_id, alias) VALUES (?,?)", (cid, alias))
    db.commit()
    log_audit("product_alias_add", "product_alias", cid, new_values={"alias": alias})
    flash(f"Alias '{alias}' added.", "success")
    return redirect(url_for("masters_products"))


@app.route("/settings/masters/products/<int:cid>/alias/<int:aid>/delete", methods=["POST"])
@login_required
@admin_required
def masters_products_alias_delete(cid, aid):
    db = get_db()
    alias_row = db.execute("SELECT * FROM product_aliases WHERE id=? AND product_category_id=?", (aid, cid)).fetchone()
    if not alias_row:
        flash("Alias not found.", "error")
        return redirect(url_for("masters_products"))
    db.execute("DELETE FROM product_aliases WHERE id=?", (aid,))
    db.commit()
    log_audit("product_alias_delete", "product_alias", aid, old_values={"alias": alias_row["alias"]})
    flash("Alias deleted.", "success")
    return redirect(url_for("masters_products"))


# ---------------------------------------------------------------------------
# Supply Types Master
# ---------------------------------------------------------------------------

@app.route("/settings/masters/supply-types")
@login_required
@admin_required
def masters_supply_types():
    db = get_db()
    supply_types = db.execute("SELECT * FROM supply_types ORDER BY name").fetchall()
    return render_template("masters_supply_types.html", supply_types=supply_types)


@app.route("/settings/masters/supply-types/add", methods=["POST"])
@login_required
@admin_required
def masters_supply_types_add():
    db = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        flash("Supply type name is required.", "error")
        return redirect(url_for("masters_supply_types"))
    existing = db.execute("SELECT id FROM supply_types WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
    if existing:
        flash(f"Supply type '{name}' already exists.", "error")
        return redirect(url_for("masters_supply_types"))
    cur = db.execute("INSERT INTO supply_types (name, is_active) VALUES (?,1)", (name,))
    db.commit()
    log_audit("supply_type_add", "supply_type", cur.lastrowid, new_values={"name": name})
    flash(f"Supply type '{name}' added.", "success")
    return redirect(url_for("masters_supply_types"))


@app.route("/settings/masters/supply-types/<int:sid>/toggle", methods=["POST"])
@login_required
@admin_required
def masters_supply_types_toggle(sid):
    db = get_db()
    st = db.execute("SELECT * FROM supply_types WHERE id=?", (sid,)).fetchone()
    if not st:
        flash("Supply type not found.", "error")
        return redirect(url_for("masters_supply_types"))
    new_status = 0 if st["is_active"] else 1
    db.execute("UPDATE supply_types SET is_active=? WHERE id=?", (new_status, sid))
    db.commit()
    log_audit("supply_type_toggle", "supply_type", sid,
              old_values={"is_active": st["is_active"]}, new_values={"is_active": new_status})
    flash(f"Supply type {'activated' if new_status else 'deactivated'}.", "success")
    return redirect(url_for("masters_supply_types"))


# ---------------------------------------------------------------------------
# Customers Master
# ---------------------------------------------------------------------------

# (Old masters_customers and masters_customer_profile removed — replaced by Phase 4 versions below)


@app.route("/masters/customers/add", methods=["POST"])
@login_required
@admin_required
def masters_customers_add():
    db = get_db()
    company_name = request.form.get("company_name", "").strip()
    if not company_name:
        flash("Company name is required.", "error")
        return redirect(url_for("masters_customers"))
    # Case-insensitive duplicate check (also check aliases)
    existing = db.execute(
        "SELECT id FROM customers WHERE company_name = ? COLLATE NOCASE", (company_name,)
    ).fetchone()
    if existing:
        flash(f"A customer named '{company_name}' already exists.", "error")
        return redirect(url_for("masters_customers"))
    alias_match = db.execute(
        "SELECT id FROM customer_aliases WHERE alias = ? COLLATE NOCASE", (company_name,)
    ).fetchone()
    if alias_match:
        flash(f"'{company_name}' already exists as an alias.", "error")
        return redirect(url_for("masters_customers"))
    industry_id = request.form.get("industry_id") or None
    if industry_id:
        try:
            industry_id = int(industry_id)
        except ValueError:
            industry_id = None
    contact_person = request.form.get("contact_person", "").strip() or None
    phone = request.form.get("phone", "").strip() or None
    email = request.form.get("email", "").strip() or None
    ts = now_str()
    cur = db.execute(
        "INSERT INTO customers (company_name, industry_id, contact_person, phone, email, is_active, created_at, updated_at) VALUES (?,?,?,?,?,1,?,?)",
        (company_name, industry_id, contact_person, phone, email, ts, ts),
    )
    db.commit()
    log_audit("customer_add", "customer", cur.lastrowid,
              new_values={"company_name": company_name, "industry_id": industry_id})
    flash(f"Customer '{company_name}' added.", "success")
    return redirect(url_for("masters_customers"))


@app.route("/masters/customers/<int:cid>/edit", methods=["POST"])
@login_required
@admin_required
def masters_customers_edit(cid):
    db = get_db()
    customer = db.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("masters_customers"))
    company_name = request.form.get("company_name", "").strip()
    if not company_name:
        flash("Company name is required.", "error")
        return redirect(url_for("masters_customer_profile", cid=cid))
    conflict = db.execute(
        "SELECT id FROM customers WHERE company_name = ? COLLATE NOCASE AND id != ?", (company_name, cid)
    ).fetchone()
    if conflict:
        flash(f"Another customer named '{company_name}' already exists.", "error")
        return redirect(url_for("masters_customer_profile", cid=cid))
    industry_id = request.form.get("industry_id") or None
    if industry_id:
        try:
            industry_id = int(industry_id)
        except ValueError:
            industry_id = None
    contact_person = request.form.get("contact_person", "").strip() or None
    phone = request.form.get("phone", "").strip() or None
    email = request.form.get("email", "").strip() or None
    old_vals = dict(customer)
    db.execute(
        "UPDATE customers SET company_name=?, industry_id=?, contact_person=?, phone=?, email=?, updated_at=? WHERE id=?",
        (company_name, industry_id, contact_person, phone, email, now_str(), cid),
    )
    db.commit()
    log_audit("customer_edit", "customer", cid,
              old_values={"company_name": customer["company_name"]},
              new_values={"company_name": company_name})
    flash("Customer updated.", "success")
    return redirect(url_for("masters_customer_profile", cid=cid))


@app.route("/masters/customers/<int:cid>/toggle", methods=["POST"])
@login_required
@admin_required
def masters_customers_toggle(cid):
    db = get_db()
    customer = db.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("masters_customers"))
    new_status = 0 if customer["is_active"] else 1
    db.execute("UPDATE customers SET is_active=?, updated_at=? WHERE id=?", (new_status, now_str(), cid))
    db.commit()
    log_audit("customer_toggle", "customer", cid,
              old_values={"is_active": customer["is_active"]},
              new_values={"is_active": new_status})
    flash(f"Customer {'activated' if new_status else 'deactivated'}.", "success")
    return redirect(url_for("masters_customers"))


@app.route("/masters/customers/<int:cid>/alias/add", methods=["POST"])
@login_required
@admin_required
def masters_customers_alias_add(cid):
    db = get_db()
    alias = request.form.get("alias", "").strip()
    if not alias:
        flash("Alias cannot be empty.", "error")
        return redirect(url_for("masters_customer_profile", cid=cid))
    existing = db.execute(
        "SELECT id FROM customer_aliases WHERE alias = ? COLLATE NOCASE", (alias,)
    ).fetchone()
    if existing:
        flash(f"Alias '{alias}' already exists.", "error")
        return redirect(url_for("masters_customer_profile", cid=cid))
    db.execute("INSERT INTO customer_aliases (customer_id, alias) VALUES (?,?)", (cid, alias))
    db.commit()
    log_audit("customer_alias_add", "customer_alias", cid, new_values={"alias": alias})
    flash(f"Alias '{alias}' added.", "success")
    return redirect(url_for("masters_customer_profile", cid=cid))


@app.route("/masters/customers/<int:cid>/alias/<int:aid>/delete", methods=["POST"])
@login_required
@admin_required
def masters_customers_alias_delete(cid, aid):
    db = get_db()
    alias_row = db.execute(
        "SELECT * FROM customer_aliases WHERE id=? AND customer_id=?", (aid, cid)
    ).fetchone()
    if not alias_row:
        flash("Alias not found.", "error")
        return redirect(url_for("masters_customer_profile", cid=cid))
    db.execute("DELETE FROM customer_aliases WHERE id=?", (aid,))
    db.commit()
    log_audit("customer_alias_delete", "customer_alias", aid, old_values={"alias": alias_row["alias"]})
    flash("Alias deleted.", "success")
    return redirect(url_for("masters_customer_profile", cid=cid))


# ---------------------------------------------------------------------------
# Simple Masters (generic)
# ---------------------------------------------------------------------------

_SIMPLE_MASTERS = {
    "industries": {
        "table": "industries", "label": "Industry", "label_plural": "Industries", "has_unit": False,
    },
    "units": {
        "table": "units", "label": "Unit", "label_plural": "Units", "has_unit": False,
    },
    "lost-reasons": {
        "table": "lost_reasons", "label": "Lost Reason", "label_plural": "Lost Reasons", "has_unit": False,
    },
    "enquiry-sources": {
        "table": "enquiry_sources", "label": "Enquiry Source", "label_plural": "Enquiry Sources", "has_unit": False,
    },
    "raw-materials": {
        "table": "raw_materials", "label": "Raw Material", "label_plural": "Raw Materials", "has_unit": True,
    },
}


@app.route("/settings/masters/<master>")
@login_required
@admin_required
def simple_master(master):
    if master not in _SIMPLE_MASTERS:
        flash("Unknown master.", "error")
        return redirect(url_for("settings_page"))
    cfg = _SIMPLE_MASTERS[master]
    db = get_db()
    rows = db.execute(f"SELECT * FROM {cfg['table']} ORDER BY name").fetchall()
    return render_template("masters_simple.html", master=cfg, master_key=master, rows=rows)


@app.route("/settings/masters/<master>/add", methods=["POST"])
@login_required
@admin_required
def simple_master_add(master):
    if master not in _SIMPLE_MASTERS:
        flash("Unknown master.", "error")
        return redirect(url_for("settings_page"))
    cfg = _SIMPLE_MASTERS[master]
    db = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        flash("Name is required.", "error")
        return redirect(url_for("simple_master", master=master))
    existing = db.execute(
        f"SELECT id FROM {cfg['table']} WHERE name = ? COLLATE NOCASE", (name,)
    ).fetchone()
    if existing:
        flash(f"'{name}' already exists.", "error")
        return redirect(url_for("simple_master", master=master))
    if cfg["has_unit"]:
        unit = request.form.get("unit", "").strip() or None
        cur = db.execute(f"INSERT INTO {cfg['table']} (name, unit, is_active) VALUES (?,?,1)", (name, unit))
    else:
        cur = db.execute(f"INSERT INTO {cfg['table']} (name, is_active) VALUES (?,1)", (name,))
    db.commit()
    log_audit(f"{cfg['table']}_add", cfg["table"], cur.lastrowid, new_values={"name": name})
    flash(f"'{name}' added.", "success")
    return redirect(url_for("simple_master", master=master))


@app.route("/settings/masters/<master>/<int:rid>/toggle", methods=["POST"])
@login_required
@admin_required
def simple_master_toggle(master, rid):
    if master not in _SIMPLE_MASTERS:
        flash("Unknown master.", "error")
        return redirect(url_for("settings_page"))
    cfg = _SIMPLE_MASTERS[master]
    db = get_db()
    row = db.execute(f"SELECT * FROM {cfg['table']} WHERE id=?", (rid,)).fetchone()
    if not row:
        flash("Record not found.", "error")
        return redirect(url_for("simple_master", master=master))
    new_status = 0 if row["is_active"] else 1
    db.execute(f"UPDATE {cfg['table']} SET is_active=? WHERE id=?", (new_status, rid))
    db.commit()
    log_audit(f"{cfg['table']}_toggle", cfg["table"], rid,
              old_values={"is_active": row["is_active"]}, new_values={"is_active": new_status})
    flash(f"{'Activated' if new_status else 'Deactivated'}.", "success")
    return redirect(url_for("simple_master", master=master))


# ---------------------------------------------------------------------------
# Salesperson Master
# ---------------------------------------------------------------------------

@app.route("/settings/masters/salespeople")
@login_required
@admin_required
def masters_salespeople():
    db = get_db()
    salespeople = db.execute("SELECT * FROM salespersons ORDER BY name").fetchall()
    commission_rates = db.execute(
        """SELECT scr.*, c.company_name as customer_name
           FROM salesperson_commission_rates scr
           LEFT JOIN customers c ON c.id = scr.customer_id
           ORDER BY scr.salesperson_id, scr.effective_from DESC"""
    ).fetchall()
    customers = db.execute("SELECT id, company_name FROM customers WHERE is_active=1 ORDER BY company_name").fetchall()
    return render_template("masters_salespeople.html",
                           salespeople=salespeople,
                           commission_rates=commission_rates,
                           customers=customers)


@app.route("/settings/masters/salespeople/add", methods=["POST"])
@login_required
@admin_required
def masters_salespeople_add():
    db = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        flash("Name is required.", "error")
        return redirect(url_for("masters_salespeople"))
    monthly_salary = request.form.get("monthly_salary", "").strip() or None
    quarterly_target = request.form.get("quarterly_target", "").strip() or None
    default_commission_pct = request.form.get("default_commission_pct", "").strip() or None
    try:
        monthly_salary = float(monthly_salary) if monthly_salary else None
        quarterly_target = float(quarterly_target) if quarterly_target else None
        default_commission_pct = float(default_commission_pct) if default_commission_pct else None
    except ValueError:
        flash("Salary, target, and commission must be numbers.", "error")
        return redirect(url_for("masters_salespeople"))
    ts = now_str()
    cur = db.execute(
        "INSERT INTO salespersons (name, is_active, monthly_salary, quarterly_target, default_commission_pct, created_at, updated_at) VALUES (?,1,?,?,?,?,?)",
        (name, monthly_salary, quarterly_target, default_commission_pct, ts, ts),
    )
    db.commit()
    log_audit("salesperson_add", "salesperson", cur.lastrowid, new_values={"name": name})
    flash(f"Salesperson '{name}' added.", "success")
    return redirect(url_for("masters_salespeople"))


@app.route("/settings/masters/salespeople/<int:sid>/edit", methods=["POST"])
@login_required
@admin_required
def masters_salespeople_edit(sid):
    db = get_db()
    sp = db.execute("SELECT * FROM salespersons WHERE id=?", (sid,)).fetchone()
    if not sp:
        flash("Salesperson not found.", "error")
        return redirect(url_for("masters_salespeople"))
    name = request.form.get("name", "").strip()
    if not name:
        flash("Name is required.", "error")
        return redirect(url_for("masters_salespeople"))
    monthly_salary = request.form.get("monthly_salary", "").strip() or None
    quarterly_target = request.form.get("quarterly_target", "").strip() or None
    default_commission_pct = request.form.get("default_commission_pct", "").strip() or None
    try:
        monthly_salary = float(monthly_salary) if monthly_salary else None
        quarterly_target = float(quarterly_target) if quarterly_target else None
        default_commission_pct = float(default_commission_pct) if default_commission_pct else None
    except ValueError:
        flash("Salary, target, and commission must be numbers.", "error")
        return redirect(url_for("masters_salespeople"))
    old_vals = {"name": sp["name"]}
    db.execute(
        "UPDATE salespersons SET name=?, monthly_salary=?, quarterly_target=?, default_commission_pct=?, updated_at=? WHERE id=?",
        (name, monthly_salary, quarterly_target, default_commission_pct, now_str(), sid),
    )
    db.commit()
    log_audit("salesperson_edit", "salesperson", sid, old_values=old_vals, new_values={"name": name})
    flash("Salesperson updated.", "success")
    return redirect(url_for("masters_salespeople"))


@app.route("/settings/masters/salespeople/<int:sid>/toggle", methods=["POST"])
@login_required
@admin_required
def masters_salespeople_toggle(sid):
    db = get_db()
    sp = db.execute("SELECT * FROM salespersons WHERE id=?", (sid,)).fetchone()
    if not sp:
        flash("Salesperson not found.", "error")
        return redirect(url_for("masters_salespeople"))
    new_status = 0 if sp["is_active"] else 1
    db.execute("UPDATE salespersons SET is_active=?, updated_at=? WHERE id=?", (new_status, now_str(), sid))
    db.commit()
    log_audit("salesperson_toggle", "salesperson", sid,
              old_values={"is_active": sp["is_active"]}, new_values={"is_active": new_status})
    flash(f"Salesperson {'activated' if new_status else 'deactivated'}.", "success")
    return redirect(url_for("masters_salespeople"))


@app.route("/settings/masters/salespeople/<int:sid>/commission/add", methods=["POST"])
@login_required
@admin_required
def masters_salespeople_commission_add(sid):
    db = get_db()
    commission_pct = request.form.get("commission_pct", "").strip()
    effective_from = request.form.get("effective_from", "").strip()
    if not commission_pct or not effective_from:
        flash("Commission % and effective from date are required.", "error")
        return redirect(url_for("masters_salespeople"))
    try:
        commission_pct = float(commission_pct)
    except ValueError:
        flash("Commission % must be a number.", "error")
        return redirect(url_for("masters_salespeople"))
    effective_to = request.form.get("effective_to", "").strip() or None
    customer_id = request.form.get("customer_id", "").strip() or None
    if customer_id:
        try:
            customer_id = int(customer_id)
        except ValueError:
            customer_id = None
    notes = request.form.get("notes", "").strip() or None
    ts = now_str()
    cur = db.execute(
        "INSERT INTO salesperson_commission_rates (salesperson_id, customer_id, commission_pct, effective_from, effective_to, notes, created_at) VALUES (?,?,?,?,?,?,?)",
        (sid, customer_id, commission_pct, effective_from, effective_to, notes, ts),
    )
    db.commit()
    log_audit("commission_rate_add", "salesperson_commission_rate", cur.lastrowid,
              new_values={"salesperson_id": sid, "commission_pct": commission_pct})
    flash("Commission rate added.", "success")
    return redirect(url_for("masters_salespeople"))


@app.route("/settings/masters/salespeople/<int:sid>/commission/<int:crid>/edit", methods=["POST"])
@login_required
@admin_required
def masters_salespeople_commission_edit(sid, crid):
    db = get_db()
    rate = db.execute("SELECT * FROM salesperson_commission_rates WHERE id=? AND salesperson_id=?", (crid, sid)).fetchone()
    if not rate:
        flash("Commission rate not found.", "error")
        return redirect(url_for("masters_salespeople"))
    commission_pct = request.form.get("commission_pct", "").strip()
    effective_from = request.form.get("effective_from", "").strip()
    if not commission_pct or not effective_from:
        flash("Commission % and effective from date are required.", "error")
        return redirect(url_for("masters_salespeople"))
    try:
        commission_pct = float(commission_pct)
    except ValueError:
        flash("Commission % must be a number.", "error")
        return redirect(url_for("masters_salespeople"))
    effective_to = request.form.get("effective_to", "").strip() or None
    customer_id = request.form.get("customer_id", "").strip() or None
    if customer_id:
        try:
            customer_id = int(customer_id)
        except ValueError:
            customer_id = None
    notes = request.form.get("notes", "").strip() or None
    db.execute(
        "UPDATE salesperson_commission_rates SET customer_id=?, commission_pct=?, effective_from=?, effective_to=?, notes=? WHERE id=?",
        (customer_id, commission_pct, effective_from, effective_to, notes, crid),
    )
    db.commit()
    log_audit("commission_rate_edit", "salesperson_commission_rate", crid,
              new_values={"commission_pct": commission_pct})
    flash("Commission rate updated.", "success")
    return redirect(url_for("masters_salespeople"))


@app.route("/settings/masters/salespeople/<int:sid>/commission/<int:crid>/delete", methods=["POST"])
@login_required
@admin_required
def masters_salespeople_commission_delete(sid, crid):
    db = get_db()
    rate = db.execute("SELECT * FROM salesperson_commission_rates WHERE id=? AND salesperson_id=?", (crid, sid)).fetchone()
    if not rate:
        flash("Commission rate not found.", "error")
        return redirect(url_for("masters_salespeople"))
    db.execute("DELETE FROM salesperson_commission_rates WHERE id=?", (crid,))
    db.commit()
    log_audit("commission_rate_delete", "salesperson_commission_rate", crid)
    flash("Commission rate deleted.", "success")
    return redirect(url_for("masters_salespeople"))


# ---------------------------------------------------------------------------
# Product Reconciliation
# ---------------------------------------------------------------------------

@app.route("/reconcile/products")
@login_required
@admin_required
def reconcile_products():
    db = get_db()
    search = request.args.get("search", "").strip()
    status_filter = request.args.get("status", "all")
    confidence_filter = request.args.get("confidence", "")

    query = """
        SELECT hpm.*,
               pc.name as category_name, pc.material as category_material,
               st.name as supply_type_name
        FROM historical_product_mappings hpm
        LEFT JOIN product_categories pc ON pc.id = hpm.product_category_id
        LEFT JOIN supply_types st ON st.id = hpm.supply_type_id
    """
    conditions = []
    params = []
    if search:
        conditions.append("hpm.original_name LIKE ?")
        params.append(f"%{search}%")
    if status_filter and status_filter != "all":
        conditions.append("hpm.status = ?")
        params.append(status_filter)
    if confidence_filter:
        conditions.append("hpm.suggestion_confidence = ?")
        params.append(confidence_filter)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY hpm.affected_lines DESC"
    mappings = db.execute(query, params).fetchall()

    # Summary stats
    all_mappings = db.execute("SELECT status, review_required FROM historical_product_mappings").fetchall()
    total_mappings = len(all_mappings)
    approved_count = sum(1 for m in all_mappings if m["status"] == "approved")
    pending_count = sum(1 for m in all_mappings if m["status"] == "pending")
    review_required_count = sum(1 for m in all_mappings if m["review_required"] == 1)

    # Before-state stats
    before_stats = db.execute(
        "SELECT COUNT(*) as total_lines, "
        "SUM(CASE WHEN confirmed=1 THEN 1 ELSE 0 END) as confirmed_lines, "
        "COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) as confirmed_value "
        "FROM enquiry_items"
    ).fetchone()

    # Count how many lines would be updated by applying approved mappings
    approved_mappings = db.execute(
        "SELECT original_name FROM historical_product_mappings WHERE status='approved' AND product_category_id IS NOT NULL"
    ).fetchall()
    lines_to_update = 0
    for m in approved_mappings:
        cnt = db.execute(
            "SELECT COUNT(*) FROM enquiry_items WHERE product_category=? AND product_category_id IS NULL",
            (m["original_name"],)
        ).fetchone()[0]
        lines_to_update += cnt

    product_categories = db.execute(
        "SELECT * FROM product_categories WHERE is_active=1 ORDER BY material, sort_order, name"
    ).fetchall()
    supply_types = db.execute("SELECT * FROM supply_types WHERE is_active=1 ORDER BY name").fetchall()

    return render_template(
        "reconcile_products.html",
        mappings=mappings,
        total_mappings=total_mappings,
        approved_count=approved_count,
        pending_count=pending_count,
        review_required_count=review_required_count,
        before_stats=before_stats,
        lines_to_update=lines_to_update,
        approved_mappings_count=len(approved_mappings),
        product_categories=product_categories,
        supply_types=supply_types,
        search=search,
        status_filter=status_filter,
        confidence_filter=confidence_filter,
    )


@app.route("/reconcile/products/refresh", methods=["POST"])
@login_required
@admin_required
def reconcile_products_refresh():
    db = get_db()
    _refresh_historical_product_mappings(db)
    # Re-generate suggestions for still-pending ones that have no product_category_id
    pending = db.execute(
        "SELECT id, original_name FROM historical_product_mappings WHERE status='pending'"
    ).fetchall()
    ts = now_str()
    for m in pending:
        pc_id, st_id, confidence = _suggest_product_mapping(m["original_name"], db)
        review_required = 1 if confidence in ("low", "manual") else 0
        db.execute(
            "UPDATE historical_product_mappings SET product_category_id=?, supply_type_id=?, "
            "suggestion_confidence=?, review_required=?, updated_at=? WHERE id=?",
            (pc_id, st_id, confidence, review_required, ts, m["id"]),
        )
    db.commit()
    flash("Product mappings refreshed.", "success")
    return redirect(url_for("reconcile_products"))


@app.route("/reconcile/products/update/<int:mid>", methods=["POST"])
@login_required
@admin_required
def reconcile_products_update(mid):
    db = get_db()
    mapping = db.execute("SELECT * FROM historical_product_mappings WHERE id=?", (mid,)).fetchone()
    if not mapping:
        flash("Mapping not found.", "error")
        return redirect(url_for("reconcile_products"))

    pc_id = request.form.get("product_category_id", "").strip() or None
    st_id = request.form.get("supply_type_id", "").strip() or None
    status = request.form.get("status", "pending")
    if status not in ("pending", "approved", "rejected"):
        status = "pending"
    if pc_id:
        try:
            pc_id = int(pc_id)
        except ValueError:
            pc_id = None
    if st_id:
        try:
            st_id = int(st_id)
        except ValueError:
            st_id = None

    reviewed_by = None
    reviewed_at = None
    if status == "approved":
        user = get_current_user()
        reviewed_by = user["name"] if user else None
        reviewed_at = now_str()

    ts = now_str()
    db.execute(
        "UPDATE historical_product_mappings SET product_category_id=?, supply_type_id=?, status=?, "
        "reviewed_by=?, reviewed_at=?, updated_at=? WHERE id=?",
        (pc_id, st_id, status, reviewed_by, reviewed_at, ts, mid),
    )
    db.commit()
    log_audit("mapping_update", "historical_product_mapping", mid,
              new_values={"status": status, "product_category_id": pc_id, "supply_type_id": st_id})

    # Try to redirect back preserving filters
    referer = request.headers.get("Referer", "")
    if "/reconcile/products" in referer:
        return redirect(referer)
    return redirect(url_for("reconcile_products"))


@app.route("/reconcile/products/approve", methods=["POST"])
@login_required
@admin_required
def reconcile_products_approve():
    db = get_db()
    user = get_current_user()
    reviewed_by = user["name"] if user else None
    reviewed_at = now_str()
    ts = now_str()

    bulk_all = request.form.get("bulk_approve_all") == "1"
    if bulk_all:
        rows = db.execute(
            "SELECT id FROM historical_product_mappings WHERE status='pending' AND review_required=0 AND product_category_id IS NOT NULL"
        ).fetchall()
        ids = [r["id"] for r in rows]
    else:
        raw_ids = request.form.getlist("mapping_ids[]")
        ids = []
        for rid in raw_ids:
            try:
                ids.append(int(rid))
            except ValueError:
                pass

    count = 0
    for mid in ids:
        db.execute(
            "UPDATE historical_product_mappings SET status='approved', reviewed_by=?, reviewed_at=?, updated_at=? WHERE id=?",
            (reviewed_by, reviewed_at, ts, mid),
        )
        count += 1
    db.commit()
    log_audit("mapping_bulk_approve", "historical_product_mapping", None,
              new_values={"count": count, "bulk": bulk_all})
    flash(f"{count} mapping(s) approved.", "success")
    return redirect(url_for("reconcile_products"))


@app.route("/reconcile/products/apply", methods=["POST"])
@login_required
@admin_required
def reconcile_products_apply():
    db = get_db()

    approved = db.execute(
        "SELECT * FROM historical_product_mappings WHERE status='approved' AND product_category_id IS NOT NULL"
    ).fetchall()
    if not approved:
        flash("No approved mappings to apply.", "error")
        return redirect(url_for("reconcile_products"))

    # Pre-verify: snapshot before state
    before = db.execute(
        "SELECT COUNT(*) as total, "
        "COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) as confirmed_value "
        "FROM enquiry_items"
    ).fetchone()
    before_total = before["total"]
    before_value = before["confirmed_value"]

    try:
        lines_updated = 0
        mappings_applied = 0
        for m in approved:
            result = db.execute(
                "UPDATE enquiry_items SET product_category_id=?, supply_type_id=? "
                "WHERE product_category=? AND product_category_id IS NULL",
                (m["product_category_id"], m["supply_type_id"], m["original_name"]),
            )
            if result.rowcount > 0:
                lines_updated += result.rowcount
                mappings_applied += 1

        # Post-verify
        after = db.execute(
            "SELECT COUNT(*) as total, "
            "COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) as confirmed_value "
            "FROM enquiry_items"
        ).fetchone()
        after_total = after["total"]
        after_value = after["confirmed_value"]

        if after_total != before_total:
            db.rollback()
            flash("Verification failed: row count changed. Changes rolled back.", "error")
            return redirect(url_for("reconcile_products"))
        if abs(after_value - before_value) > 0.01:
            db.rollback()
            flash("Verification failed: confirmed value changed. Changes rolled back.", "error")
            return redirect(url_for("reconcile_products"))

        db.commit()
        log_audit("mapping_apply", "enquiry_items", None,
                  old_values={"total_lines": before_total, "confirmed_value": round(before_value, 2)},
                  new_values={"mappings_applied": mappings_applied, "lines_updated": lines_updated,
                              "total_lines": after_total, "confirmed_value": round(after_value, 2)})
        flash(f"Applied {mappings_applied} mapping(s) to {lines_updated} product line(s).", "success")
    except Exception as exc:
        db.rollback()
        flash(f"Error applying mappings: {exc}. Changes rolled back.", "error")

    return redirect(url_for("reconcile_products"))


# ---------------------------------------------------------------------------
# Customer Reconciliation
# ---------------------------------------------------------------------------

@app.route("/reconcile/customers")
@login_required
@admin_required
def reconcile_customers():
    db = get_db()
    status_filter = request.args.get("status", "pending")
    query = """
        SELECT cms.*,
               ca.company_name as customer_a_name,
               cb.company_name as customer_b_name
        FROM customer_merge_suggestions cms
        JOIN customers ca ON ca.id = cms.customer_a_id
        JOIN customers cb ON cb.id = cms.customer_b_id
    """
    if status_filter and status_filter != "all":
        query += " WHERE cms.status = ?"
        suggestions = db.execute(query, (status_filter,)).fetchall()
    else:
        suggestions = db.execute(query).fetchall()

    # Enquiry counts
    enq_counts = {
        r["customer_id"]: r["cnt"]
        for r in db.execute(
            "SELECT customer_id, COUNT(*) cnt FROM enquiries WHERE customer_id IS NOT NULL GROUP BY customer_id"
        ).fetchall()
    }

    approved_count = db.execute(
        "SELECT COUNT(*) FROM customer_merge_suggestions WHERE status='approved'"
    ).fetchone()[0]

    return render_template(
        "reconcile_customers.html",
        suggestions=suggestions,
        enq_counts=enq_counts,
        approved_count=approved_count,
        status_filter=status_filter,
    )


@app.route("/reconcile/customers/refresh", methods=["POST"])
@login_required
@admin_required
def reconcile_customers_refresh():
    db = get_db()
    _generate_customer_merge_suggestions(db)
    flash("Customer merge suggestions refreshed.", "success")
    return redirect(url_for("reconcile_customers"))


@app.route("/reconcile/customers/pair/<int:pid>/approve", methods=["POST"])
@login_required
@admin_required
def reconcile_customers_approve(pid):
    db = get_db()
    suggestion = db.execute("SELECT * FROM customer_merge_suggestions WHERE id=?", (pid,)).fetchone()
    if not suggestion:
        flash("Suggestion not found.", "error")
        return redirect(url_for("reconcile_customers"))
    user = get_current_user()
    db.execute(
        "UPDATE customer_merge_suggestions SET status='approved', reviewed_by=?, reviewed_at=? WHERE id=?",
        (user["name"] if user else None, now_str(), pid),
    )
    db.commit()
    log_audit("customer_merge_approve", "customer_merge_suggestion", pid)
    flash("Merge suggestion approved.", "success")
    return redirect(url_for("reconcile_customers"))


@app.route("/reconcile/customers/pair/<int:pid>/distinct", methods=["POST"])
@login_required
@admin_required
def reconcile_customers_distinct(pid):
    db = get_db()
    suggestion = db.execute("SELECT * FROM customer_merge_suggestions WHERE id=?", (pid,)).fetchone()
    if not suggestion:
        flash("Suggestion not found.", "error")
        return redirect(url_for("reconcile_customers"))
    user = get_current_user()
    db.execute(
        "UPDATE customer_merge_suggestions SET status='distinct', reviewed_by=?, reviewed_at=? WHERE id=?",
        (user["name"] if user else None, now_str(), pid),
    )
    db.commit()
    log_audit("customer_merge_distinct", "customer_merge_suggestion", pid)
    flash("Marked as distinct customers.", "success")
    return redirect(url_for("reconcile_customers"))


@app.route("/reconcile/customers/apply", methods=["POST"])
@login_required
@admin_required
def reconcile_customers_apply():
    db = get_db()
    approved = db.execute(
        "SELECT * FROM customer_merge_suggestions WHERE status='approved'"
    ).fetchall()
    if not approved:
        flash("No approved merges to apply.", "error")
        return redirect(url_for("reconcile_customers"))

    merged_count = 0
    for s in approved:
        a_id = s["customer_a_id"]
        b_id = s["customer_b_id"]
        # Get customer_a name
        customer_a = db.execute("SELECT * FROM customers WHERE id=?", (a_id,)).fetchone()
        if not customer_a:
            continue
        # Add customer_a's company_name as alias on customer_b (if not already)
        existing_alias = db.execute(
            "SELECT id FROM customer_aliases WHERE customer_id=? AND alias=? COLLATE NOCASE",
            (b_id, customer_a["company_name"]),
        ).fetchone()
        if not existing_alias:
            try:
                db.execute(
                    "INSERT INTO customer_aliases (customer_id, alias) VALUES (?,?)",
                    (b_id, customer_a["company_name"]),
                )
            except Exception:
                pass
        # Re-link enquiries from a to b
        db.execute(
            "UPDATE enquiries SET customer_id=? WHERE customer_id=?", (b_id, a_id)
        )
        # Deactivate customer_a
        db.execute(
            "UPDATE customers SET is_active=0, updated_at=? WHERE id=?", (now_str(), a_id)
        )
        log_audit("customer_merge_apply", "customer", a_id,
                  new_values={"merged_into": b_id})
        merged_count += 1

    db.commit()
    flash(f"Applied {merged_count} merge(s).", "success")
    return redirect(url_for("reconcile_customers"))


# ---------------------------------------------------------------------------
# Phase 3: Helpers
# ---------------------------------------------------------------------------

def _enquiry_status_label(status):
    """Human-readable label for enquiry status."""
    return {
        "qualified": "Qualified",
        "quotation_sent": "Quotation Sent",
        "follow_up": "Follow-up",
        "postponed": "Postponed",
        "lost": "Lost",
        "partially_confirmed": "Partially Confirmed",
        "confirmed": "Confirmed",
    }.get(status or "qualified", status or "qualified")


def _next_working_days(start_date, n_days):
    """Return the date that is n_days working days (Mon-Fri) after start_date.
    Working days are assumed to be Monday-Friday. This is a configurable default;
    actual company holidays are not yet modelled."""
    if isinstance(start_date, str):
        try:
            start_date = date.fromisoformat(start_date[:10])
        except ValueError:
            start_date = today_ist()
    current = start_date
    days_added = 0
    while days_added < n_days:
        current += timedelta(days=1)
        if current.weekday() < 5:  # Mon=0 .. Fri=4
            days_added += 1
    return current


def _update_enquiry_status_from_items(db, eid):
    """Recompute enquiry status based on item confirmation states.
    Only updates to confirmed/partially_confirmed if that's warranted."""
    items = db.execute("SELECT confirmed, quantity, confirmed_qty FROM enquiry_items WHERE enquiry_id = ?", (eid,)).fetchall()
    if not items:
        return
    confirmed_count = sum(1 for i in items if i["confirmed"])
    if confirmed_count == 0:
        return  # don't change status back from lost/postponed etc.
    enquiry = db.execute("SELECT status FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if not enquiry:
        return
    current = enquiry["status"]
    # Only auto-update if not in a terminal state
    if current in ("lost",):
        return
    if confirmed_count == len(items):
        new_status = "confirmed"
    else:
        new_status = "partially_confirmed"
    if current != new_status:
        db.execute("UPDATE enquiries SET status = ?, updated_at = ? WHERE id = ?",
                   (new_status, now_str(), eid))


# ---------------------------------------------------------------------------
# Phase 3: Customer search API
# ---------------------------------------------------------------------------

@app.route("/api/customers/search")
@login_required
def api_customers_search():
    q = request.args.get("q", "").strip()
    if not q:
        return Response(json.dumps([]), mimetype="application/json")
    db = get_db()
    rows = db.execute(
        """SELECT c.id, c.company_name, c.contact_person, c.phone, c.email,
                  i.name as industry_name
           FROM customers c
           LEFT JOIN industries i ON i.id = c.industry_id
           WHERE c.is_active = 1
             AND (c.company_name LIKE ? OR c.contact_person LIKE ?)
           ORDER BY c.company_name
           LIMIT 10""",
        (f"%{q}%", f"%{q}%"),
    ).fetchall()
    result = [
        {
            "id": r["id"],
            "company_name": r["company_name"],
            "contact_person": r["contact_person"] or "",
            "phone": r["phone"] or "",
            "email": r["email"] or "",
            "industry_name": r["industry_name"] or "",
        }
        for r in rows
    ]
    return Response(json.dumps(result), mimetype="application/json")


@app.route("/api/customers/quick-add", methods=["POST"])
@login_required
def api_customers_quick_add():
    if not request.is_json:
        return Response(json.dumps({"error": "JSON required"}), status=400, mimetype="application/json")
    data = request.get_json()
    company_name = (data.get("company_name") or "").strip()
    if not company_name:
        return Response(json.dumps({"error": "company_name is required"}), status=400, mimetype="application/json")

    db = get_db()
    # Duplicate prevention: normalize and check
    norm = _normalize_name(company_name)
    existing_customers = db.execute("SELECT id, company_name FROM customers").fetchall()
    for c in existing_customers:
        if _normalize_name(c["company_name"]) == norm:
            return Response(json.dumps({"error": f"Customer '{c['company_name']}' already exists", "id": c["id"]}),
                            status=409, mimetype="application/json")
    # Also check aliases
    alias_rows = db.execute("SELECT ca.customer_id, ca.alias FROM customer_aliases ca").fetchall()
    for a in alias_rows:
        if _normalize_name(a["alias"]) == norm:
            return Response(json.dumps({"error": f"Name '{company_name}' already exists as an alias"}),
                            status=409, mimetype="application/json")

    industry_id = data.get("industry_id")
    if industry_id:
        try:
            industry_id = int(industry_id)
        except (ValueError, TypeError):
            industry_id = None
    contact_person = (data.get("contact_person") or "").strip() or None
    phone = (data.get("phone") or "").strip() or None
    email = (data.get("email") or "").strip() or None
    ts = now_str()
    cur = db.execute(
        "INSERT INTO customers (company_name, industry_id, contact_person, phone, email, is_active, created_at, updated_at) VALUES (?,?,?,?,?,1,?,?)",
        (company_name, industry_id, contact_person, phone, email, ts, ts),
    )
    db.commit()
    new_id = cur.lastrowid
    log_audit("customer_quick_add", "customer", new_id, new_values={"company_name": company_name})
    return Response(json.dumps({"id": new_id, "company_name": company_name}),
                    status=201, mimetype="application/json")


# ---------------------------------------------------------------------------
# Phase 3: Enquiry status actions
# ---------------------------------------------------------------------------

@app.route("/enquiry/<int:eid>/action", methods=["POST"])
@login_required
def enquiry_action(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))

    action = request.form.get("action", "").strip()
    ts = now_str()
    today_str = today_ist().isoformat()
    settings = get_settings()
    user = get_current_user()
    user_name = user["name"] if user else None

    if action == "mark_sent":
        sent_date = request.form.get("sent_date", "").strip() or today_str
        followup_days = int(_to_float(settings.get("followup_days_after_sent", "3"), 3) or 3)
        try:
            followup_date = _next_working_days(sent_date, followup_days).isoformat()
        except Exception:
            followup_date = _next_working_days(today_ist(), followup_days).isoformat()
        db.execute(
            "UPDATE enquiries SET status='quotation_sent', next_followup_date=?, updated_at=? WHERE id=?",
            (followup_date, ts, eid),
        )
        db.commit()
        log_audit("enquiry_mark_sent", "enquiry", eid,
                  old_values={"status": enquiry["status"]},
                  new_values={"status": "quotation_sent", "sent_date": sent_date, "next_followup_date": followup_date})
        flash(f"Quotation marked as sent. Follow-up suggested for {fdate(followup_date)}.", "success")

    elif action == "record_followup":
        outcome = request.form.get("outcome", "noted").strip()
        notes = request.form.get("notes", "").strip() or None
        next_fu = request.form.get("next_followup_date", "").strip() or None
        db.execute(
            "INSERT INTO enquiry_followups (enquiry_id, followup_date, outcome, notes, next_followup_date, user_id, user_name, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (eid, today_str, outcome, notes, next_fu, user["id"] if user else None, user_name, ts),
        )
        db.execute(
            "UPDATE enquiries SET status='follow_up', next_followup_date=?, updated_at=? WHERE id=?",
            (next_fu, ts, eid),
        )
        db.commit()
        log_audit("enquiry_followup", "enquiry", eid,
                  old_values={"status": enquiry["status"]},
                  new_values={"status": "follow_up", "outcome": outcome, "next_followup_date": next_fu})
        flash("Follow-up recorded.", "success")

    elif action == "reschedule_followup":
        next_fu = request.form.get("next_followup_date", "").strip()
        if not next_fu:
            flash("Next follow-up date is required.", "error")
            return redirect(url_for("enquiry_detail", eid=eid))
        notes = request.form.get("notes", "").strip() or None
        db.execute(
            "INSERT INTO enquiry_followups (enquiry_id, followup_date, outcome, notes, next_followup_date, user_id, user_name, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (eid, today_str, "deferred", notes, next_fu, user["id"] if user else None, user_name, ts),
        )
        db.execute(
            "UPDATE enquiries SET next_followup_date=?, updated_at=? WHERE id=?",
            (next_fu, ts, eid),
        )
        db.commit()
        log_audit("enquiry_reschedule_followup", "enquiry", eid,
                  new_values={"next_followup_date": next_fu})
        flash(f"Follow-up rescheduled to {fdate(next_fu)}.", "success")

    elif action == "postpone":
        postponed_until = request.form.get("postponed_until", "").strip()
        if not postponed_until:
            flash("Postponed until date is required.", "error")
            return redirect(url_for("enquiry_detail", eid=eid))
        try:
            pu_date = date.fromisoformat(postponed_until)
            if pu_date <= today_ist():
                flash("Postponed until date must be in the future.", "error")
                return redirect(url_for("enquiry_detail", eid=eid))
        except ValueError:
            flash("Invalid postponed until date.", "error")
            return redirect(url_for("enquiry_detail", eid=eid))
        notes = request.form.get("notes", "").strip() or None
        db.execute(
            "INSERT INTO enquiry_followups (enquiry_id, followup_date, outcome, notes, next_followup_date, user_id, user_name, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (eid, today_str, "deferred", notes, postponed_until, user["id"] if user else None, user_name, ts),
        )
        db.execute(
            "UPDATE enquiries SET status='postponed', postponed_until=?, next_followup_date=?, updated_at=? WHERE id=?",
            (postponed_until, postponed_until, ts, eid),
        )
        db.commit()
        log_audit("enquiry_postpone", "enquiry", eid,
                  old_values={"status": enquiry["status"]},
                  new_values={"status": "postponed", "postponed_until": postponed_until})
        flash(f"Enquiry postponed until {fdate(postponed_until)}.", "success")

    elif action == "mark_lost":
        lost_reason_id = request.form.get("lost_reason_id", "").strip()
        if not lost_reason_id:
            flash("Lost reason is required.", "error")
            return redirect(url_for("enquiry_detail", eid=eid))
        try:
            lost_reason_id = int(lost_reason_id)
        except ValueError:
            flash("Invalid lost reason.", "error")
            return redirect(url_for("enquiry_detail", eid=eid))
        # Check if reason is "Other" - require text
        reason_row = db.execute("SELECT name FROM lost_reasons WHERE id=?", (lost_reason_id,)).fetchone()
        lost_reason_text = request.form.get("lost_reason_text", "").strip() or None
        if reason_row and reason_row["name"] == "Other" and not lost_reason_text:
            flash("Please provide details for 'Other' lost reason.", "error")
            return redirect(url_for("enquiry_detail", eid=eid))
        db.execute(
            "UPDATE enquiries SET status='lost', lost_reason_id=?, lost_reason_text=?, updated_at=? WHERE id=?",
            (lost_reason_id, lost_reason_text, ts, eid),
        )
        db.commit()
        log_audit("enquiry_mark_lost", "enquiry", eid,
                  old_values={"status": enquiry["status"]},
                  new_values={"status": "lost", "lost_reason_id": lost_reason_id, "lost_reason_text": lost_reason_text})
        flash("Enquiry marked as lost.", "success")

    elif action == "reopen":
        # Any logged-in partner can reopen (not admin-only)
        db.execute(
            "UPDATE enquiries SET status='qualified', lost_reason_id=NULL, lost_reason_text=NULL, postponed_until=NULL, updated_at=? WHERE id=?",
            (ts, eid),
        )
        db.commit()
        log_audit("enquiry_reopen", "enquiry", eid,
                  old_values={"status": enquiry["status"]},
                  new_values={"status": "qualified"})
        flash("Enquiry reopened.", "success")

    else:
        flash("Unknown action.", "error")

    return redirect(url_for("enquiry_detail", eid=eid))


# ---------------------------------------------------------------------------
# Phase 3: Confirm order
# ---------------------------------------------------------------------------

@app.route("/enquiry/<int:eid>/confirm-order", methods=["POST"])
@login_required
def enquiry_confirm_order(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))

    items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ? ORDER BY id", (eid,)).fetchall()
    ts = now_str()
    today_str = today_ist().isoformat()

    # Find latest sent quotation if any
    latest_q = db.execute(
        "SELECT id FROM quotations WHERE enquiry_id = ? AND status = 'sent' ORDER BY version DESC LIMIT 1",
        (eid,),
    ).fetchone()
    confirmed_qid = latest_q["id"] if latest_q else None

    payment_terms = request.form.get("payment_terms", "").strip() or None

    confirmed_any = False
    skipped_any = False

    try:
        for item in items:
            qty_key = f"confirm_item_{item['id']}_qty"
            qty_raw = request.form.get(qty_key, "").strip()
            try:
                qty = float(qty_raw) if qty_raw else 0.0
            except ValueError:
                qty = 0.0
            if qty <= 0:
                continue
            quoted_qty = _to_float(item["quantity"], 1.0)
            current_confirmed = _to_float(item["confirmed_qty"], 0.0) if item["confirmed"] else 0.0
            if qty > quoted_qty:
                flash(f"Confirmed quantity ({qty}) for '{item['product_category'] or 'item'}' "
                      f"exceeds quoted quantity ({quoted_qty}). Nothing saved.", "error")
                return redirect(url_for("enquiry_detail", eid=eid))
            if item["confirmed"]:
                if qty == current_confirmed:
                    # Identical resubmit — idempotent, skip silently
                    skipped_any = True
                    continue
                if qty < current_confirmed:
                    flash(f"Confirmed quantity for '{item['product_category'] or 'item'}' "
                          f"cannot be reduced (currently {current_confirmed}). "
                          f"Contact an admin to adjust dispatches first.", "error")
                    return redirect(url_for("enquiry_detail", eid=eid))
                # Increasing confirmed_qty — validate against existing dispatches
                total_dispatched = db.execute(
                    "SELECT COALESCE(SUM(quantity), 0) v FROM dispatches WHERE enquiry_item_id = ?",
                    (item["id"],),
                ).fetchone()["v"] or 0.0
                if qty < total_dispatched:
                    flash(f"Cannot set confirmed quantity to {qty}: {total_dispatched} units "
                          f"already dispatched for '{item['product_category'] or 'item'}'.", "error")
                    return redirect(url_for("enquiry_detail", eid=eid))
            delivery_key = f"confirm_item_{item['id']}_delivery_date"
            item_delivery = request.form.get(delivery_key, "").strip() or None
            db.execute(
                """UPDATE enquiry_items SET confirmed=1, confirmed_qty=?, confirmed_date=?,
                   confirmed_rate=?, confirmed_quotation_id=?, item_delivery_date=?,
                   payment_terms=?, updated_at=? WHERE id=?""",
                (qty, today_str, item["rate"], confirmed_qid, item_delivery, payment_terms, ts, item["id"]),
            )
            confirmed_any = True

        if payment_terms:
            db.execute("UPDATE enquiries SET payment_terms=?, updated_at=? WHERE id=?",
                       (payment_terms, ts, eid))

        _update_enquiry_status_from_items(db, eid)
        db.commit()

        if confirmed_any:
            log_audit("enquiry_confirm_order", "enquiry", eid,
                      new_values={"payment_terms": payment_terms})
            flash("Order confirmed.", "success")
            # Overdue warning: check if this customer has outstanding Tally receivables
            if enquiry["customer_id"]:
                snap_row = db.execute(
                    "SELECT id, snapshot_date FROM tally_receivable_snapshots "
                    "WHERE is_current=1 LIMIT 1"
                ).fetchone()
                if snap_row:
                    overdue_total = db.execute(
                        """SELECT SUM(tri.pending_paise) AS total
                           FROM tally_receivable_items tri
                           WHERE tri.snapshot_id=? AND tri.customer_id=?
                             AND tri.due_date < ?""",
                        (snap_row["id"], enquiry["customer_id"], snap_row["snapshot_date"])
                    ).fetchone()
                    if overdue_total and overdue_total["total"]:
                        rupees = int(overdue_total["total"]) // 100
                        flash(
                            f"Note: This customer has ₹{rupees:,} in overdue payments "
                            f"(as of {snap_row['snapshot_date']}). "
                            "Consider confirming payment before dispatch.",
                            "warning",
                        )
        if skipped_any:
            flash("Some items were already confirmed and were skipped.", "info")
        if not confirmed_any and not skipped_any:
            flash("No items were selected for confirmation.", "warning")
    except Exception as exc:
        db.rollback()
        flash(f"Error confirming order: {exc}. Changes rolled back.", "error")

    return redirect(url_for("enquiry_detail", eid=eid))


# ---------------------------------------------------------------------------
# Phase 3: Dispatches
# ---------------------------------------------------------------------------

@app.route("/enquiry/<int:eid>/dispatch", methods=["POST"])
@login_required
def enquiry_dispatch_add(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))

    item_id_raw = request.form.get("item_id", "").strip()
    dispatch_date = request.form.get("dispatch_date", "").strip()
    qty_raw = request.form.get("quantity", "").strip()
    dispatch_ref = request.form.get("dispatch_ref", "").strip() or None
    notes = request.form.get("notes", "").strip() or None

    try:
        item_id = int(item_id_raw)
    except (ValueError, TypeError):
        flash("Invalid item.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))

    try:
        qty = float(qty_raw)
        if qty <= 0:
            raise ValueError
    except (ValueError, TypeError):
        flash("Dispatch quantity must be a positive number.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))

    if not dispatch_date:
        dispatch_date = today_ist().isoformat()

    item = db.execute("SELECT * FROM enquiry_items WHERE id = ? AND enquiry_id = ?", (item_id, eid)).fetchone()
    if item is None:
        flash("Item not found.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))

    # Check total dispatched doesn't exceed confirmed_qty
    confirmed_qty = _to_float(item["confirmed_qty"], _to_float(item["quantity"], 1.0))
    total_dispatched = db.execute(
        "SELECT COALESCE(SUM(quantity), 0) total FROM dispatches WHERE enquiry_item_id = ?",
        (item_id,),
    ).fetchone()["total"] or 0.0
    if total_dispatched + qty > confirmed_qty:
        flash(f"Cannot dispatch {qty}: total would exceed confirmed quantity of {confirmed_qty}.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))

    ts = now_str()
    user = get_current_user()
    db.execute(
        """INSERT INTO dispatches (enquiry_id, enquiry_item_id, dispatch_date, quantity, dispatch_ref, user_id, user_name, notes, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (eid, item_id, dispatch_date, qty, dispatch_ref, user["id"] if user else None,
         user["name"] if user else None, notes, ts),
    )
    # Update dispatched flag on item if fully dispatched
    new_total = total_dispatched + qty
    if new_total >= confirmed_qty:
        db.execute("UPDATE enquiry_items SET dispatched=1, dispatched_date=?, updated_at=? WHERE id=?",
                   (dispatch_date, ts, item_id))
    db.commit()
    log_audit("dispatch_add", "dispatch", None,
              new_values={"enquiry_id": eid, "item_id": item_id, "quantity": qty, "dispatch_date": dispatch_date})
    flash(f"Dispatch of {qty} recorded.", "success")
    return redirect(url_for("enquiry_detail", eid=eid))


@app.route("/enquiry/<int:eid>/dispatch/<int:did>/delete", methods=["POST"])
@login_required
@admin_required
def enquiry_dispatch_delete(eid, did):
    db = get_db()
    dispatch = db.execute("SELECT * FROM dispatches WHERE id = ? AND enquiry_id = ?", (did, eid)).fetchone()
    if dispatch is None:
        flash("Dispatch record not found.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))
    item_id = dispatch["enquiry_item_id"]
    log_audit("dispatch_delete", "dispatch", did,
              old_values={"enquiry_id": eid, "item_id": item_id,
                          "quantity": dispatch["quantity"], "dispatch_date": dispatch["dispatch_date"]})
    db.execute("DELETE FROM dispatches WHERE id = ?", (did,))
    # Recalculate dispatched flag
    total_dispatched = db.execute(
        "SELECT COALESCE(SUM(quantity), 0) total FROM dispatches WHERE enquiry_item_id = ?",
        (item_id,),
    ).fetchone()["total"] or 0.0
    item = db.execute("SELECT confirmed_qty, quantity FROM enquiry_items WHERE id = ?", (item_id,)).fetchone()
    if item:
        confirmed_qty = _to_float(item["confirmed_qty"], _to_float(item["quantity"], 1.0))
        if total_dispatched < confirmed_qty:
            db.execute("UPDATE enquiry_items SET dispatched=0, dispatched_date=NULL, updated_at=? WHERE id=?",
                       (now_str(), item_id))
    db.commit()
    flash("Dispatch record deleted.", "success")
    return redirect(url_for("enquiry_detail", eid=eid))


# ---------------------------------------------------------------------------
# Phase 3: Invoices
# ---------------------------------------------------------------------------

@app.route("/enquiry/<int:eid>/invoices", methods=["POST"])
@login_required
def enquiry_invoices_add(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))

    invoice_number = request.form.get("invoice_number", "").strip() or None
    invoice_date = request.form.get("invoice_date", "").strip() or None
    invoice_amount_raw = request.form.get("invoice_amount", "").strip()
    payment_terms = request.form.get("payment_terms", "").strip() or None
    notes = request.form.get("notes", "").strip() or None
    try:
        invoice_amount = float(invoice_amount_raw) if invoice_amount_raw else None
    except ValueError:
        invoice_amount = None
    ts = now_str()
    cur = db.execute(
        """INSERT INTO invoices (enquiry_id, invoice_number, invoice_date, invoice_amount, payment_terms, notes, is_legacy, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        (eid, invoice_number, invoice_date, invoice_amount, payment_terms, notes, ts, ts),
    )
    db.commit()
    log_audit("invoice_add", "invoice", cur.lastrowid,
              new_values={"enquiry_id": eid, "invoice_number": invoice_number, "invoice_amount": invoice_amount})
    flash("Invoice added.", "success")
    return redirect(url_for("enquiry_detail", eid=eid))


@app.route("/enquiry/<int:eid>/invoices/<int:iid>/edit", methods=["POST"])
@login_required
def enquiry_invoices_edit(eid, iid):
    db = get_db()
    invoice = db.execute("SELECT * FROM invoices WHERE id = ? AND enquiry_id = ?", (iid, eid)).fetchone()
    if invoice is None:
        flash("Invoice not found.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))
    invoice_number = request.form.get("invoice_number", "").strip() or None
    invoice_date = request.form.get("invoice_date", "").strip() or None
    invoice_amount_raw = request.form.get("invoice_amount", "").strip()
    payment_terms = request.form.get("payment_terms", "").strip() or None
    notes = request.form.get("notes", "").strip() or None
    try:
        invoice_amount = float(invoice_amount_raw) if invoice_amount_raw else None
    except ValueError:
        invoice_amount = None
    ts = now_str()
    db.execute(
        "UPDATE invoices SET invoice_number=?, invoice_date=?, invoice_amount=?, payment_terms=?, notes=?, updated_at=? WHERE id=?",
        (invoice_number, invoice_date, invoice_amount, payment_terms, notes, ts, iid),
    )
    db.commit()
    log_audit("invoice_edit", "invoice", iid,
              new_values={"invoice_number": invoice_number, "invoice_amount": invoice_amount})
    flash("Invoice updated.", "success")
    return redirect(url_for("enquiry_detail", eid=eid))


# ---------------------------------------------------------------------------
# Phase 3: Quotations
# ---------------------------------------------------------------------------

@app.route("/enquiry/<int:eid>/quotation/save", methods=["POST"])
@login_required
def enquiry_quotation_save(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))

    items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ? ORDER BY id", (eid,)).fetchall()
    settings = get_settings()
    user = get_current_user()
    ts = now_str()

    # Determine next version number
    max_version = db.execute(
        "SELECT COALESCE(MAX(version), 0) v FROM quotations WHERE enquiry_id = ?", (eid,)
    ).fetchone()["v"]
    new_version = max_version + 1

    # Mark any prior drafts as superseded
    db.execute(
        "UPDATE quotations SET status='superseded', updated_at=? WHERE enquiry_id=? AND status='draft'",
        (ts, eid),
    )

    # Build customer snapshot
    customer_snapshot = json.dumps({
        "name": enquiry["customer_name"],
        "company": enquiry["company_name"] or "",
        "phone": enquiry["phone"],
        "email": enquiry["email"] or "",
    })

    payment_terms = request.form.get("payment_terms", "").strip() or enquiry["payment_terms"] or None
    delivery_date = request.form.get("delivery_date", "").strip() or enquiry["delivery_date"] or None
    notes = request.form.get("notes", "").strip() or None
    advance_pct_raw = request.form.get("advance_pct", "").strip()
    try:
        advance_pct = float(advance_pct_raw) if advance_pct_raw else None
    except ValueError:
        advance_pct = None
    if advance_pct is None:
        advance_pct = _advance_pct(settings)
    balance_days_raw = request.form.get("balance_days", "").strip()
    try:
        balance_days = int(balance_days_raw) if balance_days_raw else None
    except ValueError:
        balance_days = None
    if balance_days is None:
        try:
            balance_days = int(settings.get("balance_days", "30"))
        except (ValueError, TypeError):
            balance_days = 30

    total_value = sum(
        _to_float(i["rate"]) * _to_float(i["quantity"], 1.0)
        for i in items
    )

    cur = db.execute(
        """INSERT INTO quotations
           (enquiry_id, version, status, created_by_user_id, created_by_name, customer_snapshot,
            payment_terms, advance_pct, balance_days, delivery_date, notes, total_value, created_at, updated_at)
           VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (eid, new_version, user["id"] if user else None, user["name"] if user else None,
         customer_snapshot, payment_terms, advance_pct, balance_days,
         delivery_date, notes, round(total_value, 2), ts, ts),
    )
    qid = cur.lastrowid

    for idx, item in enumerate(items):
        db.execute(
            """INSERT INTO quotation_items
               (quotation_id, enquiry_item_id, product_category, specs, quantity, unit, rate, rate_unit, line_value, sort_order)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (qid, item["id"], item["product_category"], item["specs"],
             item["quantity"], item["rate_unit"], item["rate"], item["rate_unit"],
             round(_to_float(item["rate"]) * _to_float(item["quantity"], 1.0), 2),
             idx),
        )

    db.commit()
    log_audit("quotation_save", "quotation", qid,
              new_values={"enquiry_id": eid, "version": new_version, "total_value": round(total_value, 2)})
    flash(f"Quotation v{new_version} saved.", "success")
    return redirect(url_for("enquiry_quotation_view", eid=eid, qid=qid))


@app.route("/enquiry/<int:eid>/quotation/<int:qid>")
@login_required
def enquiry_quotation_view(eid, qid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("enquiries"))
    quotation = db.execute("SELECT * FROM quotations WHERE id = ? AND enquiry_id = ?", (qid, eid)).fetchone()
    if quotation is None:
        flash("Quotation not found.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))
    q_items = db.execute(
        "SELECT * FROM quotation_items WHERE quotation_id = ? ORDER BY sort_order", (qid,)
    ).fetchall()
    settings = get_settings()

    # Build quote text from snapshot
    advance_pct = _to_float(quotation["advance_pct"], 25.0)
    grand_total = round(sum(_to_float(qi["line_value"]) for qi in q_items), 2)
    advance_amt = round(grand_total * advance_pct / 100, 2)
    balance_amt = round(grand_total - advance_amt, 2)

    product_lines = []
    for qi in q_items:
        rate = _to_float(qi["rate"])
        quantity = _to_float(qi["quantity"], 1.0) or 1.0
        rate_disp = int(rate) if rate == int(rate) else rate
        qty_disp = int(quantity) if quantity == int(quantity) else quantity
        subtotal = round(rate * quantity, 2)
        raw_unit = (qi["rate_unit"] or "unit").strip()
        unit_noun = raw_unit[4:].strip() if raw_unit.lower().startswith("per ") else raw_unit
        product_lines.append(f"- {qi['product_category'] or 'Product'}: {qty_disp} {unit_noun} x Rs. {inr(rate_disp)} = Rs. {inr(subtotal)}")
        if qi["specs"]:
            product_lines.append(f"  Specs: {qi['specs']}")

    # Reconstruct snapshot customer info
    try:
        snap = json.loads(quotation["customer_snapshot"]) if quotation["customer_snapshot"] else {}
    except Exception:
        snap = {}

    quote_lines = [
        settings.get("company_name", ""),
        settings.get("company_location", ""),
        f"GST: {settings.get('gst_number', '')}",
        "",
        f"Quote for: {snap.get('name', enquiry['customer_name'])}" +
            (f" ({snap.get('company', '')})" if snap.get("company") else ""),
        f"Quotation v{quotation['version']}",
        "",
        "Products:",
        *product_lines,
        "",
        f"Total: Rs. {inr(grand_total)}",
        "",
        f"Advance ({advance_pct:.0f}%): Rs. {inr(advance_amt)}",
        f"Balance ({100 - advance_pct:.0f}%): Rs. {inr(balance_amt)}",
        f"Balance due within {quotation['balance_days'] or settings.get('balance_days', '30')} days of delivery",
        "",
        f"Delivery: {fdate(quotation['delivery_date']) if quotation['delivery_date'] else 'TBD'}",
        "",
        "Bank details:",
        f"  A/c name: {settings.get('bank_account_name', '')}",
        f"  A/c no: {settings.get('bank_account_number', '') or 'not set in Settings'}",
        f"  IFSC: {settings.get('bank_ifsc', '') or 'not set in Settings'}",
        f"  Bank: {settings.get('bank_name', '') or 'not set in Settings'}",
    ]
    quote_text = "\n".join(quote_lines)
    whatsapp_url = "https://wa.me/?text=" + urlquote(quote_text)

    return render_template(
        "quotation_view.html",
        enquiry=enquiry, quotation=quotation, q_items=q_items,
        quote_text=quote_text, whatsapp_url=whatsapp_url,
        total=grand_total, advance_amt=advance_amt, balance_amt=balance_amt,
    )


@app.route("/enquiry/<int:eid>/quotation/<int:qid>/mark-sent", methods=["POST"])
@login_required
def enquiry_quotation_mark_sent(eid, qid):
    db = get_db()
    quotation = db.execute("SELECT * FROM quotations WHERE id = ? AND enquiry_id = ?", (qid, eid)).fetchone()
    if quotation is None:
        flash("Quotation not found.", "error")
        return redirect(url_for("enquiry_detail", eid=eid))

    sent_date = request.form.get("sent_date", "").strip() or today_ist().isoformat()
    settings = get_settings()
    followup_days = int(_to_float(settings.get("followup_days_after_sent", "3"), 3) or 3)
    try:
        followup_date = _next_working_days(sent_date, followup_days).isoformat()
    except Exception:
        followup_date = _next_working_days(today_ist(), followup_days).isoformat()

    ts = now_str()
    db.execute(
        "UPDATE quotations SET status='sent', sent_date=?, updated_at=? WHERE id=?",
        (sent_date, ts, qid),
    )
    db.execute(
        "UPDATE enquiries SET status='quotation_sent', next_followup_date=?, updated_at=? WHERE id=?",
        (followup_date, ts, eid),
    )
    db.commit()
    log_audit("quotation_mark_sent", "quotation", qid,
              new_values={"enquiry_id": eid, "sent_date": sent_date, "version": quotation["version"]})
    flash(f"Quotation v{quotation['version']} marked as sent. Follow-up suggested for {fdate(followup_date)}.", "success")
    return redirect(url_for("enquiry_quotation_view", eid=eid, qid=qid))


@app.route("/enquiry/<int:eid>/quotation/<int:qid>/confirm", methods=["POST"])
@login_required
def enquiry_quotation_confirm(eid, qid):
    """Redirect to confirm-order form pre-populated from this quotation."""
    return redirect(url_for("enquiry_detail", eid=eid) + f"#confirm-order?qid={qid}")


# ---------------------------------------------------------------------------
# Phase 3: Follow-ups view
# ---------------------------------------------------------------------------

@app.route("/followups")
@login_required
def followups_page():
    db = get_db()
    today_str = today_ist().isoformat()
    upcoming_limit = (today_ist() + timedelta(days=7)).isoformat()

    # Get enquiries with next_followup_date set, not lost/confirmed
    def _get_fu_enquiries(condition, params=()):
        return db.execute(
            f"""SELECT e.*, e.next_followup_date
                FROM enquiries e
                WHERE e.next_followup_date IS NOT NULL AND e.next_followup_date != ''
                  AND e.status NOT IN ('lost', 'confirmed', 'partially_confirmed')
                  AND {condition}
                ORDER BY e.next_followup_date ASC""",
            params,
        ).fetchall()

    overdue = _get_fu_enquiries("e.next_followup_date < ?", (today_str,))
    due_today = _get_fu_enquiries("e.next_followup_date = ?", (today_str,))
    upcoming = _get_fu_enquiries(
        "e.next_followup_date > ? AND e.next_followup_date <= ?",
        (today_str, upcoming_limit),
    )
    return render_template(
        "followups.html",
        overdue=overdue, due_today=due_today, upcoming=upcoming,
        today_str=today_str,
    )


# ---------------------------------------------------------------------------
# Phase 3: Historical enquiry reconciliation
# ---------------------------------------------------------------------------

@app.route("/reconcile/enquiries")
@login_required
@admin_required
def reconcile_enquiries():
    db = get_db()
    status_filter = request.args.get("status", "")
    partner_filter = request.args.get("partner", "").strip()
    age_min = request.args.get("age_min", "").strip()
    age_max = request.args.get("age_max", "").strip()

    today_str = today_ist().isoformat()
    conditions = [
        "e.is_legacy = 1",
        "e.id NOT IN (SELECT enquiry_id FROM enquiry_reviews)",
    ]
    params = []

    if status_filter:
        conditions.append("e.status = ?")
        params.append(status_filter)
    if partner_filter:
        conditions.append("e.partner_name LIKE ?")
        params.append(f"%{partner_filter}%")
    if age_min:
        try:
            days = int(age_min)
            cutoff = (today_ist() - timedelta(days=days)).isoformat()
            conditions.append("e.enquiry_date <= ?")
            params.append(cutoff)
        except ValueError:
            pass
    if age_max:
        try:
            days = int(age_max)
            cutoff = (today_ist() - timedelta(days=days)).isoformat()
            conditions.append("e.enquiry_date >= ?")
            params.append(cutoff)
        except ValueError:
            pass

    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    enquiries_list = db.execute(
        f"SELECT e.* FROM enquiries e {where} ORDER BY e.enquiry_date ASC",
        params,
    ).fetchall()

    # Build result with computed fields
    results = []
    for e in enquiries_list:
        items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ?", (e["id"],)).fetchall()
        categories = [i["product_category"] for i in items if i["product_category"]]
        if len(categories) > 2:
            product_summary = f"{categories[0]}, {categories[1]} +{len(categories) - 2} more"
        else:
            product_summary = ", ".join(categories) if categories else "-"
        quoted_value = sum(
            _to_float(i["rate"]) * _to_float(i["quantity"], 1.0)
            for i in items
        )
        try:
            enq_date = date.fromisoformat(str(e["enquiry_date"] or today_str)[:10])
            age_days = (today_ist() - enq_date).days
        except ValueError:
            age_days = 0
        results.append({
            "e": e,
            "product_summary": product_summary,
            "quoted_value": round(quoted_value, 2),
            "age_days": age_days,
        })

    lost_reasons = db.execute("SELECT * FROM lost_reasons WHERE is_active=1 ORDER BY name").fetchall()
    partners = db.execute("SELECT DISTINCT partner_name FROM enquiries WHERE partner_name IS NOT NULL ORDER BY partner_name").fetchall()

    return render_template(
        "reconcile_enquiries.html",
        results=results, lost_reasons=lost_reasons, partners=partners,
        status_filter=status_filter, partner_filter=partner_filter,
        age_min=age_min, age_max=age_max,
    )


@app.route("/reconcile/enquiries/<int:eid>/review", methods=["POST"])
@login_required
@admin_required
def reconcile_enquiry_review(eid):
    db = get_db()
    enquiry = db.execute("SELECT * FROM enquiries WHERE id = ?", (eid,)).fetchone()
    if enquiry is None:
        flash("Enquiry not found.", "error")
        return redirect(url_for("reconcile_enquiries"))

    action = request.form.get("action", "").strip()
    valid_actions = ("still_active", "followup_required", "postponed", "lost", "converted", "duplicate")
    if action not in valid_actions:
        flash("Invalid action.", "error")
        return redirect(url_for("reconcile_enquiries"))

    notes = request.form.get("notes", "").strip() or None
    linked_enquiry_id = request.form.get("linked_enquiry_id", "").strip() or None
    if linked_enquiry_id:
        try:
            linked_enquiry_id = int(linked_enquiry_id)
        except ValueError:
            linked_enquiry_id = None

    ts = now_str()
    user = get_current_user()
    resolved_by = user["name"] if user else None

    # Update enquiry status based on review action
    if action == "lost":
        lost_reason_id = request.form.get("lost_reason_id", "").strip() or None
        if lost_reason_id:
            try:
                lost_reason_id = int(lost_reason_id)
            except ValueError:
                lost_reason_id = None
        db.execute("UPDATE enquiries SET status='lost', lost_reason_id=?, updated_at=? WHERE id=?",
                   (lost_reason_id, ts, eid))
    elif action == "postponed":
        postponed_until = request.form.get("postponed_until", "").strip() or None
        db.execute("UPDATE enquiries SET status='postponed', postponed_until=?, updated_at=? WHERE id=?",
                   (postponed_until, ts, eid))
    elif action in ("still_active", "followup_required"):
        db.execute("UPDATE enquiries SET status='qualified', updated_at=? WHERE id=?", (ts, eid))
    # 'converted' and 'duplicate' just log the review without changing status

    # Insert review record
    db.execute(
        """INSERT INTO enquiry_reviews (enquiry_id, action, resolved_by, resolved_at, notes, linked_enquiry_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (eid, action, resolved_by, ts, notes, linked_enquiry_id, ts),
    )
    db.commit()
    log_audit("enquiry_review", "enquiry", eid,
              new_values={"action": action, "resolved_by": resolved_by})
    flash(f"Enquiry review saved: {action}.", "success")
    return redirect(url_for("reconcile_enquiries"))


# ---------------------------------------------------------------------------
# Phase 3: Updated enquiry list with extra filters
# ---------------------------------------------------------------------------

def _query_enquiries(q, product_filter, delivery_from, delivery_to, sort, sort_dir, bucket="active",
                     status_filter="", partner_filter="", salesperson_id="", followup_due="", source_filter=""):
    """Extended in Phase 3 to support status, partner, salesperson, followup_due, source filters.
    Backward-compatible: extra params default to empty string."""
    db = get_db()
    clauses = []
    params = []
    if q:
        clauses.append("(customer_name LIKE ? OR company_name LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if delivery_from:
        clauses.append("delivery_date >= ?")
        params.append(delivery_from)
    if delivery_to:
        clauses.append("delivery_date <= ?")
        params.append(delivery_to)
    if status_filter:
        clauses.append("status = ?")
        params.append(status_filter)
    if partner_filter:
        clauses.append("partner_name LIKE ?")
        params.append(f"%{partner_filter}%")
    if salesperson_id:
        try:
            clauses.append("salesperson_id = ?")
            params.append(int(salesperson_id))
        except (ValueError, TypeError):
            pass
    if source_filter:
        try:
            clauses.append("enquiry_source_id = ?")
            params.append(int(source_filter))
        except (ValueError, TypeError):
            pass

    today_str = today_ist().isoformat()
    upcoming_limit = (today_ist() + timedelta(days=7)).isoformat()
    if followup_due == "today":
        clauses.append("next_followup_date = ?")
        params.append(today_str)
    elif followup_due == "overdue":
        clauses.append("next_followup_date < ?")
        params.append(today_str)
    elif followup_due == "upcoming":
        clauses.append("next_followup_date >= ?")
        clauses.append("next_followup_date <= ?")
        params.append(today_str)
        params.append(upcoming_limit)

    cutoff = (today_ist() - timedelta(days=ARCHIVE_DAYS)).isoformat()
    if bucket == "archive":
        clauses.append("enquiry_date < ?")
        params.append(cutoff)
    else:
        clauses.append("(enquiry_date IS NULL OR enquiry_date >= ?)")
        params.append(cutoff)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = db.execute(
        f"SELECT * FROM enquiries {where} ORDER BY enquiry_date DESC, created_at DESC", params
    ).fetchall()

    results = []
    for e in rows:
        items = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id = ?", (e["id"],)).fetchall()
        # Phase 3: show enquiries regardless of confirmation status (old logic excluded confirmed)
        # We now keep enquiries in the list even if confirmed; use status filter to narrow.
        # For backward compat with the archive/active pages, still exclude fully-confirmed
        # enquiries from the main list (they go to Orders), UNLESS a status filter is set.
        if not status_filter and any(i["confirmed"] for i in items):
            continue
        categories = [i["product_category"] for i in items if i["product_category"]]
        if product_filter and product_filter not in categories:
            continue
        if len(categories) > 2:
            product_summary = f"{categories[0]}, {categories[1]} +{len(categories) - 2} more"
        else:
            product_summary = ", ".join(categories) if categories else "-"
        quoted_value = sum(
            _to_float(i["rate"]) * _to_float(i["quantity"], 1.0)
            for i in items
        )
        results.append({
            "e": e,
            "product_summary": product_summary,
            "confirmed": any(i["confirmed"] for i in items),
            "quoted_value": round(quoted_value, 2),
        })

    sort_keys = {
        "customer": lambda r: (r["e"]["customer_name"] or "").lower(),
        "enquiry_date": lambda r: r["e"]["enquiry_date"] or "",
        "product": lambda r: r["product_summary"].lower(),
        "delivery": lambda r: r["e"]["delivery_date"] or "9999-99-99",
    }
    if sort in sort_keys:
        results.sort(key=sort_keys[sort], reverse=(sort_dir == "desc"))
    return results


# ---------------------------------------------------------------------------
# Phase 4: Updated Dashboard — daily command centre
# ---------------------------------------------------------------------------

def _get_priority_actions(db, settings):
    """Return up to 5 priority action cards for the dashboard."""
    today = today_ist()
    today_s = today.isoformat()
    actions = []

    high_value_threshold = _to_float(settings.get("high_value_enquiry_threshold", "50000"), 50000)
    inactivity_days = int(_to_float(settings.get("customer_inactivity_days_alert", "90"), 90))

    # Priority 1: Overdue follow-ups
    overdue_fu = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE next_followup_date < ? AND next_followup_date != '' "
        "AND next_followup_date IS NOT NULL AND status IN ('quotation_sent','follow_up')",
        (today_s,),
    ).fetchone()["c"]
    if overdue_fu:
        actions.append({
            "priority": 1, "count": overdue_fu,
            "text": f"{overdue_fu} enquir{'y is' if overdue_fu == 1 else 'ies are'} overdue for follow-up",
            "link": url_for("enquiries", followup_due="overdue"),
            "color": "danger",
        })

    # Priority 2: Follow-ups due today
    due_today = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE next_followup_date = ? "
        "AND status NOT IN ('lost','confirmed','partially_confirmed')",
        (today_s,),
    ).fetchone()["c"]
    if due_today:
        actions.append({
            "priority": 2, "count": due_today,
            "text": f"{due_today} follow-up{'s' if due_today != 1 else ''} due today",
            "link": url_for("followups_page"),
            "color": "accent",
        })

    # Priority 3: Quotations sent >14 days ago with no follow-up
    cutoff_14 = (today - timedelta(days=14)).isoformat()
    stale_sent = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE status='quotation_sent' AND enquiry_date < ? "
        "AND (next_followup_date IS NULL OR next_followup_date = '')",
        (cutoff_14,),
    ).fetchone()["c"]
    if stale_sent:
        actions.append({
            "priority": 3, "count": stale_sent,
            "text": f"{stale_sent} quotation{'s' if stale_sent != 1 else ''} sent with no follow-up recorded",
            "link": url_for("enquiries", status="quotation_sent"),
            "color": "warn",
        })

    # Priority 4: High-value enquiries with no follow-up date
    hv = db.execute(
        """SELECT COUNT(DISTINCT e.id) c FROM enquiries e
           JOIN enquiry_items i ON i.enquiry_id = e.id
           WHERE e.status NOT IN ('lost','confirmed','partially_confirmed')
             AND (e.next_followup_date IS NULL OR e.next_followup_date = '')
           GROUP BY e.id
           HAVING SUM(i.rate * i.quantity) > ?""",
        (high_value_threshold,),
    ).fetchall()
    hv_count = len(hv)
    if hv_count:
        actions.append({
            "priority": 4, "count": hv_count,
            "text": f"{hv_count} high-value enquir{'y needs' if hv_count == 1 else 'ies need'} attention",
            "link": url_for("enquiries"),
            "color": "warn",
        })

    # Priority 5: Upcoming dispatches (item_delivery_date within 7 days, not dispatched)
    upcoming_cutoff = (today + timedelta(days=7)).isoformat()
    upcoming_disp = db.execute(
        "SELECT COUNT(*) c FROM enquiry_items WHERE confirmed = 1 AND dispatched = 0 "
        "AND item_delivery_date IS NOT NULL AND item_delivery_date != '' "
        "AND item_delivery_date <= ? AND item_delivery_date >= ?",
        (upcoming_cutoff, today_s),
    ).fetchone()["c"]
    if upcoming_disp:
        actions.append({
            "priority": 5, "count": upcoming_disp,
            "text": f"{upcoming_disp} dispatch{'es' if upcoming_disp != 1 else ''} due within 7 days",
            "link": url_for("orders_page"),
            "color": "accent",
        })

    # Priority 6: Legacy enquiries needing review
    legacy = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE is_legacy = 1 "
        "AND id NOT IN (SELECT enquiry_id FROM enquiry_reviews)"
    ).fetchone()["c"]
    if legacy:
        actions.append({
            "priority": 6, "count": legacy,
            "text": f"{legacy} legacy enquir{'y needs' if legacy == 1 else 'ies need'} individual review",
            "link": url_for("reconcile_enquiries"),
            "color": "muted",
        })

    # Priority 7: Customer reactivation
    cutoff_inactivity = (today - timedelta(days=inactivity_days)).isoformat()
    # Customers with last confirmed order date > N days ago
    inactive = db.execute(
        """SELECT COUNT(DISTINCT c.id) c FROM customers c
           WHERE c.is_active = 1
             AND c.id IN (
                 SELECT e.customer_id FROM enquiries e
                 JOIN enquiry_items i ON i.enquiry_id = e.id
                 WHERE i.confirmed = 1 AND e.customer_id IS NOT NULL
                   AND e.is_legacy = 0
             )
             AND c.id NOT IN (
                 SELECT e.customer_id FROM enquiries e
                 JOIN enquiry_items i ON i.enquiry_id = e.id
                 WHERE i.confirmed = 1 AND e.customer_id IS NOT NULL
                   AND e.is_legacy = 0
                   AND COALESCE(i.dispatched_date, i.confirmed_date) > ?
                   AND (i.dispatched_date IS NOT NULL OR i.confirmed_date IS NOT NULL)
             )""",
        (cutoff_inactivity,),
    ).fetchone()["c"]
    if inactive:
        actions.append({
            "priority": 7, "count": inactive,
            "text": f"{inactive} customer{'s have' if inactive != 1 else ' has'} not ordered in {inactivity_days}+ days",
            "link": url_for("masters_customers", inactivity="alert"),
            "color": "warn",
        })

    return actions[:5]


@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    settings = get_settings()
    today = today_ist()
    today_s = today.isoformat()
    user = get_current_user()
    tour_status, checklist_hidden = _get_onboarding(db, user["id"])

    # Priority actions
    priority_actions = _get_priority_actions(db, settings)

    # Confirmed orders at a glance
    confirmed_orders_count = db.execute(
        "SELECT COUNT(DISTINCT e.id) c FROM enquiries e "
        "JOIN enquiry_items i ON i.enquiry_id = e.id WHERE i.confirmed = 1"
    ).fetchone()["c"]
    confirmed_order_value = db.execute(
        "SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v "
        "FROM enquiry_items i WHERE i.confirmed = 1"
    ).fetchone()["v"] or 0

    # Monthly target progress
    monthly_target = _to_float(settings.get("monthly_target", "4166667"), 4166667)
    month_start = today.replace(day=1).isoformat()
    month_confirmed = db.execute(
        """SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v
           FROM enquiry_items i
           JOIN enquiries e ON e.id = i.enquiry_id
           WHERE i.confirmed = 1 AND e.is_legacy = 0 AND i.confirmed_date >= ?""",
        (month_start,),
    ).fetchone()["v"] or 0
    target_pct = round(100 * month_confirmed / monthly_target, 1) if monthly_target > 0 else 0

    # Follow-ups due today
    followups_today = db.execute(
        """SELECT e.id, e.customer_name, e.company_name, e.partner_name, e.status
           FROM enquiries e
           WHERE e.next_followup_date = ?
             AND e.status NOT IN ('lost','confirmed','partially_confirmed')
           ORDER BY e.customer_name LIMIT 5""",
        (today_s,),
    ).fetchall()
    followups_today_total = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE next_followup_date = ? "
        "AND status NOT IN ('lost','confirmed','partially_confirmed')",
        (today_s,),
    ).fetchone()["c"]

    # Recent confirmed orders (last 5)
    recent_confirmed = db.execute(
        """SELECT DISTINCT e.id, e.customer_name, e.company_name, e.enquiry_date, e.status,
                  COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) as order_value
           FROM enquiries e
           JOIN enquiry_items i ON i.enquiry_id = e.id
           WHERE i.confirmed = 1 AND e.status IN ('confirmed','partially_confirmed')
           GROUP BY e.id
           ORDER BY MAX(i.confirmed_date) DESC LIMIT 5"""
    ).fetchall()

    # Tally finance summary (admin only — gracefully absent for non-admins)
    tally_outstanding_paise = 0
    tally_overdue_paise = 0
    tally_snap_date = None
    pending_finance_batches = 0
    tally_this_month_paise = 0
    tally_monthly = []
    is_admin = session.get("is_admin", False)
    if is_admin:
        db2 = get_db()
        snap_row = db2.execute(
            "SELECT id, snapshot_date FROM tally_receivable_snapshots WHERE is_current=1 LIMIT 1"
        ).fetchone()
        if snap_row:
            tally_snap_date = snap_row["snapshot_date"]
            totals = db2.execute(
                """SELECT SUM(tri.pending_paise) AS total,
                          SUM(CASE WHEN tri.due_date < trs.snapshot_date
                                   THEN tri.pending_paise ELSE 0 END) AS overdue
                   FROM tally_receivable_items tri
                   JOIN tally_receivable_snapshots trs ON trs.id = tri.snapshot_id
                   WHERE tri.snapshot_id = ?""",
                (snap_row["id"],)
            ).fetchone()
            tally_outstanding_paise = totals["total"] or 0
            tally_overdue_paise = totals["overdue"] or 0
        pending_finance_batches = db2.execute(
            "SELECT COUNT(*) FROM tally_import_batches WHERE status='pending'"
        ).fetchone()[0]
        tally_monthly = _tally_monthly_summary(db2, months=3)
        this_month = today.strftime("%Y-%m")
        tally_this_month_paise = sum(
            m["total_paise"] for m in tally_monthly if m["month"] == this_month
        )

    return render_template(
        "dashboard.html",
        priority_actions=priority_actions,
        confirmed_orders_count=confirmed_orders_count,
        confirmed_order_value=round(confirmed_order_value, 2),
        monthly_target=monthly_target,
        month_confirmed=round(month_confirmed, 2),
        target_pct=min(target_pct, 100),
        target_pct_raw=target_pct,
        followups_today=followups_today,
        followups_today_total=followups_today_total,
        recent_confirmed=recent_confirmed,
        tally_outstanding_paise=tally_outstanding_paise,
        tally_overdue_paise=tally_overdue_paise,
        tally_snap_date=tally_snap_date,
        pending_finance_batches=pending_finance_batches,
        tally_this_month_paise=tally_this_month_paise,
        tally_monthly=tally_monthly,
        is_admin=is_admin,
        tour_status=tour_status,
        checklist_hidden=checklist_hidden,
        tour_version=TOUR_VERSION,
        # Checklist completion signals (derive from live data)
        cl_product_mappings_done=db.execute(
            "SELECT COUNT(*) FROM historical_product_mappings WHERE status='pending'"
        ).fetchone()[0] == 0,
        cl_customers_done=db.execute(
            "SELECT COUNT(*) FROM customers WHERE is_active=1"
        ).fetchone()[0] > 0,
        cl_salespeople_done=db.execute(
            "SELECT COUNT(*) FROM salespersons WHERE is_active=1"
        ).fetchone()[0] > 0,
        cl_tally_done=db.execute(
            "SELECT COUNT(*) FROM tally_import_batches WHERE status='approved'"
        ).fetchone()[0] > 0,
        cl_stock_done=db.execute(
            "SELECT COUNT(*) FROM raw_material_stock_counts WHERE status='approved'"
        ).fetchone()[0] > 0,
        cl_open_enquiries=db.execute(
            "SELECT COUNT(*) FROM enquiries WHERE is_legacy=1 AND status='qualified'"
        ).fetchone()[0],
        cl_pending_dispatches=db.execute(
            "SELECT COUNT(*) FROM enquiry_items WHERE confirmed=1 AND dispatched=0"
        ).fetchone()[0],
    )


# ---------------------------------------------------------------------------
# Phase 4: Sales & Growth
# ---------------------------------------------------------------------------

@app.route("/sales")
@login_required
def sales_page():
    db = get_db()
    settings = get_settings()
    today = today_ist()
    v2_live_date = settings.get("v2_live_date", "")

    # Filters
    date_from = request.args.get("date_from", "").strip() or today.replace(day=1).isoformat()
    date_to = request.args.get("date_to", "").strip() or today.isoformat()
    partner = request.args.get("partner", "").strip()
    sp_id = request.args.get("salesperson_id", "").strip()

    base_conditions = ["e.enquiry_date BETWEEN ? AND ?"]
    base_params = [date_from, date_to]
    if partner:
        base_conditions.append("e.partner_name = ?")
        base_params.append(partner)
    if sp_id:
        try:
            base_conditions.append("e.salesperson_id = ?")
            base_params.append(int(sp_id))
        except (ValueError, TypeError):
            pass
    where = "WHERE " + " AND ".join(base_conditions) if base_conditions else ""

    # Pipeline summary
    qualified_count = db.execute(
        f"SELECT COUNT(*) c FROM enquiries e {where}", base_params
    ).fetchone()["c"]

    quoted_value = db.execute(
        f"""SELECT COALESCE(SUM(i.rate * i.quantity), 0) v FROM enquiries e
            JOIN enquiry_items i ON i.enquiry_id = e.id {where}
            AND e.status IN ('qualified','quotation_sent','follow_up','partially_confirmed')""",
        base_params,
    ).fetchone()["v"] or 0

    # Active pipeline: sum of unconfirmed portions across all open enquiry items.
    # For partially confirmed items (confirmed_qty < quantity) the remainder stays in pipeline.
    # Formula: rate * (quantity - COALESCE(confirmed_qty, 0)) for all non-lost/postponed items.
    active_pipeline = db.execute(
        f"""SELECT COALESCE(SUM(i.rate * (i.quantity - COALESCE(i.confirmed_qty, 0))), 0) v
            FROM enquiries e
            JOIN enquiry_items i ON i.enquiry_id = e.id {where}
            AND e.status NOT IN ('lost','postponed')""",
        base_params,
    ).fetchone()["v"] or 0

    confirmed_count = db.execute(
        f"""SELECT COUNT(DISTINCT e.id) c FROM enquiries e
            JOIN enquiry_items i ON i.enquiry_id = e.id {where}
            AND i.confirmed = 1""",
        base_params,
    ).fetchone()["c"]

    confirmed_value = db.execute(
        f"""SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v
            FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
            {where} AND i.confirmed = 1""",
        base_params,
    ).fetchone()["v"] or 0

    partial_count = db.execute(
        f"SELECT COUNT(*) c FROM enquiries e {where} AND e.status = 'partially_confirmed'",
        base_params,
    ).fetchone()["c"]

    # Lost enquiries by reason
    lost_by_reason = db.execute(
        f"""SELECT COALESCE(lr.name, 'Unmapped') as reason_name, COUNT(*) c
            FROM enquiries e LEFT JOIN lost_reasons lr ON lr.id = e.lost_reason_id
            {where} AND e.status = 'lost'
            GROUP BY reason_name ORDER BY c DESC""",
        base_params,
    ).fetchall()

    # Follow-up performance
    avg_days_to_followup = db.execute(
        f"""SELECT AVG(JULIANDAY(ef.followup_date) - JULIANDAY(e.enquiry_date)) avg_days
            FROM enquiry_followups ef
            JOIN enquiries e ON e.id = ef.enquiry_id
            {where}
            AND ef.id = (SELECT MIN(id) FROM enquiry_followups WHERE enquiry_id = e.id)""",
        base_params,
    ).fetchone()["avg_days"]

    no_followup_count = db.execute(
        f"""SELECT COUNT(*) c FROM enquiries e {where}
            AND e.status NOT IN ('lost','confirmed','partially_confirmed')
            AND e.id NOT IN (SELECT enquiry_id FROM enquiry_followups)""",
        base_params,
    ).fetchone()["c"]

    overdue_fu = db.execute(
        f"""SELECT COUNT(*) c FROM enquiries e {where}
            AND e.next_followup_date < ? AND e.next_followup_date IS NOT NULL AND e.next_followup_date != ''
            AND e.status IN ('quotation_sent','follow_up')""",
        base_params + [today.isoformat()],
    ).fetchone()["c"]

    # Product performance
    product_perf = db.execute(
        f"""SELECT COALESCE(pc.name, 'Unmapped') as cat_name,
                   COUNT(DISTINCT e.id) as enquiry_count,
                   COALESCE(SUM(i.rate * i.quantity), 0) as quoted_val,
                   COALESCE(SUM(CASE WHEN i.confirmed=1 THEN i.rate * COALESCE(i.confirmed_qty, i.quantity) ELSE 0 END), 0) as confirmed_val
            FROM enquiries e
            JOIN enquiry_items i ON i.enquiry_id = e.id
            LEFT JOIN product_categories pc ON pc.id = i.product_category_id
            {where}
            AND (pc.name IS NULL OR (LOWER(pc.name) NOT LIKE '%freight%' AND LOWER(pc.name) NOT LIKE '%transport%'))
            GROUP BY cat_name ORDER BY confirmed_val DESC""",
        base_params,
    ).fetchall()

    # Industry performance
    industry_perf = db.execute(
        f"""SELECT COALESCE(ind.name, 'Unmapped') as ind_name,
                   COUNT(DISTINCT e.id) as enquiry_count,
                   COALESCE(SUM(CASE WHEN i.confirmed=1 THEN i.rate * COALESCE(i.confirmed_qty, i.quantity) ELSE 0 END), 0) as confirmed_val
            FROM enquiries e
            LEFT JOIN customers c ON c.id = e.customer_id
            LEFT JOIN industries ind ON ind.id = c.industry_id
            LEFT JOIN enquiry_items i ON i.enquiry_id = e.id
            {where}
            GROUP BY ind_name ORDER BY confirmed_val DESC""",
        base_params,
    ).fetchall()

    # Source performance
    source_perf = db.execute(
        f"""SELECT COALESCE(es.name, 'Unmapped') as src_name,
                   COUNT(DISTINCT e.id) as enquiry_count,
                   COALESCE(SUM(CASE WHEN i.confirmed=1 THEN i.rate * COALESCE(i.confirmed_qty, i.quantity) ELSE 0 END), 0) as confirmed_val
            FROM enquiries e
            LEFT JOIN enquiry_sources es ON es.id = e.enquiry_source_id
            LEFT JOIN enquiry_items i ON i.enquiry_id = e.id
            {where}
            GROUP BY src_name ORDER BY confirmed_val DESC""",
        base_params,
    ).fetchall()

    # Partner activity
    partner_activity = db.execute(
        f"""SELECT e.partner_name, COUNT(DISTINCT e.id) as enquiry_count,
                   COALESCE(SUM(CASE WHEN i.confirmed=1 THEN i.rate * COALESCE(i.confirmed_qty, i.quantity) ELSE 0 END), 0) as confirmed_val
            FROM enquiries e
            LEFT JOIN enquiry_items i ON i.enquiry_id = e.id
            {where}
            GROUP BY e.partner_name ORDER BY confirmed_val DESC""",
        base_params,
    ).fetchall()

    # Salesperson performance
    salespeople = db.execute("SELECT * FROM salespersons WHERE is_active=1 ORDER BY name").fetchall()
    # Determine current quarter
    current_quarter = (today.month - 1) // 3 + 1
    quarter_start = date(today.year, (current_quarter - 1) * 3 + 1, 1)
    if current_quarter == 4:
        quarter_end = date(today.year, 12, 31)
    else:
        quarter_end = date(today.year, current_quarter * 3 + 1, 1) - timedelta(days=1)

    sp_performance = []
    for sp in salespeople:
        # Get target for this quarter
        target_row = db.execute(
            "SELECT target_amount FROM salesperson_quarterly_targets WHERE salesperson_id=? AND year=? AND quarter=?",
            (sp["id"], today.year, current_quarter),
        ).fetchone()
        target = target_row["target_amount"] if target_row else (sp["quarterly_target"] or 5000000)

        sp_enquiry_count = db.execute(
            "SELECT COUNT(*) c FROM enquiries WHERE salesperson_id=? AND status != 'lost' "
            "AND enquiry_date BETWEEN ? AND ?",
            (sp["id"], quarter_start.isoformat(), quarter_end.isoformat()),
        ).fetchone()["c"]

        sp_confirmed = db.execute(
            """SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v
               FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
               WHERE e.salesperson_id = ? AND i.confirmed = 1 AND e.is_legacy = 0
                 AND i.confirmed_date >= ? AND i.confirmed_date <= ?""",
            (sp["id"], quarter_start.isoformat(), quarter_end.isoformat()),
        ).fetchone()["v"] or 0

        # Count only customers first seen on or after v2_live_date (genuinely new,
        # not legacy records added during historical reconciliation).
        new_cust_cutoff = v2_live_date if v2_live_date else quarter_start.isoformat()
        new_customers = db.execute(
            """SELECT COUNT(DISTINCT c.id) c FROM customers c
               JOIN enquiries e ON e.customer_id = c.id
               WHERE e.salesperson_id = ? AND c.created_at >= ? AND c.created_at >= ?""",
            (sp["id"], quarter_start.isoformat(), new_cust_cutoff),
        ).fetchone()["c"]

        achievement_pct = round(100 * sp_confirmed / target, 1) if target > 0 else 0

        sp_performance.append({
            "name": sp["name"],
            "id": sp["id"],
            "enquiry_count": sp_enquiry_count,
            "confirmed_value": round(sp_confirmed, 2),
            "target": target,
            "achievement_pct": achievement_pct,
            "remaining": max(0, round(target - sp_confirmed, 2)),
            "new_customers": new_customers,
        })

    # Customer concentration — top 5
    top_customers = db.execute(
        f"""SELECT COALESCE(c.company_name, e.customer_name) as cust_name,
                   COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) as val
            FROM enquiries e
            JOIN enquiry_items i ON i.enquiry_id = e.id
            LEFT JOIN customers c ON c.id = e.customer_id
            {where} AND i.confirmed = 1
            GROUP BY cust_name ORDER BY val DESC LIMIT 5""",
        base_params,
    ).fetchall()
    total_confirmed_for_share = confirmed_value if confirmed_value else 1

    # Dropdown data
    all_partners = db.execute(
        "SELECT DISTINCT partner_name FROM enquiries WHERE partner_name IS NOT NULL ORDER BY partner_name"
    ).fetchall()
    all_salespeople = db.execute("SELECT * FROM salespersons WHERE is_active=1 ORDER BY name").fetchall()

    return render_template(
        "sales.html",
        date_from=date_from, date_to=date_to, partner_filter=partner, sp_filter=sp_id,
        v2_live_date=v2_live_date,
        qualified_count=qualified_count, quoted_value=round(quoted_value, 2),
        active_pipeline=round(active_pipeline, 2),
        confirmed_count=confirmed_count, confirmed_value=round(confirmed_value, 2),
        partial_count=partial_count,
        lost_by_reason=lost_by_reason,
        avg_days_to_followup=round(avg_days_to_followup, 1) if avg_days_to_followup else None,
        no_followup_count=no_followup_count, overdue_fu=overdue_fu,
        product_perf=product_perf, industry_perf=industry_perf,
        source_perf=source_perf, partner_activity=partner_activity,
        sp_performance=sp_performance,
        current_quarter=current_quarter, quarter_year=today.year,
        top_customers=top_customers, total_confirmed_for_share=total_confirmed_for_share,
        all_partners=all_partners, all_salespeople=all_salespeople,
    )


# ---------------------------------------------------------------------------
# Phase 4: Growth Calculator
# ---------------------------------------------------------------------------

@app.route("/sales/growth-calculator")
@login_required
def growth_calculator():
    return render_template("growth_calculator.html")


# ---------------------------------------------------------------------------
# Phase 4: Weekly Review
# ---------------------------------------------------------------------------

@app.route("/sales/weekly-review")
@login_required
def weekly_review():
    db = get_db()
    settings = get_settings()
    today = today_ist()

    # Allow selecting a reporting week via ?week_start=YYYY-MM-DD
    week_start_param = request.args.get("week_start", "").strip()
    if week_start_param:
        try:
            from datetime import date as _date
            monday = _date.fromisoformat(week_start_param)
            # Snap to Monday
            monday = monday - timedelta(days=monday.weekday())
        except ValueError:
            monday = today - timedelta(days=today.weekday())
    else:
        monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    monday_s = monday.isoformat()
    sunday_s = sunday.isoformat()

    new_enquiries = db.execute(
        "SELECT * FROM enquiries WHERE enquiry_date >= ? AND enquiry_date <= ? ORDER BY enquiry_date",
        (monday_s, sunday_s),
    ).fetchall()

    confirmed_this_week = db.execute(
        """SELECT DISTINCT e.id, e.customer_name, e.company_name,
                  COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) as val
           FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
           WHERE i.confirmed = 1 AND i.confirmed_date >= ? AND i.confirmed_date <= ?
           GROUP BY e.id""",
        (monday_s, sunday_s),
    ).fetchall()
    confirmed_value = sum(row["val"] for row in confirmed_this_week)

    followups_completed = db.execute(
        "SELECT COUNT(*) c FROM enquiry_followups WHERE followup_date >= ? AND followup_date <= ?",
        (monday_s, sunday_s),
    ).fetchone()["c"]

    lost_this_week = db.execute(
        """SELECT e.*, lr.name as reason_name FROM enquiries e
           LEFT JOIN lost_reasons lr ON lr.id = e.lost_reason_id
           WHERE e.status = 'lost' AND e.updated_at >= ?
           ORDER BY e.updated_at DESC""",
        (monday_s,),
    ).fetchall()

    # Active pipeline (not lost/cancelled)
    pipeline_count = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE status NOT IN ('lost','cancelled')"
    ).fetchone()["c"]

    # Overdue follow-ups (next_followup_date < today and not lost)
    overdue_followups = db.execute(
        """SELECT e.id, e.customer_name, e.company_name, e.next_followup_date
           FROM enquiries e
           WHERE e.next_followup_date < ? AND e.status NOT IN ('lost','cancelled')
           ORDER BY e.next_followup_date""",
        (today.isoformat(),),
    ).fetchall()

    # Upcoming dispatches next 7 days
    next_sunday = (today + timedelta(days=7)).isoformat()
    upcoming_dispatches = db.execute(
        """SELECT i.*, e.customer_name, e.company_name FROM enquiry_items i
           JOIN enquiries e ON e.id = i.enquiry_id
           WHERE i.confirmed = 1 AND i.dispatched = 0
             AND i.item_delivery_date IS NOT NULL AND i.item_delivery_date != ''
             AND i.item_delivery_date >= ? AND i.item_delivery_date <= ?
           ORDER BY i.item_delivery_date""",
        (today.isoformat(), next_sunday),
    ).fetchall()

    # Overdue dispatch items (delivery date passed, not yet dispatched)
    overdue_dispatches = db.execute(
        """SELECT i.*, e.customer_name, e.company_name FROM enquiry_items i
           JOIN enquiries e ON e.id = i.enquiry_id
           WHERE i.confirmed = 1 AND i.dispatched = 0
             AND i.item_delivery_date IS NOT NULL AND i.item_delivery_date != ''
             AND i.item_delivery_date < ?
           ORDER BY i.item_delivery_date""",
        (today.isoformat(),),
    ).fetchall()

    priority_actions = _get_priority_actions(db, settings)

    # Tally finance snapshot
    tally_outstanding_paise = 0
    tally_overdue_paise = 0
    tally_snap_date = None
    top_overdue_customers = []
    snap_row = db.execute(
        "SELECT id, snapshot_date FROM tally_receivable_snapshots WHERE is_current=1 LIMIT 1"
    ).fetchone()
    if snap_row:
        tally_snap_date = snap_row["snapshot_date"]
        totals = db.execute(
            """SELECT SUM(tri.pending_paise) AS total,
                      SUM(CASE WHEN tri.due_date < trs.snapshot_date
                               THEN tri.pending_paise ELSE 0 END) AS overdue
               FROM tally_receivable_items tri
               JOIN tally_receivable_snapshots trs ON trs.id = tri.snapshot_id
               WHERE tri.snapshot_id = ?""",
            (snap_row["id"],),
        ).fetchone()
        tally_outstanding_paise = totals["total"] or 0
        tally_overdue_paise = totals["overdue"] or 0
        # Top overdue customers by amount (admin only — customer names are business-sensitive)
        if session.get("is_admin", False):
            top_overdue_customers = db.execute(
                """SELECT customer_name_raw,
                          SUM(CASE WHEN due_date < ? THEN pending_paise ELSE 0 END) AS overdue_paise
                   FROM tally_receivable_items WHERE snapshot_id=?
                   GROUP BY customer_name_raw
                   HAVING overdue_paise > 0
                   ORDER BY overdue_paise DESC LIMIT 5""",
                (tally_snap_date, snap_row["id"]),
            ).fetchall()

    # Tally monthly invoiced sales (last 3 months)
    tally_monthly = db.execute(
        """SELECT SUBSTR(voucher_date,1,7) AS month,
                  SUM(debit_paise) AS total_paise,
                  COUNT(*) AS voucher_count
           FROM tally_sales_vouchers tsv
           JOIN tally_import_batches tib ON tib.id = tsv.batch_id
           WHERE tib.status='approved' AND tsv.is_duplicate=0
             AND voucher_date >= date('now','-3 months')
           GROUP BY month ORDER BY month DESC""",
    ).fetchall()

    # SP target achievement (current quarter)
    from datetime import date as _d2
    _td = today
    _q = ((_td.month - 1) // 3) + 1  # calendar quarter
    _qstart = _d2(_td.year, (_q-1)*3+1, 1)
    _qend   = _d2(_td.year, _q*3, 1) + timedelta(days=31)
    _qend   = _d2(_td.year + (_q==4), ((_q%4)*3+1) if _q<4 else 1, 1) - timedelta(days=1)
    sp_targets = db.execute(
        """SELECT sp.name, sqt.target_amount,
                  COALESCE(SUM(ei.rate * COALESCE(ei.confirmed_qty, ei.quantity)),0) AS confirmed_val
           FROM salespersons sp
           LEFT JOIN salesperson_quarterly_targets sqt
               ON sqt.salesperson_id=sp.id AND sqt.year=? AND sqt.quarter=?
           LEFT JOIN enquiries e ON e.salesperson_id=sp.id
           LEFT JOIN enquiry_items ei ON ei.enquiry_id=e.id
               AND ei.confirmed=1
               AND ei.confirmed_date >= ? AND ei.confirmed_date <= ?
           WHERE sp.is_active=1
           GROUP BY sp.id""",
        (_td.year, _q, _qstart.isoformat(), _qend.isoformat()),
    ).fetchall()

    # Commission pending approval
    comm_pending_count = db.execute(
        "SELECT COUNT(*) c FROM commission_entries WHERE status='pending_approval'"
    ).fetchone()["c"]

    # Latest inventory count
    latest_stock_count = db.execute(
        "SELECT count_date FROM raw_material_stock_counts WHERE status='approved' ORDER BY count_date DESC LIMIT 1"
    ).fetchone()

    return render_template(
        "weekly_review.html",
        monday=monday, sunday=sunday, today=today,
        new_enquiries=new_enquiries,
        confirmed_this_week=confirmed_this_week,
        confirmed_value=round(confirmed_value, 2),
        followups_completed=followups_completed,
        lost_this_week=lost_this_week,
        pipeline_count=pipeline_count,
        overdue_followups=overdue_followups,
        upcoming_dispatches=upcoming_dispatches,
        overdue_dispatches=overdue_dispatches,
        priority_actions=priority_actions[:5],
        tally_outstanding_paise=tally_outstanding_paise,
        tally_overdue_paise=tally_overdue_paise,
        tally_snap_date=tally_snap_date,
        top_overdue_customers=top_overdue_customers,
        tally_monthly=tally_monthly,
        sp_targets=sp_targets,
        comm_pending_count=comm_pending_count,
        latest_stock_count=latest_stock_count,
    )


# ---------------------------------------------------------------------------
# Phase 4: Extended Customer Intelligence
# ---------------------------------------------------------------------------

@app.route("/masters/customers")
@login_required
def masters_customers():
    db = get_db()
    q = request.args.get("q", "").strip()
    inactivity_filter = request.args.get("inactivity", "").strip()
    settings = get_settings()
    warn_days = int(_to_float(settings.get("customer_inactivity_days_warn", "60"), 60))
    alert_days = int(_to_float(settings.get("customer_inactivity_days_alert", "90"), 90))
    today_s = today_ist().isoformat()

    query = """
        SELECT c.*, i.name as industry_name,
               COUNT(DISTINCT e.id) as enquiry_count,
               COUNT(DISTINCT CASE WHEN ei.confirmed=1 THEN ei.id END) as confirmed_item_count,
               MAX(CASE WHEN ei.confirmed=1 AND e.is_legacy=0 AND (ei.dispatched_date IS NOT NULL OR ei.confirmed_date IS NOT NULL) THEN COALESCE(ei.dispatched_date, ei.confirmed_date) END) as last_order_date
        FROM customers c
        LEFT JOIN industries i ON i.id = c.industry_id
        LEFT JOIN enquiries e ON e.customer_id = c.id
        LEFT JOIN enquiry_items ei ON ei.enquiry_id = e.id
    """
    conditions = []
    params = []
    if q:
        conditions.append("(c.company_name LIKE ? OR c.contact_person LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " GROUP BY c.id ORDER BY c.company_name"
    customers = db.execute(query, params).fetchall()

    # Enrich with inactivity info and filter
    enriched = []
    for c in customers:
        last_order = c["last_order_date"]
        inactivity_badge = None
        if last_order:
            try:
                last_d = date.fromisoformat(str(last_order)[:10])
                days_since = (today_ist() - last_d).days
                if days_since >= alert_days:
                    inactivity_badge = "alert"
                elif days_since >= warn_days:
                    inactivity_badge = "warn"
            except ValueError:
                pass
        # Apply inactivity filter
        if inactivity_filter == "alert" and inactivity_badge != "alert":
            continue
        if inactivity_filter == "warn" and inactivity_badge not in ("warn", "alert"):
            continue
        if inactivity_filter == "active" and inactivity_badge is not None:
            continue

        # Check for pending merge suggestions
        has_pending_merge = db.execute(
            "SELECT id FROM customer_merge_suggestions WHERE status='pending' AND (customer_a_id=? OR customer_b_id=?)",
            (c["id"], c["id"]),
        ).fetchone() is not None

        enriched.append({
            "customer": c,
            "inactivity_badge": inactivity_badge,
            "has_pending_merge": has_pending_merge,
        })

    industries = db.execute("SELECT * FROM industries WHERE is_active=1 ORDER BY name").fetchall()
    return render_template("masters_customers.html", customers=enriched, industries=industries, q=q,
                           inactivity_filter=inactivity_filter, warn_days=warn_days, alert_days=alert_days)


@app.route("/masters/customers/<int:cid>")
@login_required
def masters_customer_profile(cid):
    db = get_db()
    settings = get_settings()
    alert_days = int(_to_float(settings.get("customer_inactivity_days_alert", "90"), 90))

    customer = db.execute(
        "SELECT c.*, i.name as industry_name FROM customers c LEFT JOIN industries i ON i.id=c.industry_id WHERE c.id=?",
        (cid,)
    ).fetchone()
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("masters_customers"))
    aliases = db.execute("SELECT * FROM customer_aliases WHERE customer_id=?", (cid,)).fetchall()
    enquiries_list = db.execute("SELECT * FROM enquiries WHERE customer_id=? ORDER BY enquiry_date DESC", (cid,)).fetchall()
    enquiry_ids = [e["id"] for e in enquiries_list]
    confirmed_items = []
    confirmed_value = 0.0
    if enquiry_ids:
        placeholders = ",".join("?" * len(enquiry_ids))
        confirmed_items = db.execute(
            f"SELECT ei.*, e.enquiry_date FROM enquiry_items ei JOIN enquiries e ON e.id=ei.enquiry_id "
            f"WHERE ei.confirmed=1 AND ei.enquiry_id IN ({placeholders})",
            enquiry_ids,
        ).fetchall()
        confirmed_value = sum(
            _to_float(i["rate"]) * _to_float(i["confirmed_qty"] if i["confirmed_qty"] else i["quantity"], 1.0)
            for i in confirmed_items
        )

    # Last enquiry date
    last_enquiry = db.execute(
        "SELECT MAX(enquiry_date) d FROM enquiries WHERE customer_id=?", (cid,)
    ).fetchone()["d"]

    # Last confirmed order date
    last_order = None
    if enquiry_ids:
        last_order = db.execute(
            f"SELECT MAX(COALESCE(ei.dispatched_date, ei.confirmed_date)) d "
            f"FROM enquiry_items ei JOIN enquiries e ON e.id=ei.enquiry_id "
            f"WHERE ei.confirmed=1 AND e.is_legacy=0 "
            f"AND (ei.dispatched_date IS NOT NULL OR ei.confirmed_date IS NOT NULL) "
            f"AND ei.enquiry_id IN ({placeholders})",
            enquiry_ids,
        ).fetchone()["d"]

    # Products purchased
    products_purchased = []
    if enquiry_ids:
        products_purchased = db.execute(
            f"SELECT DISTINCT COALESCE(pc.name, ei.product_category) as pname "
            f"FROM enquiry_items ei LEFT JOIN product_categories pc ON pc.id=ei.product_category_id "
            f"WHERE ei.confirmed=1 AND ei.enquiry_id IN ({placeholders}) AND COALESCE(pc.name, ei.product_category) IS NOT NULL",
            enquiry_ids,
        ).fetchall()

    # Repeat business indicator
    repeat_count = 0
    if enquiry_ids:
        repeat_count = db.execute(
            f"SELECT COUNT(DISTINCT ei.enquiry_id) c FROM enquiry_items ei "
            f"WHERE ei.confirmed=1 AND ei.enquiry_id IN ({placeholders})",
            enquiry_ids,
        ).fetchone()["c"]

    # Reactivation flag
    reactivation = False
    if last_order:
        try:
            last_d = date.fromisoformat(str(last_order)[:10])
            if (today_ist() - last_d).days > alert_days:
                reactivation = True
        except ValueError:
            pass

    # Tally outstanding for this customer (from current snapshot)
    tally_outstanding = []
    tally_outstanding_total_paise = 0
    snap_row = db.execute(
        "SELECT id, snapshot_date FROM tally_receivable_snapshots WHERE is_current=1 LIMIT 1"
    ).fetchone()
    if snap_row:
        snap_items = db.execute(
            "SELECT * FROM tally_receivable_items WHERE snapshot_id=? AND customer_id=?",
            (snap_row["id"], cid)
        ).fetchall()
        for it in snap_items:
            od = _calc_overdue_days(it["due_date"], snap_row["snapshot_date"])
            tally_outstanding.append({
                "ref_no": it["ref_no"],
                "invoice_date": it["invoice_date"],
                "due_date": it["due_date"],
                "pending_paise": it["pending_paise"],
                "overdue_days": od,
                "bucket": _ageing_bucket(od),
            })
            tally_outstanding_total_paise += it["pending_paise"] or 0

    industries = db.execute("SELECT * FROM industries WHERE is_active=1 ORDER BY name").fetchall()
    return render_template(
        "masters_customer_profile.html",
        customer=customer, aliases=aliases, enquiries=enquiries_list,
        confirmed_items=confirmed_items, confirmed_value=confirmed_value,
        industries=industries,
        last_enquiry=last_enquiry, last_order=last_order,
        products_purchased=products_purchased, repeat_count=repeat_count,
        reactivation=reactivation,
        tally_outstanding=tally_outstanding,
        tally_outstanding_total_paise=tally_outstanding_total_paise,
        tally_snap_date=snap_row["snapshot_date"] if snap_row else None,
    )


# ---------------------------------------------------------------------------
# Phase 4: Feedback
# ---------------------------------------------------------------------------

# On Railway, set FEEDBACK_UPLOAD_DIR to the mounted persistent volume path (e.g. /data/feedback_uploads).
# In development, defaults to feedback_uploads/ inside the app directory.
FEEDBACK_UPLOAD_DIR = os.environ.get(
    "FEEDBACK_UPLOAD_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "feedback_uploads"),
)
FEEDBACK_MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB per file
FEEDBACK_MAX_ATTACHMENTS = 3
# Maximum decoded image size (width * height pixels) to reject pathological inputs.
_FEEDBACK_MAX_PIXELS = 25_000_000  # 25 MP (e.g. 5000x5000)


def _validate_and_strip_image(data):
    """Fully validate an uploaded image using Pillow.

    1. Check magic bytes for PNG / JPEG / WebP.
    2. Open with Pillow to detect corruption and measure dimensions.
    3. Reject decompression-bomb inputs exceeding _FEEDBACK_MAX_PIXELS.
    4. Re-save (strips EXIF) and return (clean_bytes, extension).
    Returns (None, None) if the data is invalid.
    """
    from PIL import Image, UnidentifiedImageError

    # Magic-byte check first (fast rejection).
    if data[:4] == b'\x89PNG':
        expected_fmt = 'PNG'
        ext = '.png'
    elif data[:3] == b'\xff\xd8\xff':
        expected_fmt = 'JPEG'
        ext = '.jpg'
    elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        expected_fmt = 'WEBP'
        ext = '.webp'
    else:
        return None, None

    # Fully decode with Pillow to catch corruption and check dimensions.
    try:
        Image.MAX_IMAGE_PIXELS = _FEEDBACK_MAX_PIXELS  # decompression bomb guard
        buf = io.BytesIO(data)
        img = Image.open(buf)
        img.verify()  # detects truncated / corrupted files
        # Re-open after verify (verify() exhausts the stream).
        buf.seek(0)
        img = Image.open(buf)
        img.load()  # fully decode into memory
        w, h = img.size
        if w * h > _FEEDBACK_MAX_PIXELS:
            return None, None
        # Re-save without metadata (strips EXIF).
        clean = io.BytesIO()
        save_fmt = {'PNG': 'PNG', 'JPEG': 'JPEG', 'WEBP': 'WEBP'}.get(expected_fmt, 'PNG')
        img.save(clean, format=save_fmt)
        return clean.getvalue(), ext
    except (UnidentifiedImageError, Exception):
        return None, None


@app.route("/feedback")
@login_required
def feedback_list():
    db = get_db()
    user = get_current_user()
    if user["is_admin"]:
        items = db.execute(
            "SELECT f.*, u.name as user_name FROM feedback f JOIN users u ON u.id=f.submitted_by ORDER BY f.created_at DESC"
        ).fetchall()
    else:
        items = db.execute(
            "SELECT f.*, u.name as user_name FROM feedback f JOIN users u ON u.id=f.submitted_by WHERE f.submitted_by=? ORDER BY f.created_at DESC",
            (user["id"],),
        ).fetchall()
    return render_template("feedback_list.html", items=items)


@app.route("/feedback/submit", methods=["POST"])
@login_required
def feedback_submit():
    user = get_current_user()
    db = get_db()
    feedback_type = request.form.get("feedback_type", "").strip()
    description = request.form.get("description", "").strip()
    page_url = request.form.get("page_url", "").strip() or None
    record_ref = request.form.get("record_ref", "").strip() or None

    if feedback_type not in ('not_working', 'confusing', 'info_needed', 'feature_suggestion'):
        flash("Invalid feedback type.", "error")
        return redirect(url_for("feedback_list"))
    if not description:
        flash("Description is required.", "error")
        return redirect(url_for("feedback_list"))

    ts = now_str()
    cur = db.execute(
        "INSERT INTO feedback (submitted_by, feedback_type, description, page_url, record_ref, status, created_at) VALUES (?,?,?,?,?,'new',?)",
        (user["id"], feedback_type, description, page_url, record_ref, ts),
    )
    fid = cur.lastrowid

    # Handle attachments
    files = request.files.getlist("attachments")
    os.makedirs(FEEDBACK_UPLOAD_DIR, exist_ok=True)
    attachment_count = 0
    for f in files:
        if not f or not f.filename:
            continue
        if attachment_count >= FEEDBACK_MAX_ATTACHMENTS:
            flash(f"Maximum {FEEDBACK_MAX_ATTACHMENTS} attachments allowed. Extra files skipped.", "error")
            break
        data = f.read()
        if len(data) > FEEDBACK_MAX_FILE_SIZE:
            flash(f"File '{f.filename}' exceeds 5 MB limit. Skipped.", "error")
            continue
        data, ext = _validate_and_strip_image(data)
        if ext is None:
            flash(f"File '{f.filename}' is not a valid, readable PNG, JPEG, or WebP image. Skipped.", "error")
            continue
        # Safe filename
        orig_name = os.path.basename(f.filename)  # strip path components
        filename = uuid.uuid4().hex + ext
        filepath = os.path.join(FEEDBACK_UPLOAD_DIR, filename)
        with open(filepath, "wb") as fh:
            fh.write(data)
        db.execute(
            "INSERT INTO feedback_attachments (feedback_id, filename, original_filename, file_size, created_at) VALUES (?,?,?,?,?)",
            (fid, filename, orig_name, len(data), ts),
        )
        attachment_count += 1

    db.commit()
    log_audit("feedback_submit", "feedback", fid,
              new_values={"type": feedback_type, "description": description[:100]})
    flash("Feedback submitted. Thank you!", "success")
    return redirect(url_for("feedback_list"))


@app.route("/feedback/<int:fid>")
@login_required
def feedback_detail(fid):
    db = get_db()
    user = get_current_user()
    fb = db.execute(
        "SELECT f.*, u.name as user_name FROM feedback f JOIN users u ON u.id=f.submitted_by WHERE f.id=?",
        (fid,),
    ).fetchone()
    if not fb:
        flash("Feedback not found.", "error")
        return redirect(url_for("feedback_list"))
    if not user["is_admin"] and fb["submitted_by"] != user["id"]:
        flash("Access denied.", "error")
        return redirect(url_for("feedback_list"))
    attachments = db.execute(
        "SELECT * FROM feedback_attachments WHERE feedback_id=?", (fid,)
    ).fetchall()
    history = db.execute(
        "SELECT fsh.*, u.name as user_name FROM feedback_status_history fsh JOIN users u ON u.id=fsh.changed_by WHERE fsh.feedback_id=? ORDER BY fsh.changed_at DESC",
        (fid,),
    ).fetchall()
    return render_template("feedback_detail.html", fb=fb, attachments=attachments, history=history)


@app.route("/feedback/<int:fid>/status", methods=["POST"])
@login_required
@admin_required
def feedback_status_update(fid):
    db = get_db()
    user = get_current_user()
    fb = db.execute("SELECT * FROM feedback WHERE id=?", (fid,)).fetchone()
    if not fb:
        flash("Feedback not found.", "error")
        return redirect(url_for("feedback_list"))
    new_status = request.form.get("status", "").strip()
    valid = ('new', 'under_review', 'planned', 'resolved', 'not_required')
    if new_status not in valid:
        flash("Invalid status.", "error")
        return redirect(url_for("feedback_detail", fid=fid))
    notes = request.form.get("notes", "").strip() or None
    old_status = fb["status"]
    ts = now_str()
    db.execute("UPDATE feedback SET status=?, resolved_at=?, resolution_notes=? WHERE id=?",
               (new_status, ts if new_status in ('resolved', 'not_required') else fb["resolved_at"],
                notes if notes else fb["resolution_notes"], fid))
    db.execute(
        "INSERT INTO feedback_status_history (feedback_id, changed_by, old_status, new_status, notes, changed_at) VALUES (?,?,?,?,?,?)",
        (fid, user["id"], old_status, new_status, notes, ts),
    )
    db.commit()
    log_audit("feedback_status_update", "feedback", fid,
              old_values={"status": old_status}, new_values={"status": new_status})
    flash(f"Feedback status updated to {new_status}.", "success")
    return redirect(url_for("feedback_detail", fid=fid))


@app.route("/feedback/<int:fid>/attachment/<int:aid>")
@login_required
def feedback_attachment(fid, aid):
    db = get_db()
    user = get_current_user()
    fb = db.execute("SELECT * FROM feedback WHERE id=?", (fid,)).fetchone()
    if not fb:
        abort(404)
    if not user["is_admin"] and fb["submitted_by"] != user["id"]:
        abort(403)
    att = db.execute(
        "SELECT * FROM feedback_attachments WHERE id=? AND feedback_id=?", (aid, fid)
    ).fetchone()
    if not att:
        abort(404)
    filepath = os.path.join(FEEDBACK_UPLOAD_DIR, att["filename"])
    if not os.path.isfile(filepath):
        abort(404)
    return send_file(filepath, download_name=att["original_filename"])


# ---------------------------------------------------------------------------
# Phase 4: Updated Settings (add Dashboard & Reporting section)
# ---------------------------------------------------------------------------

@app.route("/settings", methods=["GET", "POST"])
@login_required
@admin_required
def settings_page():
    db = get_db()
    # Build the full set of keys the settings form should handle
    all_settings_keys = list(DEFAULT_SETTINGS.keys())

    if request.method == "POST":
        try:
            pct = float(request.form.get("advance_percent", "").strip())
            days = int(request.form.get("balance_days", "").strip())
            if not 0 <= pct <= 100 or days < 0:
                raise ValueError
        except ValueError:
            flash("Advance must be a number from 0 to 100 and balance days a whole number. Nothing was saved.", "error")
            return redirect(url_for("settings_page"))
        old_settings = get_settings()
        new_settings = {}
        for key in all_settings_keys:
            value = request.form.get(key, "").strip()
            new_settings[key] = value
            db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        db.commit()
        log_audit("settings_update", "settings", None,
                  old_values=old_settings, new_values=new_settings)
        flash("Settings updated.", "success")
        return redirect(url_for("settings_page"))
    return render_template("settings.html", settings=get_settings())


# ---------------------------------------------------------------------------
# Phase 5A: Finance — Secure Import Framework
# ---------------------------------------------------------------------------

# On Railway, set FINANCE_UPLOAD_DIR to the mounted persistent volume path.
FINANCE_UPLOAD_DIR = os.environ.get(
    "FINANCE_UPLOAD_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "finance_uploads"),
)
FINANCE_MAX_FILE_SIZE = 10 * 1024 * 1024   # 10 MB per file
FINANCE_MAX_FILES_PER_UPLOAD = 12           # up to 12 monthly files at once
FINANCE_MAX_ROWS = 50_000                   # safety cap on parsed rows per file

_OOXML_MAGIC = b"PK\x03\x04"               # ZIP/OOXML magic bytes
_EXCEL_DATE_EPOCH = date(1899, 12, 31)      # serial 1 == 1900-01-01


def _excel_serial_to_date(val):
    """Convert an Excel serial date to a Python date.

    Handles: Python date/datetime (passthrough), numeric serial, common string formats.
    Returns None if conversion fails.
    """
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    try:
        serial = float(val)
        if serial < 1:
            return None
        s = int(serial)
        if s >= 60:
            s -= 1          # skip Excel's phantom 1900-02-29
        return _EXCEL_DATE_EPOCH + timedelta(days=s)
    except (TypeError, ValueError):
        pass
    if isinstance(val, str):
        for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                return datetime.strptime(val.strip(), fmt).date()
            except ValueError:
                continue
    return None


def _amount_to_paise(val):
    """Convert a numeric or string currency amount to integer paise (×100, rounded).

    Returns 0 for None / blank / non-numeric.
    """
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return round(val * 100)
    if isinstance(val, str):
        v = val.strip().replace(",", "")
        if not v:
            return 0
        try:
            return round(float(v) * 100)
        except ValueError:
            return 0
    return 0


def _sales_financial_year(d):
    """Return the Indian FY string for a date, e.g. '2026-27'."""
    if d.month >= 4:
        return f"{d.year}-{str(d.year + 1)[2:]}"
    return f"{d.year - 1}-{str(d.year)[2:]}"


def _identity_hash_sales(financial_year, voucher_type, voucher_no, customer_name_raw, date_str):
    """SHA-256 deduplication key for a sales voucher."""
    norm_customer = _normalize_name(customer_name_raw)
    key = "|".join([
        financial_year,
        (voucher_type or "").upper().strip(),
        (voucher_no or "").strip(),
        norm_customer,
        date_str,
    ])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _file_checksum(raw_bytes):
    """SHA-256 hex digest of raw file bytes."""
    return hashlib.sha256(raw_bytes).hexdigest()


def _detect_tally_report_type(raw_bytes):
    """Detect report type from file contents.

    Checks OOXML magic bytes, then reads row 7 to identify the report title.
    Returns 'sales_register', 'bills_receivable', or None.
    """
    if raw_bytes[:4] != _OOXML_MAGIC:
        return None
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(min_row=7, max_row=7, values_only=True))
        wb.close()
        if not rows:
            return None
        for cell_val in rows[0]:
            if cell_val:
                sv = str(cell_val).strip().lower()
                if "sales register" in sv or "sales voucher" in sv:
                    return "sales_register"
                if "bills receivable" in sv or "bill receivable" in sv:
                    return "bills_receivable"
        return None
    except Exception:
        return None


def _parse_sales_register(raw_bytes):
    """Parse a Tally Sales Register OOXML workbook.

    Returns a dict:
      report_period_start, report_period_end  — ISO date strings or None
      financial_year                           — e.g. '2026-27' or None
      vouchers                                 — list of row dicts
      source_total_paise                       — footer total from file
      calc_total_paise                         — sum of parsed credit amounts
      warnings                                 — list of warning strings
    """
    import openpyxl
    result = {
        "report_period_start": None,
        "report_period_end": None,
        "financial_year": None,
        "vouchers": [],
        "source_total_paise": 0,
        "calc_total_paise": 0,
        "warnings": [],
    }
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active

        # Row 8: reporting period e.g. "1-Apr-26 to 30-Apr-26"
        rows8 = list(ws.iter_rows(min_row=8, max_row=8, values_only=True))
        if rows8:
            period_text = str(rows8[0][0] or "").strip()
            date_parts = re.findall(r'\d{1,2}[-/]\w{3}[-/]\d{2,4}', period_text)
            if len(date_parts) >= 2:
                d1 = _excel_serial_to_date(date_parts[0])
                d2 = _excel_serial_to_date(date_parts[1])
                if d1:
                    result["report_period_start"] = d1.isoformat()
                if d2:
                    result["report_period_end"] = d2.isoformat()
            elif len(date_parts) == 1:
                d1 = _excel_serial_to_date(date_parts[0])
                if d1:
                    result["report_period_start"] = d1.isoformat()

        # Data rows start at row 11 (rows 9–10 are column headings)
        # Columns: A=Date, B=Particulars, C=Vch Type, D=Vch No, E=Debit, F=Credit
        vouchers = []
        source_total_paise = 0
        calc_total_paise = 0
        source_total_found = False
        blank_run = 0
        row_count = 0

        for row in ws.iter_rows(min_row=11, values_only=True):
            if all(c is None for c in (row[:6] if len(row) >= 6 else row)):
                blank_run += 1
                if blank_run >= 3:
                    break
                continue
            blank_run = 0

            cell_a = row[0] if len(row) > 0 else None
            cell_b = row[1] if len(row) > 1 else None
            cell_c = row[2] if len(row) > 2 else None
            cell_d = row[3] if len(row) > 3 else None
            cell_e = row[4] if len(row) > 4 else None
            cell_f = row[5] if len(row) > 5 else None

            # Footer row: col A contains "Total" and col B is blank
            cell_a_str = str(cell_a or "").strip().lower()
            if "total" in cell_a_str and cell_b is None:
                total_val = cell_e or cell_f
                source_total_paise = _amount_to_paise(total_val)
                source_total_found = True
                continue

            # Skip sub-headers and blank particulars
            if not cell_b:
                continue

            voucher_date = _excel_serial_to_date(cell_a)
            if voucher_date is None:
                result["warnings"].append(
                    f"Skipped row: could not parse date '{cell_a}' (Vch No: {cell_d})"
                )
                continue

            voucher_type = str(cell_c or "").strip()
            voucher_no = str(cell_d or "").strip()
            customer_name = str(cell_b).strip()
            debit_paise = _amount_to_paise(cell_e)
            credit_paise = _amount_to_paise(cell_f)

            fy = _sales_financial_year(voucher_date)
            if result["financial_year"] is None:
                result["financial_year"] = fy

            identity_hash = _identity_hash_sales(
                fy, voucher_type, voucher_no, customer_name, voucher_date.isoformat()
            )
            calc_total_paise += credit_paise

            vouchers.append({
                "voucher_date": voucher_date.isoformat(),
                "customer_name_raw": customer_name,
                "voucher_type": voucher_type,
                "voucher_no": voucher_no,
                "debit_paise": debit_paise,
                "credit_paise": credit_paise,
                "financial_year": fy,
                "identity_hash": identity_hash,
            })
            row_count += 1
            if row_count >= FINANCE_MAX_ROWS:
                result["warnings"].append(
                    f"Row limit reached ({FINANCE_MAX_ROWS:,}). "
                    "File may be truncated — split into smaller exports."
                )
                break

        wb.close()
        result["vouchers"] = vouchers
        result["source_total_paise"] = source_total_paise
        result["calc_total_paise"] = calc_total_paise

        if result["financial_year"] is None and result["report_period_start"]:
            d = date.fromisoformat(result["report_period_start"])
            result["financial_year"] = _sales_financial_year(d)

        if not source_total_found:
            result["warnings"].append("No total row found; source total cannot be verified.")
        elif source_total_paise != calc_total_paise:
            diff = abs(source_total_paise - calc_total_paise)
            result["warnings"].append(
                f"Source total (₹{source_total_paise/100:.2f}) differs from "
                f"calculated total (₹{calc_total_paise/100:.2f}) by ₹{diff/100:.2f}."
            )

        if not vouchers:
            result["warnings"].append("No transaction rows found in file.")

    except Exception as exc:
        result["warnings"].append(f"Parse error: {exc}")

    return result


def _parse_bills_receivable(raw_bytes):
    """Parse a Tally Bills Receivable OOXML workbook.

    Returns a dict:
      snapshot_date, report_period_start, report_period_end  — ISO date strings or None
      items                                                   — list of row dicts
      source_total_paise                                      — footer total from file
      calc_total_paise                                        — sum of parsed pending amounts
      warnings                                                — list of warning strings
    """
    import openpyxl
    result = {
        "snapshot_date": None,
        "report_period_start": None,
        "report_period_end": None,
        "items": [],
        "source_total_paise": 0,
        "calc_total_paise": 0,
        "warnings": [],
    }
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active

        # Row 8: reporting period including snapshot date
        rows8 = list(ws.iter_rows(min_row=8, max_row=8, values_only=True))
        if rows8:
            period_text = str(rows8[0][0] or "").strip()
            date_parts = re.findall(r'\d{1,2}[-/]\w{3}[-/]\d{2,4}', period_text)
            if date_parts:
                d_snap = _excel_serial_to_date(date_parts[-1])
                if d_snap:
                    result["snapshot_date"] = d_snap.isoformat()
            if len(date_parts) >= 2:
                d1 = _excel_serial_to_date(date_parts[0])
                if d1:
                    result["report_period_start"] = d1.isoformat()
                result["report_period_end"] = result["snapshot_date"]

        # Data rows start at row 12 (rows 9=Pending Bills label, 10–11 are headings)
        # Columns: A=Date, B=Ref No, C=Party Name, D=Pending Amount, E=Due on, F=Overdue days
        items = []
        source_total_paise = 0
        calc_total_paise = 0
        source_total_found = False
        blank_run = 0
        row_count = 0

        for row in ws.iter_rows(min_row=12, values_only=True):
            if all(c is None for c in (row[:6] if len(row) >= 6 else row)):
                blank_run += 1
                if blank_run >= 3:
                    break
                continue
            blank_run = 0

            cell_a = row[0] if len(row) > 0 else None
            cell_b = row[1] if len(row) > 1 else None
            cell_c = row[2] if len(row) > 2 else None
            cell_d = row[3] if len(row) > 3 else None
            cell_e = row[4] if len(row) > 4 else None
            cell_f = row[5] if len(row) > 5 else None

            # Footer: col C or A contains "Total" and col D has the total
            cell_a_str = str(cell_a or "").strip().lower()
            cell_c_str = str(cell_c or "").strip().lower()
            if ("total" in cell_a_str or "total" in cell_c_str) and cell_d is not None:
                source_total_paise = _amount_to_paise(cell_d)
                source_total_found = True
                continue

            if not cell_c:
                continue

            invoice_date = _excel_serial_to_date(cell_a)
            if invoice_date is None:
                result["warnings"].append(
                    f"Skipped row: could not parse invoice date '{cell_a}' (Ref: {cell_b})"
                )
                continue

            ref_no = str(cell_b or "").strip()
            customer_name = str(cell_c).strip()
            pending_paise = _amount_to_paise(cell_d)
            due_date = _excel_serial_to_date(cell_e)

            overdue_days = None
            if cell_f is not None:
                try:
                    od = int(float(str(cell_f).strip()))
                    overdue_days = max(od, 0)
                except (ValueError, TypeError):
                    overdue_days = 0

            fy = _sales_financial_year(invoice_date)
            calc_total_paise += pending_paise

            items.append({
                "invoice_date": invoice_date.isoformat(),
                "ref_no": ref_no,
                "customer_name_raw": customer_name,
                "pending_paise": pending_paise,
                "due_date": due_date.isoformat() if due_date else None,
                "overdue_days": overdue_days,
                "financial_year": fy,
            })
            row_count += 1
            if row_count >= FINANCE_MAX_ROWS:
                result["warnings"].append(
                    f"Row limit reached ({FINANCE_MAX_ROWS:,}). "
                    "File may be truncated — split into smaller exports."
                )
                break

        wb.close()
        result["items"] = items
        result["source_total_paise"] = source_total_paise
        result["calc_total_paise"] = calc_total_paise

        if not source_total_found:
            result["warnings"].append("No total row found; source total cannot be verified.")
        elif source_total_paise != calc_total_paise:
            diff = abs(source_total_paise - calc_total_paise)
            result["warnings"].append(
                f"Source total (₹{source_total_paise/100:.2f}) differs from "
                f"calculated total (₹{calc_total_paise/100:.2f}) by ₹{diff/100:.2f}."
            )

        if not items:
            result["warnings"].append("No pending bills found in file.")

    except Exception as exc:
        result["warnings"].append(f"Parse error: {exc}")

    return result


def _match_tally_customer(tally_name, db):
    """Find the best matching app customer for a Tally name string.

    Returns (customer_id, confidence) where confidence is one of:
    'exact', 'alias', 'fuzzy', 'none'.
    """
    if not tally_name:
        return None, "none"
    norm = _normalize_name(tally_name)
    # 1. Exact match on company_name
    row = db.execute(
        "SELECT id FROM customers WHERE lower(trim(company_name)) = ? AND is_active = 1",
        (norm,)
    ).fetchone()
    if row:
        return row["id"], "exact"
    # 2. Alias match
    row = db.execute(
        """SELECT c.id FROM customers c
           JOIN customer_aliases ca ON ca.customer_id = c.id
           WHERE lower(trim(ca.alias)) = ? AND c.is_active = 1""",
        (norm,)
    ).fetchone()
    if row:
        return row["id"], "alias"
    # 3. Fuzzy (difflib, threshold ≥ 0.80)
    customers = db.execute(
        "SELECT id, company_name FROM customers WHERE is_active = 1"
    ).fetchall()
    best_ratio = 0.0
    best_id = None
    for c in customers:
        ratio = difflib.SequenceMatcher(None, norm, _normalize_name(c["company_name"])).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_id = c["id"]
    if best_ratio >= 0.80:
        return best_id, "fuzzy"
    return None, "none"


def _run_tally_customer_matching(batch_id, report_type, db):
    """Fill customer_id / match_confidence for all rows in a pending batch.

    Exact and alias matches are applied directly (customer_id set on the row).
    Fuzzy matches are recorded in tally_customer_match_suggestions only;
    the row's customer_id is left NULL so uncertain matches never affect totals.
    """
    ts = now_str()
    if report_type == "sales_register":
        rows = db.execute(
            "SELECT id, customer_name_raw FROM tally_sales_vouchers "
            "WHERE batch_id=? AND customer_id IS NULL",
            (batch_id,)
        ).fetchall()
        for row in rows:
            cid, conf = _match_tally_customer(row["customer_name_raw"], db)
            if conf == "fuzzy":
                # Record suggestion; leave customer_id NULL
                db.execute(
                    """INSERT OR IGNORE INTO tally_customer_match_suggestions
                       (tally_name_raw, tally_name_normalized, suggested_customer_id,
                        confidence, similarity_score, status, created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (row["customer_name_raw"],
                     _normalize_name(row["customer_name_raw"]), cid,
                     "fuzzy", 0.80, "pending", ts)
                )
                db.execute(
                    "UPDATE tally_sales_vouchers SET match_confidence='fuzzy' WHERE id=?",
                    (row["id"],)
                )
            else:
                db.execute(
                    "UPDATE tally_sales_vouchers SET customer_id=?, match_confidence=? WHERE id=?",
                    (cid, conf, row["id"])
                )
    else:
        snap = db.execute(
            "SELECT id FROM tally_receivable_snapshots WHERE batch_id=?", (batch_id,)
        ).fetchone()
        if snap:
            rows = db.execute(
                "SELECT id, customer_name_raw FROM tally_receivable_items "
                "WHERE snapshot_id=? AND customer_id IS NULL",
                (snap["id"],)
            ).fetchall()
            for row in rows:
                cid, conf = _match_tally_customer(row["customer_name_raw"], db)
                if conf == "fuzzy":
                    db.execute(
                        """INSERT OR IGNORE INTO tally_customer_match_suggestions
                           (tally_name_raw, tally_name_normalized, suggested_customer_id,
                            confidence, similarity_score, status, created_at)
                           VALUES (?,?,?,?,?,?,?)""",
                        (row["customer_name_raw"],
                         _normalize_name(row["customer_name_raw"]), cid,
                         "fuzzy", 0.80, "pending", ts)
                    )
                    db.execute(
                        "UPDATE tally_receivable_items SET match_confidence='fuzzy' WHERE id=?",
                        (row["id"],)
                    )
                else:
                    db.execute(
                        "UPDATE tally_receivable_items "
                        "SET customer_id=?, match_confidence=? WHERE id=?",
                        (cid, conf, row["id"])
                    )
    db.commit()


def _check_sales_duplicate_vouchers(batch_id, db):
    """Mark duplicate vouchers against previously approved batches and within-batch duplicates."""
    batch_vouchers = db.execute(
        "SELECT id, identity_hash FROM tally_sales_vouchers WHERE batch_id=?",
        (batch_id,)
    ).fetchall()

    # Check against approved batches
    for v in batch_vouchers:
        existing = db.execute(
            """SELECT tsv.id FROM tally_sales_vouchers tsv
               JOIN tally_import_batches tib ON tib.id = tsv.batch_id
               WHERE tsv.identity_hash = ? AND tib.status = 'approved'
               AND tsv.batch_id != ?
               LIMIT 1""",
            (v["identity_hash"], batch_id)
        ).fetchone()
        if existing:
            db.execute(
                "UPDATE tally_sales_vouchers "
                "SET is_duplicate=1, duplicate_of_id=? WHERE id=?",
                (existing["id"], v["id"])
            )

    # Within-batch deduplication
    seen = {}
    for v in batch_vouchers:
        h = v["identity_hash"]
        if h in seen:
            db.execute(
                "UPDATE tally_sales_vouchers "
                "SET is_duplicate=1, duplicate_of_id=? WHERE id=?",
                (seen[h], v["id"])
            )
        else:
            seen[h] = v["id"]

    db.commit()

    dup_count = db.execute(
        "SELECT COUNT(*) FROM tally_sales_vouchers WHERE batch_id=? AND is_duplicate=1",
        (batch_id,)
    ).fetchone()[0]

    if dup_count > 0:
        batch = db.execute(
            "SELECT validation_warnings FROM tally_import_batches WHERE id=?", (batch_id,)
        ).fetchone()
        warnings = json.loads(batch["validation_warnings"] or "[]")
        warnings.append(
            f"{dup_count} voucher(s) are duplicates of previously approved records."
        )
        db.execute(
            "UPDATE tally_import_batches SET validation_warnings=? WHERE id=?",
            (json.dumps(warnings), batch_id)
        )
        db.commit()


# ---------------------------------------------------------------------------
# Phase 5A/5B: Finance helper functions
# ---------------------------------------------------------------------------

def _fmt_paise(paise):
    """Return integer paise as a rupee string with Indian grouping (no paise shown)."""
    if paise is None:
        return "0"
    rupees = int(paise) // 100
    sign = "-" if rupees < 0 else ""
    r = abs(rupees)
    s = str(r)
    if len(s) <= 3:
        return sign + s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return sign + ",".join(parts) + "," + tail


def _calc_overdue_days(due_date_str, snapshot_date_str):
    """Return max(0, snapshot_date - due_date) in days. Returns 0 on bad input."""
    try:
        due = date.fromisoformat(str(due_date_str)[:10])
        snap = date.fromisoformat(str(snapshot_date_str)[:10])
        return max(0, (snap - due).days)
    except (TypeError, ValueError):
        return 0


def _ageing_bucket(overdue_days):
    """Return a bucket label for display in the outstanding report."""
    if overdue_days is None or overdue_days <= 0:
        return "Not due"
    if overdue_days <= 30:
        return "1–30 days"
    if overdue_days <= 60:
        return "31–60 days"
    if overdue_days <= 90:
        return "61–90 days"
    return "90+ days"


def _sanitise_xlsx_cell(val):
    """Prevent formula injection in XLSX exports.

    Strings starting with =, +, -, or @ are prefixed with a single quote
    so Excel treats them as literal text. Numeric types pass through unchanged.
    """
    if isinstance(val, (int, float)):
        return val
    s = str(val) if val is not None else ""
    if s and s[0] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _tally_monthly_summary(db, months=6):
    """Return approved sales totals grouped by calendar month, latest first.

    Result: list of dicts with keys month (YYYY-MM), total_paise, voucher_count.
    Only approved, non-duplicate vouchers counted.
    """
    rows = db.execute(
        """SELECT substr(tsv.voucher_date, 1, 7) AS month,
                  SUM(tsv.credit_paise) AS total_paise,
                  COUNT(*) AS voucher_count
           FROM tally_sales_vouchers tsv
           JOIN tally_import_batches tib ON tib.id = tsv.batch_id
           WHERE tib.status = 'approved' AND tsv.is_duplicate = 0
           GROUP BY month
           ORDER BY month DESC
           LIMIT ?""",
        (months,)
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Phase 5C helpers
# ---------------------------------------------------------------------------

def _indian_fy(d):
    """Return Indian financial year string (e.g. '2026-27') for a date."""
    if d.month >= 4:
        return f"{d.year}-{str(d.year + 1)[-2:]}"
    return f"{d.year - 1}-{str(d.year)[-2:]}"


def _commission_quarter(d):
    """Return Indian FY quarter label (Q1-Q4) for a date.
    Q1=Apr-Jun, Q2=Jul-Sep, Q3=Oct-Dec, Q4=Jan-Mar.
    """
    m = d.month
    if m in (4, 5, 6):
        return "Q1"
    elif m in (7, 8, 9):
        return "Q2"
    elif m in (10, 11, 12):
        return "Q3"
    return "Q4"


def _resolve_commission_rate(db, salesperson_id, customer_id, payment_date_str):
    """Return the best commission rate for a salesperson/customer/date combination.

    Priority: customer-specific rate with matching effective dates > salesperson default.
    Returns dict with keys: rate_id (or None), commission_pct, basis.
    """
    try:
        pd = date.fromisoformat(payment_date_str)
    except (ValueError, TypeError):
        pd = None

    if pd and customer_id:
        row = db.execute(
            """SELECT id, commission_pct FROM salesperson_commission_rates
               WHERE salesperson_id = ?
                 AND customer_id = ?
                 AND effective_from <= ?
                 AND (effective_to IS NULL OR effective_to >= ?)
               ORDER BY effective_from DESC LIMIT 1""",
            (salesperson_id, customer_id, payment_date_str, payment_date_str)
        ).fetchone()
        if row:
            return {"rate_id": row["id"], "commission_pct": row["commission_pct"],
                    "basis": "rate_lookup"}

    sp = db.execute(
        "SELECT default_commission_pct FROM salespersons WHERE id=?",
        (salesperson_id,)
    ).fetchone()
    if sp and sp["default_commission_pct"] is not None:
        return {"rate_id": None, "commission_pct": sp["default_commission_pct"],
                "basis": "rate_lookup"}

    return {"rate_id": None, "commission_pct": None, "basis": "manual"}


def _commission_amount_paise(eligible_paise, commission_pct):
    """Calculate commission in paise with standard rounding (round half-up)."""
    if eligible_paise is None or commission_pct is None:
        return 0, "no rate"
    raw = eligible_paise * commission_pct / 100.0
    result = int(raw + 0.5)   # round half-up
    note = f"{commission_pct}% of ₹{eligible_paise/100:.2f} = ₹{raw/100:.4f} → ₹{result/100:.2f} (rounded)"
    return result, note


# ---------------------------------------------------------------------------
# Phase 5A/5B: Finance Routes
# ---------------------------------------------------------------------------

@app.route("/finance")
@login_required
def finance_hub():
    db = get_db()
    settings = get_settings()

    # Pending batch count (action needed)
    pending_batches = db.execute(
        "SELECT COUNT(*) FROM tally_import_batches WHERE status='pending'"
    ).fetchone()[0]

    # Current receivables snapshot
    latest_receivable = db.execute(
        """SELECT trs.snapshot_date,
                  trs.source_total_paise,
                  COUNT(tri.id) AS item_count,
                  SUM(CASE WHEN tri.due_date IS NOT NULL
                           AND trs.snapshot_date > tri.due_date THEN tri.pending_paise ELSE 0 END
                  ) AS overdue_paise
           FROM tally_receivable_snapshots trs
           LEFT JOIN tally_receivable_items tri ON tri.snapshot_id = trs.id
           WHERE trs.is_current = 1
           GROUP BY trs.id
           LIMIT 1"""
    ).fetchone()

    # Monthly sales totals (last 6 months)
    monthly = _tally_monthly_summary(db, months=6)

    # This month's Tally invoiced total
    today = today_ist()
    this_month = today.strftime("%Y-%m")
    tally_this_month = sum(
        m["total_paise"] for m in monthly if m["month"] == this_month
    )
    tally_target = int(_to_float(settings.get("tally_monthly_target", "0"), 0)) * 100

    # Outstanding age buckets from current snapshot
    bucket_totals = {"Not due": 0, "1–30 days": 0, "31–60 days": 0,
                     "61–90 days": 0, "90+ days": 0}
    if latest_receivable and latest_receivable["snapshot_date"]:
        snap_date = latest_receivable["snapshot_date"]
        items = db.execute(
            """SELECT tri.pending_paise, tri.due_date
               FROM tally_receivable_items tri
               JOIN tally_receivable_snapshots trs ON trs.id = tri.snapshot_id
               WHERE trs.is_current = 1"""
        ).fetchall()
        for it in items:
            od = _calc_overdue_days(it["due_date"], snap_date)
            bkt = _ageing_bucket(od)
            bucket_totals[bkt] = bucket_totals.get(bkt, 0) + (it["pending_paise"] or 0)

    # Pending fuzzy matches needing review
    pending_fuzzy = db.execute(
        "SELECT COUNT(*) FROM tally_customer_match_suggestions WHERE status='pending'"
    ).fetchone()[0]

    # Pending invoice reconciliation (vouchers in approved batches with no match)
    pending_invoice_matches = db.execute(
        """SELECT COUNT(*) FROM tally_sales_vouchers tsv
           JOIN tally_import_batches tib ON tib.id = tsv.batch_id
           WHERE tib.status = 'approved' AND tsv.is_duplicate = 0
             AND NOT EXISTS (
                 SELECT 1 FROM tally_invoice_matches tim WHERE tim.voucher_id = tsv.id
             )"""
    ).fetchone()[0]

    return render_template(
        "finance_hub.html",
        pending_batches=pending_batches,
        latest_receivable=latest_receivable,
        monthly=monthly,
        tally_this_month=tally_this_month,
        tally_target=tally_target,
        bucket_totals=bucket_totals,
        pending_fuzzy=pending_fuzzy,
        pending_invoice_matches=pending_invoice_matches,
    )


@app.route("/finance/import", methods=["GET", "POST"])
@login_required
@admin_required
def finance_import():
    if request.method == "GET":
        return render_template("finance_import.html")

    # POST — CSRF is validated globally by before_request hook
    files = request.files.getlist("files")
    if not files or all(f.filename == "" for f in files):
        flash("No files selected.", "error")
        return redirect(url_for("finance_import"))

    if len(files) > FINANCE_MAX_FILES_PER_UPLOAD:
        flash(f"Too many files. Maximum {FINANCE_MAX_FILES_PER_UPLOAD} per upload.", "error")
        return redirect(url_for("finance_import"))

    db = get_db()
    user = get_current_user()
    created_batch_ids = []
    errors = []

    os.makedirs(FINANCE_UPLOAD_DIR, exist_ok=True)

    for f in files:
        if not f.filename:
            continue

        raw_bytes = f.read(FINANCE_MAX_FILE_SIZE + 1)
        if len(raw_bytes) > FINANCE_MAX_FILE_SIZE:
            errors.append(f"{f.filename}: file exceeds 10 MB limit.")
            continue

        if len(raw_bytes) < 4 or raw_bytes[:4] != _OOXML_MAGIC:
            errors.append(f"{f.filename}: not a valid Excel OOXML (.xlsx) file.")
            continue

        report_type = _detect_tally_report_type(raw_bytes)
        if report_type is None:
            errors.append(
                f"{f.filename}: could not identify as Sales Register or Bills Receivable."
            )
            continue

        checksum = _file_checksum(raw_bytes)
        existing = db.execute(
            "SELECT id FROM tally_import_batches WHERE file_checksum=?", (checksum,)
        ).fetchone()
        if existing:
            errors.append(
                f"{f.filename}: this file was already imported (batch #{existing['id']})."
            )
            continue

        # Store privately with UUID filename
        stored_name = f"finance_{uuid.uuid4().hex}.xlsx"
        stored_path = os.path.join(FINANCE_UPLOAD_DIR, stored_name)
        with open(stored_path, "wb") as fp:
            fp.write(raw_bytes)

        # Parse
        if report_type == "sales_register":
            parsed = _parse_sales_register(raw_bytes)
            period_start = parsed["report_period_start"]
            period_end = parsed["report_period_end"]
            snapshot_date = None
            financial_year = parsed["financial_year"]
            source_total = parsed["source_total_paise"]
            calc_total = parsed["calc_total_paise"]
            row_count = len(parsed["vouchers"])
            warnings = parsed["warnings"]
        else:
            parsed = _parse_bills_receivable(raw_bytes)
            period_start = parsed["report_period_start"]
            period_end = parsed["report_period_end"]
            snapshot_date = parsed["snapshot_date"]
            financial_year = None
            source_total = parsed["source_total_paise"]
            calc_total = parsed["calc_total_paise"]
            row_count = len(parsed["items"])
            warnings = parsed["warnings"]

        ts = now_str()
        cur = db.execute(
            """INSERT INTO tally_import_batches
               (report_type, source_filename, stored_filename, file_checksum,
                report_period_start, report_period_end, snapshot_date, financial_year,
                source_total_paise, calc_total_paise, row_count,
                status, validation_warnings, submitted_by, submitted_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                report_type, f.filename, stored_name, checksum,
                period_start, period_end, snapshot_date, financial_year,
                source_total, calc_total, row_count,
                "pending", json.dumps(warnings), user["id"], ts,
            ),
        )
        batch_id = cur.lastrowid

        if report_type == "sales_register":
            for v in parsed["vouchers"]:
                db.execute(
                    """INSERT INTO tally_sales_vouchers
                       (batch_id, voucher_date, customer_name_raw, voucher_type,
                        voucher_no, debit_paise, credit_paise, financial_year,
                        identity_hash, is_duplicate, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                    (
                        batch_id,
                        v["voucher_date"], v["customer_name_raw"],
                        v["voucher_type"], v["voucher_no"],
                        v["debit_paise"], v["credit_paise"],
                        v["financial_year"], v["identity_hash"],
                        ts,
                    ),
                )
        else:
            cur2 = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, report_period_start, report_period_end,
                    source_total_paise, calc_total_paise, is_current, created_at)
                   VALUES (?,?,?,?,?,?,0,?)""",
                (batch_id, snapshot_date, period_start, period_end,
                 source_total, calc_total, ts),
            )
            snap_id = cur2.lastrowid
            for item in parsed["items"]:
                db.execute(
                    """INSERT INTO tally_receivable_items
                       (snapshot_id, invoice_date, ref_no, customer_name_raw,
                        pending_paise, due_date, overdue_days, financial_year,
                        created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        snap_id,
                        item["invoice_date"], item["ref_no"],
                        item["customer_name_raw"], item["pending_paise"],
                        item["due_date"], item["overdue_days"],
                        item["financial_year"], ts,
                    ),
                )

        db.execute(
            """INSERT INTO tally_import_audit
               (batch_id, action, actor_id, details, created_at)
               VALUES (?,?,?,?,?)""",
            (batch_id, "submitted", user["id"],
             json.dumps({"filename": f.filename, "rows": row_count}), ts),
        )
        db.commit()

        # Customer matching and duplicate detection (after commit)
        _run_tally_customer_matching(batch_id, report_type, db)
        if report_type == "sales_register":
            _check_sales_duplicate_vouchers(batch_id, db)

        created_batch_ids.append(batch_id)

    for err in errors:
        flash(err, "error")

    if not created_batch_ids:
        return redirect(url_for("finance_import"))

    if len(created_batch_ids) == 1:
        flash("File imported. Review the preview below and approve before data is applied.", "success")
        return redirect(url_for("finance_batch_preview", bid=created_batch_ids[0]))

    flash(
        f"{len(created_batch_ids)} files imported. Review each batch before approving.",
        "success",
    )
    return redirect(url_for("finance_batches_list"))


@app.route("/finance/import/<int:bid>")
@login_required
@admin_required
def finance_batch_preview(bid):
    db = get_db()
    batch = db.execute("SELECT * FROM tally_import_batches WHERE id=?", (bid,)).fetchone()
    if not batch:
        abort(404)

    warnings = json.loads(batch["validation_warnings"] or "[]")
    vouchers = []
    snapshot = None
    items = []
    dup_count = 0
    unmatched_count = 0

    if batch["report_type"] == "sales_register":
        vouchers = db.execute(
            """SELECT tsv.*, c.company_name AS matched_customer_name
               FROM tally_sales_vouchers tsv
               LEFT JOIN customers c ON c.id = tsv.customer_id
               WHERE tsv.batch_id = ?
               ORDER BY tsv.voucher_date, tsv.voucher_no
               LIMIT 50""",
            (bid,)
        ).fetchall()
        dup_count = db.execute(
            "SELECT COUNT(*) FROM tally_sales_vouchers WHERE batch_id=? AND is_duplicate=1",
            (bid,)
        ).fetchone()[0]
        unmatched_count = db.execute(
            "SELECT COUNT(DISTINCT customer_name_raw) "
            "FROM tally_sales_vouchers WHERE batch_id=? AND customer_id IS NULL",
            (bid,)
        ).fetchone()[0]
    else:
        snapshot = db.execute(
            "SELECT * FROM tally_receivable_snapshots WHERE batch_id=?", (bid,)
        ).fetchone()
        if snapshot:
            items = db.execute(
                """SELECT tri.*, c.company_name AS matched_customer_name
                   FROM tally_receivable_items tri
                   LEFT JOIN customers c ON c.id = tri.customer_id
                   WHERE tri.snapshot_id = ?
                   ORDER BY tri.invoice_date
                   LIMIT 50""",
                (snapshot["id"],)
            ).fetchall()
        unmatched_count = db.execute(
            """SELECT COUNT(DISTINCT tri.customer_name_raw)
               FROM tally_receivable_items tri
               JOIN tally_receivable_snapshots trs ON trs.id = tri.snapshot_id
               WHERE trs.batch_id = ? AND tri.customer_id IS NULL""",
            (bid,)
        ).fetchone()[0]

    audit_log = db.execute(
        """SELECT tia.*, u.name AS actor_name
           FROM tally_import_audit tia
           LEFT JOIN users u ON u.id = tia.actor_id
           WHERE tia.batch_id = ?
           ORDER BY tia.created_at DESC
           LIMIT 10""",
        (bid,)
    ).fetchall()

    return render_template(
        "finance_batch_preview.html",
        batch=batch,
        warnings=warnings,
        vouchers=vouchers,
        snapshot=snapshot,
        items=items,
        dup_count=dup_count,
        unmatched_count=unmatched_count,
        audit_log=audit_log,
    )


@app.route("/finance/import/<int:bid>/approve", methods=["POST"])
@login_required
@admin_required
def finance_batch_approve(bid):
    db = get_db()
    batch = db.execute("SELECT * FROM tally_import_batches WHERE id=?", (bid,)).fetchone()
    if not batch:
        abort(404)
    if batch["status"] != "pending":
        flash("This batch is not in pending status.", "error")
        return redirect(url_for("finance_batch_preview", bid=bid))

    user = get_current_user()
    ts = now_str()

    try:
        db.execute(
            """UPDATE tally_import_batches
               SET status='approved', approved_by=?, approved_at=?
               WHERE id=?""",
            (user["id"], ts, bid),
        )

        # Bills receivable: determine current snapshot by latest snapshot_date
        # among all approved snapshots, not by approval order.
        if batch["report_type"] == "bills_receivable":
            snap = db.execute(
                "SELECT id, snapshot_date FROM tally_receivable_snapshots WHERE batch_id=?",
                (bid,)
            ).fetchone()
            if snap:
                # Conflict check: another approved batch already has this snapshot_date
                conflict = db.execute(
                    """SELECT tib.id FROM tally_receivable_snapshots trs
                       JOIN tally_import_batches tib ON tib.id = trs.batch_id
                       WHERE trs.snapshot_date = ? AND tib.status = 'approved' AND tib.id != ?""",
                    (snap["snapshot_date"], bid)
                ).fetchone()
                if conflict:
                    db.rollback()
                    flash(
                        f"Another approved batch (#{conflict['id']}) already covers "
                        f"snapshot date {snap['snapshot_date']}. "
                        "Reject the duplicate before approving this one.",
                        "error",
                    )
                    return redirect(url_for("finance_batch_preview", bid=bid))

                # Unset all current; then set current on the snapshot with the
                # latest snapshot_date among all approved snapshots including this one.
                db.execute("UPDATE tally_receivable_snapshots SET is_current=0")
                latest = db.execute(
                    """SELECT trs.id FROM tally_receivable_snapshots trs
                       JOIN tally_import_batches tib ON tib.id = trs.batch_id
                       WHERE tib.status = 'approved' OR tib.id = ?
                       ORDER BY trs.snapshot_date DESC
                       LIMIT 1""",
                    (bid,)
                ).fetchone()
                if latest:
                    db.execute(
                        "UPDATE tally_receivable_snapshots SET is_current=1 WHERE id=?",
                        (latest["id"],)
                    )

        db.execute(
            """INSERT INTO tally_import_audit
               (batch_id, action, actor_id, details, created_at)
               VALUES (?,?,?,?,?)""",
            (bid, "approved", user["id"],
             json.dumps({"rows": batch["row_count"]}), ts),
        )
        log_audit(
            "tally_import_approve", "tally_import_batches", bid,
            old_values={"status": "pending"},
            new_values={"status": "approved"},
        )
        db.commit()
        flash("Import batch approved. Data is now part of the finance records.", "success")
    except Exception as exc:
        db.rollback()
        flash(f"Approval failed: {exc}", "error")

    return redirect(url_for("finance_batch_preview", bid=bid))


@app.route("/finance/import/<int:bid>/reject", methods=["POST"])
@login_required
@admin_required
def finance_batch_reject(bid):
    db = get_db()
    batch = db.execute("SELECT * FROM tally_import_batches WHERE id=?", (bid,)).fetchone()
    if not batch:
        abort(404)
    if batch["status"] != "pending":
        flash("This batch is not in pending status.", "error")
        return redirect(url_for("finance_batch_preview", bid=bid))

    reason = request.form.get("rejection_reason", "").strip() or "No reason given."
    user = get_current_user()
    ts = now_str()

    db.execute(
        """UPDATE tally_import_batches
           SET status='rejected', rejection_reason=?, approved_by=?, approved_at=?
           WHERE id=?""",
        (reason, user["id"], ts, bid),
    )
    db.execute(
        """INSERT INTO tally_import_audit
           (batch_id, action, actor_id, details, created_at)
           VALUES (?,?,?,?,?)""",
        (bid, "rejected", user["id"], json.dumps({"reason": reason}), ts),
    )
    db.commit()
    log_audit(
        "tally_import_reject", "tally_import_batches", bid,
        old_values={"status": "pending"},
        new_values={"status": "rejected", "reason": reason},
    )
    flash("Import batch rejected.", "success")
    return redirect(url_for("finance_batches_list"))


@app.route("/finance/batches")
@login_required
def finance_batches_list():
    db = get_db()
    batches = db.execute(
        """SELECT tib.*,
                  u.name AS submitted_by_name,
                  au.name AS approved_by_name
           FROM tally_import_batches tib
           LEFT JOIN users u  ON u.id  = tib.submitted_by
           LEFT JOIN users au ON au.id = tib.approved_by
           ORDER BY tib.submitted_at DESC"""
    ).fetchall()
    return render_template("finance_batches.html", batches=batches)


# ---------------------------------------------------------------------------
# Phase 5B: Outstanding Payments
# ---------------------------------------------------------------------------

@app.route("/finance/outstanding")
@login_required
def finance_outstanding():
    db = get_db()

    snapshot = db.execute(
        """SELECT trs.*, tib.submitted_at, tib.approved_at
           FROM tally_receivable_snapshots trs
           JOIN tally_import_batches tib ON tib.id = trs.batch_id
           WHERE trs.is_current = 1 LIMIT 1"""
    ).fetchone()

    items = []
    bucket_totals = {"Not due": 0, "1–30 days": 0, "31–60 days": 0,
                     "61–90 days": 0, "90+ days": 0}
    grand_total_paise = 0

    if snapshot:
        snap_date = snapshot["snapshot_date"]
        raw_items = db.execute(
            """SELECT tri.*, c.company_name AS matched_company
               FROM tally_receivable_items tri
               LEFT JOIN customers c ON c.id = tri.customer_id
               WHERE tri.snapshot_id = ?
               ORDER BY tri.due_date ASC NULLS LAST, tri.pending_paise DESC""",
            (snapshot["id"],)
        ).fetchall()

        for it in raw_items:
            od = _calc_overdue_days(it["due_date"], snap_date)
            bkt = _ageing_bucket(od)
            bucket_totals[bkt] = bucket_totals.get(bkt, 0) + (it["pending_paise"] or 0)
            grand_total_paise += it["pending_paise"] or 0
            items.append({
                "id": it["id"],
                "customer_name_raw": it["customer_name_raw"],
                "matched_company": it["matched_company"],
                "ref_no": it["ref_no"],
                "invoice_date": it["invoice_date"],
                "due_date": it["due_date"],
                "pending_paise": it["pending_paise"],
                "overdue_days": od,
                "bucket": bkt,
            })

    bucket_order = ["Not due", "1–30 days", "31–60 days", "61–90 days", "90+ days"]

    return render_template(
        "finance_outstanding.html",
        snapshot=snapshot,
        items=items,
        bucket_totals=bucket_totals,
        bucket_order=bucket_order,
        grand_total_paise=grand_total_paise,
    )


@app.route("/finance/outstanding/download", methods=["POST"])
@login_required
def finance_outstanding_download():
    """Generate and serve an XLSX file of the current outstanding report.

    Supports filters: customer_id (one or multiple), overdue_only flag.
    Includes per-customer subtotals and grand total.
    """
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    db = get_db()

    snapshot = db.execute(
        "SELECT * FROM tally_receivable_snapshots WHERE is_current=1 LIMIT 1"
    ).fetchone()
    if not snapshot:
        flash("No current receivables snapshot available.", "error")
        return redirect(url_for("finance_outstanding"))

    snap_date = snapshot["snapshot_date"]

    # Filters from form
    customer_ids = request.form.getlist("customer_id")
    overdue_only = request.form.get("overdue_only") == "1"

    query = """SELECT tri.*, c.company_name AS matched_company
               FROM tally_receivable_items tri
               LEFT JOIN customers c ON c.id = tri.customer_id
               WHERE tri.snapshot_id = ?"""
    params = [snapshot["id"]]

    if customer_ids:
        try:
            cids = [int(x) for x in customer_ids if x.strip()]
            if cids:
                placeholders = ",".join("?" * len(cids))
                query += f" AND tri.customer_id IN ({placeholders})"
                params.extend(cids)
        except ValueError:
            pass

    query += " ORDER BY COALESCE(c.company_name, tri.customer_name_raw), tri.due_date ASC"
    raw_items = db.execute(query, params).fetchall()

    # Build rows; apply overdue_only filter after calculating overdue days
    rows_to_write = []
    for it in raw_items:
        od = _calc_overdue_days(it["due_date"], snap_date)
        if overdue_only and od == 0:
            continue
        bkt = _ageing_bucket(od)
        rows_to_write.append({
            "customer_name_raw": it["customer_name_raw"],
            "matched_company": it["matched_company"] or "",
            "ref_no": it["ref_no"],
            "invoice_date": it["invoice_date"] or "",
            "due_date": it["due_date"] or "",
            "pending_paise": it["pending_paise"] or 0,
            "overdue_days": od,
            "bucket": bkt,
        })

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Outstanding"

    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="DDEEFF")
    subtotal_font = Font(bold=True, italic=True)
    total_font = Font(bold=True)
    headers = [
        "Customer (Tally)", "Matched Customer", "Ref No",
        "Invoice Date", "Due Date", "Pending (₹)",
        "Overdue Days", "Bucket",
    ]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    grand_total = 0
    current_customer = None
    subtotal = 0

    for row in rows_to_write:
        cust_key = row["matched_company"] or row["customer_name_raw"]
        if current_customer is None:
            current_customer = cust_key
        if cust_key != current_customer:
            # Emit subtotal row for previous customer
            ws.append(["", "", "", "", f"Subtotal: {current_customer}",
                        subtotal // 100, "", ""])
            last_row = ws[ws.max_row]
            for cell in last_row:
                cell.font = subtotal_font
            subtotal = 0
            current_customer = cust_key

        rupees = row["pending_paise"] // 100
        ws.append([
            _sanitise_xlsx_cell(row["customer_name_raw"]),
            _sanitise_xlsx_cell(row["matched_company"]),
            _sanitise_xlsx_cell(row["ref_no"]),
            _sanitise_xlsx_cell(row["invoice_date"]),
            _sanitise_xlsx_cell(row["due_date"]),
            rupees,
            row["overdue_days"],
            _sanitise_xlsx_cell(row["bucket"]),
        ])
        subtotal += row["pending_paise"]
        grand_total += row["pending_paise"]

    # Emit last customer subtotal
    if current_customer and rows_to_write:
        ws.append(["", "", "", "", f"Subtotal: {current_customer}",
                    subtotal // 100, "", ""])
        for cell in ws[ws.max_row]:
            cell.font = subtotal_font

    # Grand total row
    ws.append(["", "", "", "", "GRAND TOTAL", grand_total // 100, "", ""])
    for cell in ws[ws.max_row]:
        cell.font = total_font

    # Auto-width (best-effort)
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 40)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    suffix = "_overdue" if overdue_only else ""
    filename = f"outstanding_{snap_date}{suffix}.xlsx"
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Phase 5B: Customer Reconciliation
# ---------------------------------------------------------------------------

@app.route("/finance/reconcile/customers")
@login_required
def finance_reconcile_customers():
    db = get_db()
    suggestions = db.execute(
        """SELECT tcms.*,
                  c.company_name AS suggested_name
           FROM tally_customer_match_suggestions tcms
           LEFT JOIN customers c ON c.id = tcms.suggested_customer_id
           WHERE tcms.status = 'pending'
           ORDER BY tcms.created_at DESC
           LIMIT 100"""
    ).fetchall()
    all_customers = db.execute(
        "SELECT id, company_name FROM customers WHERE is_active=1 ORDER BY company_name"
    ).fetchall()
    return render_template(
        "finance_reconcile_customers.html",
        suggestions=suggestions,
        all_customers=all_customers,
    )


@app.route("/finance/reconcile/customers/<int:sid>/approve", methods=["POST"])
@login_required
@admin_required
def finance_reconcile_customer_approve(sid):
    """Approve a fuzzy customer match suggestion and apply it to unmatched rows."""
    db = get_db()
    suggestion = db.execute(
        "SELECT * FROM tally_customer_match_suggestions WHERE id=?", (sid,)
    ).fetchone()
    if not suggestion or suggestion["status"] != "pending":
        flash("Suggestion not found or already resolved.", "error")
        return redirect(url_for("finance_reconcile_customers"))

    # Allow override customer from form
    customer_id = request.form.get("customer_id", "").strip()
    try:
        customer_id = int(customer_id) if customer_id else suggestion["suggested_customer_id"]
    except ValueError:
        flash("Invalid customer ID.", "error")
        return redirect(url_for("finance_reconcile_customers"))

    user = get_current_user()
    ts = now_str()
    norm = suggestion["tally_name_normalized"]

    # Apply to all unmatched sales vouchers with matching normalised name
    db.execute(
        """UPDATE tally_sales_vouchers
           SET customer_id=?, match_confidence='fuzzy_approved'
           WHERE customer_id IS NULL
             AND match_confidence IN ('fuzzy', 'none')
             AND lower(trim(customer_name_raw)) LIKE ?""",
        (customer_id, "%" + norm[:20] + "%")
    )
    # Apply to all unmatched receivable items
    db.execute(
        """UPDATE tally_receivable_items
           SET customer_id=?, match_confidence='fuzzy_approved'
           WHERE customer_id IS NULL
             AND match_confidence IN ('fuzzy', 'none')
             AND lower(trim(customer_name_raw)) LIKE ?""",
        (customer_id, "%" + norm[:20] + "%")
    )

    db.execute(
        """UPDATE tally_customer_match_suggestions
           SET status='approved', resolved_customer_id=?, reviewed_at=?, reviewed_by=?
           WHERE id=?""",
        (customer_id, ts, user["id"], sid)
    )
    db.commit()
    log_audit("fuzzy_match_approve", "tally_customer_match_suggestions", sid,
              old_values={"status": "pending"},
              new_values={"status": "approved", "customer_id": customer_id})
    flash("Customer match approved and applied.", "success")
    return redirect(url_for("finance_reconcile_customers"))


@app.route("/finance/reconcile/customers/<int:sid>/reject", methods=["POST"])
@login_required
@admin_required
def finance_reconcile_customer_reject(sid):
    db = get_db()
    suggestion = db.execute(
        "SELECT * FROM tally_customer_match_suggestions WHERE id=?", (sid,)
    ).fetchone()
    if not suggestion or suggestion["status"] != "pending":
        flash("Suggestion not found or already resolved.", "error")
        return redirect(url_for("finance_reconcile_customers"))

    user = get_current_user()
    ts = now_str()
    db.execute(
        """UPDATE tally_customer_match_suggestions
           SET status='rejected', reviewed_at=?, reviewed_by=?
           WHERE id=?""",
        (ts, user["id"], sid)
    )
    db.commit()
    flash("Customer match suggestion rejected.", "success")
    return redirect(url_for("finance_reconcile_customers"))


# ---------------------------------------------------------------------------
# Phase 5B: Invoice Reconciliation
# ---------------------------------------------------------------------------

@app.route("/finance/reconcile/invoices")
@login_required
def finance_reconcile_invoices():
    db = get_db()

    # Approved, non-duplicate vouchers without an invoice match
    unmatched = db.execute(
        """SELECT tsv.id, tsv.voucher_date, tsv.voucher_no, tsv.voucher_type,
                  tsv.customer_name_raw, tsv.credit_paise, tsv.match_confidence,
                  c.company_name AS matched_company,
                  tib.financial_year
           FROM tally_sales_vouchers tsv
           JOIN tally_import_batches tib ON tib.id = tsv.batch_id
           LEFT JOIN customers c ON c.id = tsv.customer_id
           WHERE tib.status = 'approved' AND tsv.is_duplicate = 0
             AND NOT EXISTS (
                 SELECT 1 FROM tally_invoice_matches tim WHERE tim.voucher_id = tsv.id
             )
           ORDER BY tsv.voucher_date DESC
           LIMIT 200"""
    ).fetchall()

    # Already matched pairs
    matched = db.execute(
        """SELECT tim.*, tsv.voucher_no, tsv.voucher_date, tsv.credit_paise,
                  tsv.customer_name_raw,
                  inv.invoice_number, inv.invoice_date AS inv_date,
                  inv.invoice_amount,
                  mu.name AS matched_by_name
           FROM tally_invoice_matches tim
           JOIN tally_sales_vouchers tsv ON tsv.id = tim.voucher_id
           JOIN invoices inv ON inv.id = tim.invoice_id
           LEFT JOIN users mu ON mu.id = tim.matched_by
           ORDER BY tim.matched_at DESC
           LIMIT 100"""
    ).fetchall()

    return render_template(
        "finance_reconcile_invoices.html",
        unmatched=unmatched,
        matched=matched,
    )


@app.route("/finance/reconcile/invoices/match", methods=["POST"])
@login_required
@admin_required
def finance_reconcile_invoice_match():
    """Manually link a Tally voucher to an app invoice."""
    db = get_db()
    voucher_id = request.form.get("voucher_id", "").strip()
    invoice_number = request.form.get("invoice_number", "").strip()
    notes = request.form.get("notes", "").strip()

    try:
        voucher_id = int(voucher_id)
    except (ValueError, TypeError):
        flash("Invalid voucher.", "error")
        return redirect(url_for("finance_reconcile_invoices"))

    invoice = db.execute(
        "SELECT id FROM invoices WHERE invoice_number=?", (invoice_number,)
    ).fetchone()
    if not invoice:
        flash(f"Invoice '{invoice_number}' not found.", "error")
        return redirect(url_for("finance_reconcile_invoices"))

    user = get_current_user()
    ts = now_str()
    try:
        db.execute(
            """INSERT INTO tally_invoice_matches
               (voucher_id, invoice_id, match_basis, matched_by, matched_at, notes)
               VALUES (?,?,?,?,?,?)""",
            (voucher_id, invoice["id"], "manual", user["id"], ts, notes or None)
        )
        db.commit()
        flash("Invoice match recorded.", "success")
    except Exception as exc:
        db.rollback()
        flash(f"Match failed: {exc}", "error")

    return redirect(url_for("finance_reconcile_invoices"))


@app.route("/finance/reconcile/invoices/<int:mid>/unmatch", methods=["POST"])
@login_required
@admin_required
def finance_reconcile_invoice_unmatch(mid):
    """Remove an incorrect invoice match (audited)."""
    db = get_db()
    match = db.execute("SELECT * FROM tally_invoice_matches WHERE id=?", (mid,)).fetchone()
    if not match:
        flash("Match not found.", "error")
        return redirect(url_for("finance_reconcile_invoices"))

    user = get_current_user()
    notes = request.form.get("notes", "").strip()
    db.execute("DELETE FROM tally_invoice_matches WHERE id=?", (mid,))
    db.commit()
    log_audit("invoice_unmatch", "tally_invoice_matches", mid,
              old_values={"voucher_id": match["voucher_id"], "invoice_id": match["invoice_id"],
                          "match_basis": match["match_basis"]},
              new_values={"removed_by": user["id"], "reason": notes or "not provided"})
    flash("Invoice match removed.", "success")
    return redirect(url_for("finance_reconcile_invoices"))


# ---------------------------------------------------------------------------
# Phase 5C: Receipt Verification and Commission Routes
# ---------------------------------------------------------------------------

@app.route("/finance/receipts")
@login_required
def finance_receipts():
    """List payment receipts with filter by customer, status, date range."""
    db = get_db()
    status_filter = request.args.get("status", "")
    customer_id_filter = request.args.get("customer_id", "")

    query = """SELECT pr.*, c.company_name AS cust_name,
                      u.name AS submitted_by_name
               FROM payment_receipts pr
               LEFT JOIN customers c ON c.id = pr.customer_id
               LEFT JOIN users u ON u.id = pr.submitted_by
               WHERE 1=1"""
    params = []
    if status_filter:
        query += " AND pr.status = ?"
        params.append(status_filter)
    if customer_id_filter:
        try:
            query += " AND pr.customer_id = ?"
            params.append(int(customer_id_filter))
        except ValueError:
            pass

    query += " ORDER BY pr.payment_date DESC LIMIT 200"
    receipts = db.execute(query, params).fetchall()

    all_customers = db.execute(
        "SELECT id, company_name FROM customers WHERE is_active=1 ORDER BY company_name"
    ).fetchall()

    return render_template(
        "finance_receipts.html",
        receipts=receipts,
        all_customers=all_customers,
        status_filter=status_filter,
        customer_id_filter=customer_id_filter,
    )


@app.route("/finance/receipts/add", methods=["GET", "POST"])
@login_required
def finance_receipt_add():
    """Create a new payment receipt with allocations."""
    db = get_db()

    if request.method == "GET":
        all_customers = db.execute(
            "SELECT id, company_name FROM customers WHERE is_active=1 ORDER BY company_name"
        ).fetchall()
        # Approved, non-duplicate vouchers for reference
        vouchers = db.execute(
            """SELECT tsv.id, tsv.voucher_no, tsv.voucher_date,
                      tsv.customer_name_raw, tsv.credit_paise,
                      c.company_name AS cust_name
               FROM tally_sales_vouchers tsv
               JOIN tally_import_batches tib ON tib.id = tsv.batch_id
               LEFT JOIN customers c ON c.id = tsv.customer_id
               WHERE tib.status='approved' AND tsv.is_duplicate=0
               ORDER BY tsv.voucher_date DESC
               LIMIT 500"""
        ).fetchall()
        salespeople = db.execute(
            "SELECT id, name FROM salespersons WHERE is_active=1 ORDER BY name"
        ).fetchall()
        return render_template(
            "finance_receipt_add.html",
            all_customers=all_customers,
            vouchers=vouchers,
            salespeople=salespeople,
            csrf_token=session.get("csrf_token", ""),
        )

    # POST: create receipt + allocations
    customer_id = request.form.get("customer_id", "").strip()
    customer_name_raw = request.form.get("customer_name_raw", "").strip()
    payment_date = request.form.get("payment_date", "").strip()
    total_amount_str = request.form.get("total_amount", "").strip()
    payment_reference = request.form.get("payment_reference", "").strip()
    notes = request.form.get("notes", "").strip()

    if not payment_date or not total_amount_str or not customer_name_raw:
        flash("Customer name, payment date and total amount are required.", "error")
        return redirect(url_for("finance_receipt_add"))

    try:
        total_amount_paise = int(round(float(total_amount_str.replace(",", "")) * 100))
    except ValueError:
        flash("Invalid total amount.", "error")
        return redirect(url_for("finance_receipt_add"))

    try:
        date.fromisoformat(payment_date)
    except ValueError:
        flash("Invalid payment date.", "error")
        return redirect(url_for("finance_receipt_add"))

    try:
        cid = int(customer_id) if customer_id else None
    except ValueError:
        cid = None

    user = get_current_user()
    ts = now_str()

    try:
        receipt_id = db.execute(
            """INSERT INTO payment_receipts
               (customer_id, customer_name_raw, payment_date, total_amount_paise,
                payment_reference, notes, status, submitted_by, created_at, updated_at)
               VALUES (?,?,?,?,?,?,'draft',?,?,?)""",
            (cid, customer_name_raw, payment_date, total_amount_paise,
             payment_reference or None, notes or None, user["id"], ts, ts)
        ).lastrowid

        # Parse allocations from form (allocation_N_* fields)
        alloc_indices = set()
        for key in request.form:
            if key.startswith("alloc_") and "_invoice_ref" in key:
                try:
                    idx = int(key.split("_")[1])
                    alloc_indices.add(idx)
                except (ValueError, IndexError):
                    pass

        total_allocated = 0
        for idx in sorted(alloc_indices):
            inv_ref = request.form.get(f"alloc_{idx}_invoice_ref", "").strip()
            alloc_amount_str = request.form.get(f"alloc_{idx}_allocated_amount", "").strip()
            eligible_str = request.form.get(f"alloc_{idx}_eligible_amount", "").strip()
            sp_id_str = request.form.get(f"alloc_{idx}_salesperson_id", "").strip()
            comm_pct_str = request.form.get(f"alloc_{idx}_commission_pct", "").strip()
            gst_rate_str = request.form.get(f"alloc_{idx}_gst_rate", "").strip()
            voucher_id_str = request.form.get(f"alloc_{idx}_voucher_id", "").strip()
            alloc_notes = request.form.get(f"alloc_{idx}_notes", "").strip()

            if not inv_ref or not alloc_amount_str:
                continue

            try:
                alloc_paise = int(round(float(alloc_amount_str.replace(",", "")) * 100))
            except ValueError:
                continue

            try:
                eligible_paise = int(round(float(eligible_str.replace(",", "")) * 100)) if eligible_str else alloc_paise
            except ValueError:
                eligible_paise = alloc_paise

            try:
                sp_id = int(sp_id_str) if sp_id_str else None
            except ValueError:
                sp_id = None

            try:
                comm_pct = float(comm_pct_str) if comm_pct_str else None
            except ValueError:
                comm_pct = None

            try:
                gst_rate = float(gst_rate_str) if gst_rate_str else None
            except ValueError:
                gst_rate = None

            try:
                voucher_id = int(voucher_id_str) if voucher_id_str else None
            except ValueError:
                voucher_id = None

            # Determine commission rate basis and rate_id
            rate_id = None
            comm_basis = "manual"
            if sp_id and comm_pct is None:
                resolved = _resolve_commission_rate(db, sp_id, cid, payment_date)
                comm_pct = resolved["commission_pct"]
                rate_id = resolved["rate_id"]
                comm_basis = resolved["basis"]
            elif sp_id and comm_pct is not None:
                comm_basis = "manual"

            gst_basis = "rate_applied" if gst_rate is not None else None

            total_allocated += alloc_paise
            db.execute(
                """INSERT INTO payment_receipt_allocations
                   (receipt_id, voucher_id, invoice_ref, allocated_amount_paise,
                    eligible_amount_paise, gst_rate_pct, gst_basis, salesperson_id,
                    commission_rate_id, commission_pct, commission_basis, notes,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (receipt_id, voucher_id, inv_ref, alloc_paise,
                 eligible_paise, gst_rate, gst_basis, sp_id,
                 rate_id, comm_pct, comm_basis, alloc_notes or None,
                 ts, ts)
            )

        # Warn if allocations don't sum to total
        if alloc_indices and total_allocated != total_amount_paise:
            flash(
                f"Note: allocations total ₹{total_allocated/100:,.2f} "
                f"vs receipt total ₹{total_amount_paise/100:,.2f}. "
                "Receipt saved as draft — please verify.",
                "warning",
            )

        db.commit()
        log_audit("receipt_create", "payment_receipts", receipt_id,
                  new_values={"customer": customer_name_raw,
                              "payment_date": payment_date,
                              "total_paise": total_amount_paise})
        flash("Receipt saved as draft.", "success")
        return redirect(url_for("finance_receipt_detail", rid=receipt_id))

    except Exception as exc:
        db.rollback()
        flash(f"Failed to save receipt: {exc}", "error")
        return redirect(url_for("finance_receipt_add"))


@app.route("/finance/receipts/<int:rid>")
@login_required
def finance_receipt_detail(rid):
    """View a payment receipt and its allocations."""
    db = get_db()
    receipt = db.execute(
        """SELECT pr.*, c.company_name AS cust_name,
                  u.name AS submitted_by_name,
                  a.name AS approved_by_name
           FROM payment_receipts pr
           LEFT JOIN customers c ON c.id = pr.customer_id
           LEFT JOIN users u ON u.id = pr.submitted_by
           LEFT JOIN users a ON a.id = pr.approved_by
           WHERE pr.id=?""",
        (rid,)
    ).fetchone()
    if not receipt:
        flash("Receipt not found.", "error")
        return redirect(url_for("finance_receipts"))

    allocations = db.execute(
        """SELECT pra.*,
                  sp.name AS sp_name,
                  tsv.voucher_no, tsv.voucher_date, tsv.credit_paise AS voucher_amount
           FROM payment_receipt_allocations pra
           LEFT JOIN salespersons sp ON sp.id = pra.salesperson_id
           LEFT JOIN tally_sales_vouchers tsv ON tsv.id = pra.voucher_id
           WHERE pra.receipt_id=?
           ORDER BY pra.id""",
        (rid,)
    ).fetchall()

    commission_entries_rows = db.execute(
        """SELECT ce.*,
                  u_ap.name AS approved_by_name,
                  u_pd.name AS paid_by_name
           FROM commission_entries ce
           JOIN payment_receipt_allocations pra ON pra.id = ce.allocation_id
           LEFT JOIN users u_ap ON u_ap.id = ce.approved_by
           LEFT JOIN users u_pd ON u_pd.id = ce.paid_by
           WHERE pra.receipt_id=?
           ORDER BY ce.id""",
        (rid,)
    ).fetchall()

    return render_template(
        "finance_receipt_detail.html",
        receipt=receipt,
        allocations=allocations,
        commission_entries=commission_entries_rows,
        csrf_token=session.get("csrf_token", ""),
    )


@app.route("/finance/receipts/<int:rid>/submit", methods=["POST"])
@login_required
def finance_receipt_submit(rid):
    """Submit a draft receipt for approval."""
    db = get_db()
    receipt = db.execute(
        "SELECT * FROM payment_receipts WHERE id=? AND submitted_by=?",
        (rid, get_current_user()["id"])
    ).fetchone()
    if not receipt or receipt["status"] != "draft":
        flash("Receipt not found or not in draft status.", "error")
        return redirect(url_for("finance_receipts"))

    ts = now_str()
    db.execute(
        "UPDATE payment_receipts SET status='pending_approval', updated_at=? WHERE id=?",
        (ts, rid)
    )
    db.commit()
    log_audit("receipt_submit", "payment_receipts", rid,
              old_values={"status": "draft"},
              new_values={"status": "pending_approval"})
    flash("Receipt submitted for approval.", "success")
    return redirect(url_for("finance_receipt_detail", rid=rid))


@app.route("/finance/receipts/<int:rid>/approve", methods=["POST"])
@login_required
@admin_required
def finance_receipt_approve(rid):
    """Approve a pending receipt and generate commission entries for eligible allocations."""
    db = get_db()
    receipt = db.execute(
        "SELECT * FROM payment_receipts WHERE id=?", (rid,)
    ).fetchone()
    if not receipt or receipt["status"] != "pending_approval":
        flash("Receipt not found or not pending approval.", "error")
        return redirect(url_for("finance_receipts"))

    user = get_current_user()
    ts = now_str()

    try:
        db.execute(
            """UPDATE payment_receipts
               SET status='approved', approved_by=?, approved_at=?, updated_at=?
               WHERE id=?""",
            (user["id"], ts, ts, rid)
        )

        # Generate commission entries for allocations with salesperson + commission_pct
        allocations = db.execute(
            "SELECT * FROM payment_receipt_allocations WHERE receipt_id=?", (rid,)
        ).fetchall()

        for alloc in allocations:
            if not alloc["salesperson_id"] or alloc["commission_pct"] is None:
                continue  # skip allocations without attribution
            if alloc["eligible_amount_paise"] is None or alloc["eligible_amount_paise"] <= 0:
                continue

            # Check no entry already exists for this allocation
            existing = db.execute(
                "SELECT id FROM commission_entries WHERE allocation_id=?", (alloc["id"],)
            ).fetchone()
            if existing:
                continue

            try:
                pd = date.fromisoformat(receipt["payment_date"])
            except (ValueError, TypeError):
                continue

            fy = _indian_fy(pd)
            quarter = _commission_quarter(pd)
            comm_paise, rounding_note = _commission_amount_paise(
                alloc["eligible_amount_paise"], alloc["commission_pct"]
            )

            db.execute(
                """INSERT INTO commission_entries
                   (allocation_id, salesperson_id, financial_year, quarter,
                    commission_pct, eligible_amount_paise, commission_amount_paise,
                    rounding_note, status, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,'pending_approval',?,?)""",
                (alloc["id"], alloc["salesperson_id"], fy, quarter,
                 alloc["commission_pct"], alloc["eligible_amount_paise"],
                 comm_paise, rounding_note, ts, ts)
            )

        db.commit()
        log_audit("receipt_approve", "payment_receipts", rid,
                  old_values={"status": "pending_approval"},
                  new_values={"status": "approved", "approved_by": user["id"]})
        flash("Receipt approved. Commission entries generated.", "success")
    except Exception as exc:
        db.rollback()
        flash(f"Approval failed: {exc}", "error")

    return redirect(url_for("finance_receipt_detail", rid=rid))


@app.route("/finance/receipts/<int:rid>/reverse", methods=["POST"])
@login_required
@admin_required
def finance_receipt_reverse(rid):
    """Reverse an approved receipt. Commission entries are also reversed."""
    db = get_db()
    receipt = db.execute(
        "SELECT * FROM payment_receipts WHERE id=?", (rid,)
    ).fetchone()
    if not receipt or receipt["status"] not in ("approved", "pending_approval"):
        flash("Receipt cannot be reversed.", "error")
        return redirect(url_for("finance_receipts"))

    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("A reversal reason is required.", "error")
        return redirect(url_for("finance_receipt_detail", rid=rid))

    user = get_current_user()
    ts = now_str()

    try:
        db.execute(
            """UPDATE payment_receipts
               SET status='reversed', reversed_by=?, reversed_at=?,
                   reversal_reason=?, updated_at=?
               WHERE id=?""",
            (user["id"], ts, reason, ts, rid)
        )
        # Reverse pending commission entries (cannot reverse already-paid)
        db.execute(
            """UPDATE commission_entries
               SET status='reversed', reversed_by=?, reversed_at=?,
                   reversal_reason=?, updated_at=?
               WHERE allocation_id IN (
                   SELECT id FROM payment_receipt_allocations WHERE receipt_id=?
               ) AND status IN ('pending_approval')""",
            (user["id"], ts, reason, ts, rid)
        )
        db.commit()
        log_audit("receipt_reverse", "payment_receipts", rid,
                  old_values={"status": receipt["status"]},
                  new_values={"status": "reversed", "reason": reason})
        flash("Receipt reversed.", "success")
    except Exception as exc:
        db.rollback()
        flash(f"Reversal failed: {exc}", "error")

    return redirect(url_for("finance_receipt_detail", rid=rid))


# ---------------------------------------------------------------------------
# Phase 5C: Commission Dashboard and Excel
# ---------------------------------------------------------------------------

@app.route("/finance/commission")
@login_required
def finance_commission():
    """Commission dashboard with filters."""
    db = get_db()

    # Filters
    sp_id_filter = request.args.get("salesperson_id", "")
    fy_filter = request.args.get("financial_year", "")
    quarter_filter = request.args.get("quarter", "")
    status_filter = request.args.get("status", "")

    # Available FY and salesperson lists
    salespeople = db.execute(
        "SELECT id, name FROM salespersons WHERE is_active=1 ORDER BY name"
    ).fetchall()

    # Build base filter
    ce_where = ["1=1"]
    ce_params = []
    if sp_id_filter:
        try:
            ce_where.append("ce.salesperson_id = ?")
            ce_params.append(int(sp_id_filter))
        except ValueError:
            pass
    if fy_filter:
        ce_where.append("ce.financial_year = ?")
        ce_params.append(fy_filter)
    if quarter_filter:
        ce_where.append("ce.quarter = ?")
        ce_params.append(quarter_filter)
    if status_filter:
        ce_where.append("ce.status = ?")
        ce_params.append(status_filter)

    where_clause = " AND ".join(ce_where)

    entries = db.execute(
        f"""SELECT ce.*,
                   sp.name AS sp_name,
                   sp.monthly_salary,
                   pr.payment_date, pr.customer_name_raw,
                   pra.invoice_ref, pra.gst_basis,
                   u_ap.name AS approved_by_name,
                   u_pd.name AS paid_by_name
            FROM commission_entries ce
            JOIN payment_receipt_allocations pra ON pra.id = ce.allocation_id
            JOIN payment_receipts pr ON pr.id = pra.receipt_id
            JOIN salespersons sp ON sp.id = ce.salesperson_id
            LEFT JOIN users u_ap ON u_ap.id = ce.approved_by
            LEFT JOIN users u_pd ON u_pd.id = ce.paid_by
            WHERE {where_clause}
            ORDER BY ce.financial_year DESC, ce.quarter DESC, pr.payment_date DESC
            LIMIT 500""",
        ce_params
    ).fetchall()

    # Summary stats
    summary = {
        "total_eligible_paise": sum(e["eligible_amount_paise"] for e in entries),
        "pending_paise": sum(e["commission_amount_paise"] for e in entries if e["status"] == "pending_approval"),
        "approved_paise": sum(e["commission_amount_paise"] for e in entries if e["status"] == "approved"),
        "paid_paise": sum(e["commission_amount_paise"] for e in entries if e["status"] == "paid"),
        "unpaid_approved_paise": sum(
            e["commission_amount_paise"] for e in entries
            if e["status"] == "approved"
        ),
    }

    # Available financial years for filter dropdown
    fy_rows = db.execute(
        "SELECT DISTINCT financial_year FROM commission_entries ORDER BY financial_year DESC LIMIT 10"
    ).fetchall()
    available_fy = [r["financial_year"] for r in fy_rows]

    return render_template(
        "finance_commission.html",
        entries=entries,
        summary=summary,
        salespeople=salespeople,
        available_fy=available_fy,
        sp_id_filter=sp_id_filter,
        fy_filter=fy_filter,
        quarter_filter=quarter_filter,
        status_filter=status_filter,
        csrf_token=session.get("csrf_token", ""),
    )


@app.route("/finance/commission/<int:eid>/approve", methods=["POST"])
@login_required
@admin_required
def finance_commission_approve(eid):
    """Approve a commission entry."""
    db = get_db()
    entry = db.execute("SELECT * FROM commission_entries WHERE id=?", (eid,)).fetchone()
    if not entry or entry["status"] != "pending_approval":
        flash("Entry not found or not pending approval.", "error")
        return redirect(url_for("finance_commission"))

    user = get_current_user()
    ts = now_str()
    db.execute(
        "UPDATE commission_entries SET status='approved', approved_by=?, approved_at=?, updated_at=? WHERE id=?",
        (user["id"], ts, ts, eid)
    )
    db.commit()
    log_audit("commission_approve", "commission_entries", eid,
              old_values={"status": "pending_approval"},
              new_values={"status": "approved", "approved_by": user["id"]})
    flash("Commission approved.", "success")
    return redirect(url_for("finance_commission"))


@app.route("/finance/commission/<int:eid>/mark-paid", methods=["POST"])
@login_required
@admin_required
def finance_commission_mark_paid(eid):
    """Mark an approved commission as paid."""
    db = get_db()
    entry = db.execute("SELECT * FROM commission_entries WHERE id=?", (eid,)).fetchone()
    if not entry or entry["status"] != "approved":
        flash("Entry not found or not approved.", "error")
        return redirect(url_for("finance_commission"))

    payment_ref = request.form.get("payment_ref", "").strip()
    if not payment_ref:
        flash("Payment reference is required.", "error")
        return redirect(url_for("finance_commission"))

    user = get_current_user()
    ts = now_str()
    db.execute(
        """UPDATE commission_entries
           SET status='paid', paid_by=?, paid_at=?, payment_ref=?, updated_at=?
           WHERE id=?""",
        (user["id"], ts, payment_ref, ts, eid)
    )
    db.commit()
    log_audit("commission_paid", "commission_entries", eid,
              old_values={"status": "approved"},
              new_values={"status": "paid", "payment_ref": payment_ref})
    flash("Commission marked as paid.", "success")
    return redirect(url_for("finance_commission"))


@app.route("/finance/commission/download", methods=["POST"])
@login_required
def finance_commission_download():
    """Generate quarterly commission XLSX report.

    Format follows the owner's commission report layout.
    Admin-only downloads can be requested via ?admin_view=1.
    """
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, numbers as xl_numbers
    db = get_db()

    sp_id = request.form.get("salesperson_id", "").strip()
    fy = request.form.get("financial_year", "").strip()
    quarter = request.form.get("quarter", "").strip()
    draft_mode = request.form.get("draft_mode") == "1"

    if not sp_id or not fy or not quarter:
        flash("Salesperson, financial year and quarter are required for download.", "error")
        return redirect(url_for("finance_commission"))

    try:
        sp_id = int(sp_id)
    except ValueError:
        flash("Invalid salesperson.", "error")
        return redirect(url_for("finance_commission"))

    sp = db.execute("SELECT * FROM salespersons WHERE id=?", (sp_id,)).fetchone()
    if not sp:
        flash("Salesperson not found.", "error")
        return redirect(url_for("finance_commission"))

    # Determine status filter
    if draft_mode:
        status_filter = ("pending_approval", "approved", "paid")
    else:
        status_filter = ("approved", "paid")

    placeholders = ",".join("?" * len(status_filter))
    entries = db.execute(
        f"""SELECT ce.*,
                   pr.payment_date, pr.customer_name_raw,
                   pra.invoice_ref
            FROM commission_entries ce
            JOIN payment_receipt_allocations pra ON pra.id = ce.allocation_id
            JOIN payment_receipts pr ON pr.id = pra.receipt_id
            WHERE ce.salesperson_id=?
              AND ce.financial_year=?
              AND ce.quarter=?
              AND ce.status IN ({placeholders})
            ORDER BY pr.payment_date ASC""",
        [sp_id, fy, quarter] + list(status_filter)
    ).fetchall()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"{quarter} {fy}"

    # Header block
    report_label = "DRAFT - For Review Only" if draft_mode else "Commission Report"
    today_str_val = today_ist().strftime("%d %b %Y")

    bold = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="DDEEFF")

    ws["A1"] = "Salesperson:"
    ws["B1"] = _sanitise_xlsx_cell(sp["name"])
    ws["A2"] = "Financial Year:"
    ws["B2"] = _sanitise_xlsx_cell(fy)
    ws["A3"] = "Quarter:"
    ws["B3"] = _sanitise_xlsx_cell(quarter)
    ws["A4"] = "Report Date:"
    ws["B4"] = _sanitise_xlsx_cell(today_str_val)
    ws["A5"] = "Status:"
    ws["B5"] = _sanitise_xlsx_cell(report_label)

    for r in range(1, 6):
        ws[f"A{r}"].font = bold

    ws.append([])  # blank row

    # Column headers (row 7)
    col_headers = [
        "Sr. No.", "Invoice Date", "Payment Received Date",
        "Customer Name", "Invoice No.", "Eligible Amount excl. GST (₹)",
        "Commission %", "Commission Amount (₹)", "Status",
    ]
    ws.append(col_headers)
    hdr_row = ws[ws.max_row]
    for cell in hdr_row:
        cell.font = bold
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    # Data rows
    grand_eligible = 0
    grand_commission = 0
    for i, entry in enumerate(entries, 1):
        eligible_rs = entry["eligible_amount_paise"] / 100
        comm_rs = entry["commission_amount_paise"] / 100
        grand_eligible += eligible_rs
        grand_commission += comm_rs
        status_label = "PAID" if entry["status"] == "paid" else entry["status"].replace("_", " ").title()
        ws.append([
            i,
            _sanitise_xlsx_cell(entry["payment_date"] or ""),   # using payment date as invoice date proxy
            _sanitise_xlsx_cell(entry["payment_date"] or ""),
            _sanitise_xlsx_cell(entry["customer_name_raw"] or ""),
            _sanitise_xlsx_cell(entry["invoice_ref"] or ""),
            eligible_rs,       # numeric
            entry["commission_pct"],  # numeric
            comm_rs,           # numeric
            _sanitise_xlsx_cell(status_label),
        ])

    # Grand total row
    ws.append([
        "", "", "", "", "TOTAL",
        grand_eligible, "", grand_commission, "",
    ])
    total_row = ws[ws.max_row]
    for cell in total_row:
        cell.font = bold

    # Auto-width
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 35)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    draft_suffix = "_DRAFT" if draft_mode else ""
    filename = f"commission_{sp['name'].replace(' ','_')}_{fy}_{quarter}{draft_suffix}.xlsx"
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Phase 6A — Raw Material Inventory
# ---------------------------------------------------------------------------

INVENTORY_UPLOAD_DIR = os.environ.get(
    "INVENTORY_UPLOAD_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "inventory_uploads"),
)
_INVENTORY_MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB


def _calc_stock_item(item, open_drums, material):
    """Return computed stock breakdown dict for one stock item row.

    packed_kg is None when net_weight_kg is not configured; total_complete
    is False in that case so callers can display incomplete totals clearly.
    """
    sealed    = int(item["sealed_packages"] or 0)
    open_kg   = sum(float(d["weight_kg"]) for d in open_drums)
    mixed_kg  = float(item["colour_mixed_kg"] or 0)
    loose_kg  = float(item["loose_kg"] or 0)
    net_wt    = material["net_weight_kg"]
    packed_kg = round(sealed * float(net_wt), 3) if net_wt else None
    total_complete = packed_kg is not None
    total_kg  = round((packed_kg or 0) + open_kg + mixed_kg + loose_kg, 3)
    rate = item["purchase_rate_override"] or material["purchase_rate"]
    valuation = round(total_kg * float(rate), 2) if (rate and total_complete) else None
    return {
        "sealed_packages": sealed,
        "packed_kg":    packed_kg,
        "open_kg":      round(open_kg,  3),
        "mixed_kg":     round(mixed_kg, 3),
        "loose_kg":     round(loose_kg, 3),
        "total_kg":     total_kg,
        "total_complete": total_complete,
        "rate":         float(rate) if rate else None,
        "valuation":    valuation,
    }


def _inventory_stock_template_wb():
    """Return an openpyxl workbook for the blank stock count template."""
    import openpyxl as _openpyxl
    wb = _openpyxl.Workbook()
    ws = wb.active
    ws.title = "Stock Count"
    from openpyxl.styles import Font
    bold = Font(bold=True)
    headers = [
        "Material Name *", "Grade", "Sealed Packages",
        "Open Drum Weights (kg, comma-separated)",
        "Colour Mixed (kg)", "Loose (kg)",
        "Colour Label", "Notes", "Purchase Rate Override (₹/kg)",
    ]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = bold
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = max(len(h) + 2, 14)
    ws.cell(row=2, column=1, value="-- Instructions: fill material name as it appears in the material master. Leave unused columns blank. --")
    return wb


@app.route("/inventory")
@login_required
def inventory_hub():
    db = get_db()
    # Latest approved count
    latest = db.execute(
        "SELECT id, count_date FROM raw_material_stock_counts WHERE status='approved' ORDER BY count_date DESC LIMIT 1"
    ).fetchone()

    packed_kg = open_kg = mixed_kg = loose_kg = 0.0
    known_valuation = 0.0
    valuation_incomplete = False
    item_count = 0

    if latest:
        items = db.execute(
            "SELECT rsi.*, rm.net_weight_kg, rm.purchase_rate FROM raw_material_stock_items rsi "
            "JOIN raw_materials rm ON rm.id = rsi.material_id WHERE rsi.count_id=?",
            (latest["id"],),
        ).fetchall()
        for it in items:
            drums = db.execute(
                "SELECT weight_kg FROM raw_material_open_drums WHERE item_id=?", (it["id"],)
            ).fetchall()
            calc = _calc_stock_item(it, drums, it)
            item_count += 1
            if calc["packed_kg"] is not None:
                packed_kg += calc["packed_kg"]
            else:
                valuation_incomplete = True
            open_kg   += calc["open_kg"]
            mixed_kg  += calc["mixed_kg"]
            loose_kg  += calc["loose_kg"]
            if calc["valuation"] is not None:
                known_valuation += calc["valuation"]
            else:
                valuation_incomplete = True

    active_materials = db.execute(
        "SELECT COUNT(*) c FROM raw_materials WHERE is_active=1"
    ).fetchone()["c"]
    needs_config = db.execute(
        "SELECT COUNT(*) c FROM raw_materials WHERE is_active=1 AND (net_weight_kg IS NULL OR purchase_rate IS NULL)"
    ).fetchone()["c"]
    recent_counts = db.execute(
        """SELECT rsc.*, u.name AS submitted_name
           FROM raw_material_stock_counts rsc
           LEFT JOIN users u ON u.id = rsc.submitted_by
           ORDER BY count_date DESC LIMIT 10"""
    ).fetchall()

    return render_template(
        "inventory_hub.html",
        latest=latest,
        packed_kg=round(packed_kg, 3),
        open_kg=round(open_kg, 3),
        mixed_kg=round(mixed_kg, 3),
        loose_kg=round(loose_kg, 3),
        known_valuation=round(known_valuation, 2),
        valuation_incomplete=valuation_incomplete,
        active_materials=active_materials,
        needs_config=needs_config,
        recent_counts=recent_counts,
        item_count=item_count,
    )


@app.route("/inventory/materials")
@login_required
def inventory_materials():
    db = get_db()
    materials = db.execute(
        "SELECT * FROM raw_materials ORDER BY LOWER(name), LOWER(COALESCE(grade,''))"
    ).fetchall()
    return render_template("inventory_materials.html", materials=materials)


@app.route("/inventory/materials/add", methods=["GET", "POST"])
@login_required
def inventory_material_add():
    db = get_db()
    if request.method == "POST":
        name  = request.form.get("name",  "").strip()
        grade = request.form.get("grade", "").strip()
        if not name:
            flash("Material name is required.", "error")
            return redirect(url_for("inventory_material_add"))
        # Duplicate check (case/space insensitive)
        dup = db.execute(
            "SELECT id FROM raw_materials WHERE LOWER(TRIM(name))=? AND LOWER(TRIM(COALESCE(grade,'')))=?",
            (name.lower(), grade.lower()),
        ).fetchone()
        if dup:
            flash(f"A material with this name and grade already exists.", "error")
            return redirect(url_for("inventory_material_add"))
        db.execute(
            """INSERT INTO raw_materials
               (name, grade, supplier, category, packaging_type,
                net_weight_kg, purchase_rate, unit, low_stock_threshold_kg, notes, is_active)
               VALUES (?,?,?,?,?,?,?,?,?,?,1)""",
            (
                name, grade or None,
                request.form.get("supplier", "").strip() or None,
                request.form.get("category", "").strip() or None,
                request.form.get("packaging_type") or None,
                request.form.get("net_weight_kg") or None,
                request.form.get("purchase_rate") or None,
                request.form.get("unit", "").strip() or None,
                request.form.get("low_stock_threshold_kg") or None,
                request.form.get("notes", "").strip() or None,
            ),
        )
        db.commit()
        log_audit("raw_material_add", "raw_material", None, new_values={"name": name, "grade": grade})
        flash(f"Material '{name}' added.", "success")
        return redirect(url_for("inventory_materials"))
    return render_template("inventory_material_add.html")


@app.route("/inventory/materials/<int:mid>/edit", methods=["GET", "POST"])
@login_required
def inventory_material_edit(mid):
    db = get_db()
    mat = db.execute("SELECT * FROM raw_materials WHERE id=?", (mid,)).fetchone()
    if not mat:
        flash("Material not found.", "error")
        return redirect(url_for("inventory_materials"))
    if request.method == "POST":
        name  = request.form.get("name",  "").strip()
        grade = request.form.get("grade", "").strip()
        if not name:
            flash("Material name is required.", "error")
            return render_template("inventory_material_edit.html", mat=mat)
        dup = db.execute(
            "SELECT id FROM raw_materials WHERE LOWER(TRIM(name))=? AND LOWER(TRIM(COALESCE(grade,'')))=? AND id!=?",
            (name.lower(), grade.lower(), mid),
        ).fetchone()
        if dup:
            flash("Another material with this name and grade already exists.", "error")
            return render_template("inventory_material_edit.html", mat=mat)
        db.execute(
            """UPDATE raw_materials SET name=?, grade=?, supplier=?, category=?,
               packaging_type=?, net_weight_kg=?, purchase_rate=?, unit=?,
               low_stock_threshold_kg=?, notes=? WHERE id=?""",
            (
                name, grade or None,
                request.form.get("supplier", "").strip() or None,
                request.form.get("category", "").strip() or None,
                request.form.get("packaging_type") or None,
                request.form.get("net_weight_kg") or None,
                request.form.get("purchase_rate") or None,
                request.form.get("unit", "").strip() or None,
                request.form.get("low_stock_threshold_kg") or None,
                request.form.get("notes", "").strip() or None,
                mid,
            ),
        )
        db.commit()
        log_audit("raw_material_edit", "raw_material", mid, new_values={"name": name, "grade": grade})
        flash("Material updated.", "success")
        return redirect(url_for("inventory_materials"))
    return render_template("inventory_material_edit.html", mat=mat)


@app.route("/inventory/materials/<int:mid>/toggle", methods=["POST"])
@login_required
def inventory_material_toggle(mid):
    db = get_db()
    row = db.execute("SELECT id, is_active, name FROM raw_materials WHERE id=?", (mid,)).fetchone()
    if row:
        new_state = 0 if row["is_active"] else 1
        db.execute("UPDATE raw_materials SET is_active=? WHERE id=?", (new_state, mid))
        db.commit()
        log_audit("raw_material_toggle", "raw_material", mid, new_values={"is_active": new_state, "name": row["name"]})
    return redirect(url_for("inventory_materials"))


@app.route("/inventory/stock")
@login_required
def inventory_stock_list():
    db = get_db()
    counts = db.execute(
        """SELECT rsc.*, u.name AS submitted_name, ua.name AS approved_name,
                  (SELECT COUNT(*) FROM raw_material_stock_items WHERE count_id=rsc.id) AS mat_count
           FROM raw_material_stock_counts rsc
           LEFT JOIN users u  ON u.id  = rsc.submitted_by
           LEFT JOIN users ua ON ua.id = rsc.approved_by
           ORDER BY rsc.count_date DESC"""
    ).fetchall()
    return render_template("inventory_stock_list.html", counts=counts)


@app.route("/inventory/stock/add", methods=["GET", "POST"])
@login_required
def inventory_stock_add():
    db = get_db()
    materials = db.execute(
        "SELECT * FROM raw_materials WHERE is_active=1 ORDER BY LOWER(name), LOWER(COALESCE(grade,''))"
    ).fetchall()
    if request.method == "POST":
        count_date = request.form.get("count_date", "").strip()
        if not count_date:
            flash("Count date is required.", "error")
            return render_template("inventory_stock_add.html", materials=materials, today=today_ist())
        notes = request.form.get("notes", "").strip() or None
        cur = db.execute(
            "INSERT INTO raw_material_stock_counts (count_date, status, notes, submitted_by, created_at) VALUES (?,?,?,?,?)",
            (count_date, "draft", notes, session.get("user_id"), now_str()),
        )
        count_id = cur.lastrowid
        db.commit()
        any_entry = False
        for mat in materials:
            mid = mat["id"]
            sealed = int(request.form.get(f"sealed_{mid}", 0) or 0)
            open_weights_raw = request.form.get(f"open_{mid}", "").strip()
            mixed  = request.form.get(f"mixed_{mid}", "").strip()
            loose  = request.form.get(f"loose_{mid}", "").strip()
            colour = request.form.get(f"colour_{mid}", "").strip() or None
            notes2 = request.form.get(f"notes_{mid}", "").strip() or None
            rate_ov = request.form.get(f"rate_{mid}", "").strip() or None
            mixed_f = float(mixed) if mixed else 0.0
            loose_f = float(loose) if loose else 0.0
            # Parse open drum weights
            open_weights = []
            for w in open_weights_raw.split(","):
                w = w.strip()
                if w:
                    try:
                        open_weights.append(float(w))
                    except ValueError:
                        pass
            if sealed == 0 and not open_weights and mixed_f == 0 and loose_f == 0:
                continue  # skip blank rows
            cur2 = db.execute(
                """INSERT INTO raw_material_stock_items
                   (count_id, material_id, sealed_packages, colour_mixed_kg,
                    loose_kg, colour_label, purchase_rate_override, notes, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (count_id, mid, sealed, mixed_f, loose_f, colour, rate_ov, notes2, now_str()),
            )
            item_id = cur2.lastrowid
            for w in open_weights:
                db.execute(
                    "INSERT INTO raw_material_open_drums (item_id, weight_kg, created_at) VALUES (?,?,?)",
                    (item_id, w, now_str()),
                )
            any_entry = True
        db.commit()
        if not any_entry:
            db.execute("DELETE FROM raw_material_stock_counts WHERE id=?", (count_id,))
            db.commit()
            flash("No material quantities entered. Count not saved.", "error")
            return render_template("inventory_stock_add.html", materials=materials, today=today_ist())
        log_audit("stock_count_create", "stock_count", count_id, new_values={"count_date": count_date})
        flash(f"Draft stock count created for {count_date}.", "success")
        return redirect(url_for("inventory_stock_detail", cid=count_id))
    return render_template("inventory_stock_add.html", materials=materials, today=today_ist())


@app.route("/inventory/stock/<int:cid>")
@login_required
def inventory_stock_detail(cid):
    db = get_db()
    count = db.execute(
        """SELECT rsc.*, u.name AS submitted_name, ua.name AS approved_name
           FROM raw_material_stock_counts rsc
           LEFT JOIN users u  ON u.id  = rsc.submitted_by
           LEFT JOIN users ua ON ua.id = rsc.approved_by
           WHERE rsc.id=?""",
        (cid,),
    ).fetchone()
    if not count:
        flash("Stock count not found.", "error")
        return redirect(url_for("inventory_stock_list"))
    items_raw = db.execute(
        """SELECT rsi.*, rm.name AS mat_name, rm.grade, rm.category,
                  rm.net_weight_kg, rm.purchase_rate, rm.unit, rm.packaging_type
           FROM raw_material_stock_items rsi
           JOIN raw_materials rm ON rm.id = rsi.material_id
           WHERE rsi.count_id=?
           ORDER BY LOWER(rm.name), LOWER(COALESCE(rm.grade,''))""",
        (cid,),
    ).fetchall()
    items = []
    for it in items_raw:
        drums = db.execute(
            "SELECT * FROM raw_material_open_drums WHERE item_id=? ORDER BY id", (it["id"],)
        ).fetchall()
        calc = _calc_stock_item(it, drums, it)
        items.append({"row": it, "drums": drums, "calc": calc})
    return render_template(
        "inventory_stock_detail.html",
        count=count, items=items, is_admin=session.get("is_admin", False),
    )


@app.route("/inventory/stock/<int:cid>/approve", methods=["POST"])
@login_required
@admin_required
def inventory_stock_approve(cid):
    db = get_db()
    count = db.execute("SELECT id, status, count_date FROM raw_material_stock_counts WHERE id=?", (cid,)).fetchone()
    if not count:
        flash("Stock count not found.", "error")
        return redirect(url_for("inventory_stock_list"))
    if count["status"] == "approved":
        flash("Already approved.", "error")
        return redirect(url_for("inventory_stock_detail", cid=cid))
    db.execute(
        "UPDATE raw_material_stock_counts SET status='approved', approved_by=?, approved_at=? WHERE id=?",
        (session["user_id"], now_str(), cid),
    )
    db.commit()
    log_audit("stock_count_approve", "stock_count", cid, new_values={"count_date": count["count_date"]})
    flash(f"Stock count for {count['count_date']} approved.", "success")
    return redirect(url_for("inventory_stock_detail", cid=cid))


@app.route("/inventory/stock/<int:cid>/download")
@login_required
def inventory_stock_download(cid):
    db = get_db()
    count = db.execute("SELECT * FROM raw_material_stock_counts WHERE id=?", (cid,)).fetchone()
    if not count:
        flash("Not found.", "error")
        return redirect(url_for("inventory_stock_list"))
    items_raw = db.execute(
        """SELECT rsi.*, rm.name AS mat_name, rm.grade, rm.category,
                  rm.packaging_type, rm.net_weight_kg, rm.purchase_rate, rm.unit
           FROM raw_material_stock_items rsi
           JOIN raw_materials rm ON rm.id = rsi.material_id
           WHERE rsi.count_id=?
           ORDER BY LOWER(rm.name), LOWER(COALESCE(rm.grade,''))""",
        (cid,),
    ).fetchall()
    import io as _io
    import openpyxl as _openpyxl
    buf = _io.BytesIO()
    wb = _openpyxl.Workbook()
    ws = wb.active
    ws.title = "Stock Count"
    from openpyxl.styles import Font as _Font
    hdr = _Font(bold=True)
    headers = [
        "Material Name", "Grade", "Category", "Pkg Type",
        "Sealed Pkgs", "Net Wt/Pkg (kg)", "Packed Stock (kg)",
        "Open Drums", "Open Stock (kg)",
        "Colour Mixed (kg)", "Loose (kg)",
        "Total Known (kg)", "Complete?",
        "Rate (₹/kg)", "Valuation (₹)",
    ]
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.font = hdr
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = max(len(h)+2, 12)
    for r, it in enumerate(items_raw, 2):
        drums = db.execute("SELECT weight_kg FROM raw_material_open_drums WHERE item_id=?", (it["id"],)).fetchall()
        calc = _calc_stock_item(it, drums, it)
        ws.append([
            _sanitise_xlsx_cell(it["mat_name"] or ""),
            _sanitise_xlsx_cell(it["grade"] or ""),
            _sanitise_xlsx_cell(it["category"] or ""),
            _sanitise_xlsx_cell(it["packaging_type"] or ""),
            calc["sealed_packages"],
            calc["packed_kg"] / calc["sealed_packages"] if (calc["packed_kg"] and calc["sealed_packages"]) else "",
            calc["packed_kg"] if calc["packed_kg"] is not None else "unknown",
            len(drums),
            calc["open_kg"],
            calc["mixed_kg"],
            calc["loose_kg"],
            calc["total_kg"],
            "Yes" if calc["total_complete"] else "No (pkg wt missing)",
            calc["rate"] or "",
            calc["valuation"] if calc["valuation"] is not None else "unavailable",
        ])
    wb.save(buf)
    buf.seek(0)
    fname = f"stock_count_{count['count_date']}.xlsx"
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.route("/inventory/template")
@login_required
def inventory_template_download():
    import io as _io
    buf = _io.BytesIO()
    wb = _inventory_stock_template_wb()
    wb.save(buf)
    buf.seek(0)
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="stock_count_template.xlsx"'},
    )


@app.route("/inventory/stock/import", methods=["POST"])
@login_required
def inventory_stock_import():
    """XLSX import: validates file, parses rows, creates draft stock count."""
    count_date = request.form.get("count_date", "").strip()
    if not count_date:
        flash("Count date is required for import.", "error")
        return redirect(url_for("inventory_stock_add"))
    f = request.files.get("file")
    if not f or not f.filename:
        flash("No file selected.", "error")
        return redirect(url_for("inventory_stock_add"))
    raw = f.read(_INVENTORY_MAX_FILE_SIZE + 1)
    if len(raw) > _INVENTORY_MAX_FILE_SIZE:
        flash("File exceeds 5 MB limit.", "error")
        return redirect(url_for("inventory_stock_add"))
    # OOXML magic bytes
    if raw[:4] != b"PK\x03\x04":
        flash("File must be a valid .xlsx workbook.", "error")
        return redirect(url_for("inventory_stock_add"))
    try:
        import io as _io
        import openpyxl as _openpyxl
        wb = _openpyxl.load_workbook(_io.BytesIO(raw), read_only=True, data_only=True)
        ws = wb.active
    except Exception:
        flash("Could not read the workbook. Ensure it is a valid .xlsx file.", "error")
        return redirect(url_for("inventory_stock_add"))

    db = get_db()
    # Build material lookup (name+grade -> id)
    mats_all = db.execute("SELECT id, name, grade FROM raw_materials WHERE is_active=1").fetchall()
    mat_lookup = {
        (m["name"].strip().lower(), (m["grade"] or "").strip().lower()): m["id"]
        for m in mats_all
    }

    cur = db.execute(
        "INSERT INTO raw_material_stock_counts (count_date, status, notes, submitted_by, created_at) VALUES (?,?,?,?,?)",
        (count_date, "draft", f"Imported from {f.filename}", session.get("user_id"), now_str()),
    )
    count_id = cur.lastrowid
    db.commit()

    warnings = []
    any_entry = False
    for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or not row[0]:
            continue
        mat_name = str(row[0]).strip() if row[0] else ""
        grade    = str(row[1]).strip() if len(row) > 1 and row[1] else ""
        if not mat_name or mat_name.startswith("--"):
            continue
        mat_id = mat_lookup.get((mat_name.lower(), grade.lower()))
        if mat_id is None:
            warnings.append(f"Row {row_idx}: material '{mat_name}' grade '{grade}' not found — skipped.")
            continue
        try:
            sealed = int(float(row[2])) if len(row) > 2 and row[2] else 0
            open_raw = str(row[3]).strip() if len(row) > 3 and row[3] else ""
            mixed_kg = float(row[4]) if len(row) > 4 and row[4] else 0.0
            loose_kg = float(row[5]) if len(row) > 5 and row[5] else 0.0
            colour   = str(row[6]).strip() if len(row) > 6 and row[6] else None
            notes    = str(row[7]).strip() if len(row) > 7 and row[7] else None
            rate_ov  = float(row[8]) if len(row) > 8 and row[8] else None
        except (ValueError, TypeError):
            warnings.append(f"Row {row_idx}: invalid numeric value — skipped.")
            continue
        # Parse open drum weights
        open_weights = []
        for w in open_raw.split(","):
            w = w.strip()
            if w:
                try:
                    open_weights.append(float(w))
                except ValueError:
                    pass
        if sealed == 0 and not open_weights and mixed_kg == 0 and loose_kg == 0:
            continue
        try:
            cur2 = db.execute(
                """INSERT OR IGNORE INTO raw_material_stock_items
                   (count_id, material_id, sealed_packages, colour_mixed_kg,
                    loose_kg, colour_label, purchase_rate_override, notes, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (count_id, mat_id, sealed, mixed_kg, loose_kg, colour, rate_ov, notes, now_str()),
            )
            item_id = cur2.lastrowid
            if item_id:
                for w in open_weights:
                    db.execute(
                        "INSERT INTO raw_material_open_drums (item_id, weight_kg, created_at) VALUES (?,?,?)",
                        (item_id, w, now_str()),
                    )
                any_entry = True
        except Exception:
            warnings.append(f"Row {row_idx}: could not save material '{mat_name}' — skipped.")
    db.commit()

    if not any_entry:
        db.execute("DELETE FROM raw_material_stock_counts WHERE id=?", (count_id,))
        db.commit()
        flash("No valid material rows found in the uploaded file.", "error")
        return redirect(url_for("inventory_stock_add"))

    for w in warnings:
        flash(w, "warn")
    log_audit("stock_count_import", "stock_count", count_id, new_values={"count_date": count_date, "filename": f.filename})
    flash(f"Draft stock count imported for {count_date}. Review below and approve when ready.", "success")
    return redirect(url_for("inventory_stock_detail", cid=count_id))


# ---------------------------------------------------------------------------
# Phase 6B — Weekly Report enhancements + email framework
# ---------------------------------------------------------------------------

def _compose_weekly_email_body(db, settings, monday, sunday):
    """Return plain-text summary body for weekly email.

    Intentionally excludes: individual customer names/balances, commission
    details per salesperson, raw material grades, financial workbooks.
    """
    mon_s = monday.isoformat()
    sun_s = sunday.isoformat()
    new_enq = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE enquiry_date >= ? AND enquiry_date <= ?",
        (mon_s, sun_s),
    ).fetchone()["c"]
    confirmed_val = db.execute(
        """SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) val
           FROM enquiry_items i WHERE i.confirmed=1 AND i.confirmed_date >= ? AND i.confirmed_date <= ?""",
        (mon_s, sun_s),
    ).fetchone()["val"] or 0
    pipeline = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE status NOT IN ('lost','cancelled')"
    ).fetchone()["c"]
    pending_comm = db.execute(
        "SELECT COUNT(*) c FROM commission_entries WHERE status='pending_approval'"
    ).fetchone()["c"]
    latest_snap = db.execute(
        "SELECT snapshot_date FROM tally_receivable_snapshots WHERE is_current=1 LIMIT 1"
    ).fetchone()
    outstanding_paise = 0
    overdue_paise = 0
    if latest_snap:
        t = db.execute(
            """SELECT COALESCE(SUM(tri.pending_paise),0) tot,
                      COALESCE(SUM(CASE WHEN tri.due_date < trs.snapshot_date
                                   THEN tri.pending_paise ELSE 0 END),0) ovd
               FROM tally_receivable_items tri
               JOIN tally_receivable_snapshots trs ON trs.id = tri.snapshot_id
               WHERE trs.is_current=1"""
        ).fetchone()
        outstanding_paise = t["tot"]
        overdue_paise = t["ovd"]
    latest_stock = db.execute(
        "SELECT count_date FROM raw_material_stock_counts WHERE status='approved' ORDER BY count_date DESC LIMIT 1"
    ).fetchone()

    company = settings.get("company_name", "Vardhaman Elastomer LLP")
    lines = [
        f"{company} — Weekly Business Summary",
        f"Week: {monday.strftime('%d %b %Y')} to {sunday.strftime('%d %b %Y')}",
        "",
        f"New Enquiries This Week:   {new_enq}",
        f"Confirmed Orders Value:    ₹{confirmed_val:,.0f}",
        f"Active Pipeline:           {pipeline} enquiries",
        f"Commissions Pending Approval: {pending_comm}",
        "",
    ]
    if latest_snap:
        lines += [
            f"Outstanding Receivables:   ₹{outstanding_paise//100:,} (as of {latest_snap['snapshot_date']})",
            f"Overdue:                   ₹{overdue_paise//100:,}",
            "",
        ]
    else:
        lines.append("Outstanding Receivables:   No snapshot imported yet")
        lines.append("")
    if latest_stock:
        lines.append(f"Last Stock Count:          {latest_stock['count_date']}")
    else:
        lines.append("Last Stock Count:          No counts yet")
    lines += [
        "",
        "This is an automated summary from the Vardhaman business application.",
        "Log in to view detailed records.",
    ]
    return "\n".join(lines)


@app.route("/sales/weekly-review/preview-email")
@login_required
@admin_required
def weekly_email_preview():
    db = get_db()
    settings = get_settings()
    today = today_ist()
    days_since_monday = today.weekday()
    monday = today - timedelta(days=days_since_monday)
    sunday = monday + timedelta(days=6)
    body = _compose_weekly_email_body(db, settings, monday, sunday)
    return render_template("weekly_email_preview.html", body=body, monday=monday, sunday=sunday)


@app.route("/sales/weekly-review/send-test-email", methods=["POST"])
@login_required
@admin_required
def weekly_email_send_test():
    """Send a test email to the configured recipients (if SMTP is configured)."""
    db = get_db()
    settings = get_settings()
    if not settings.get("weekly_email_enabled") == "1":
        flash("Weekly email is disabled in settings.", "error")
        return redirect(url_for("weekly_email_preview"))
    recipients_raw = settings.get("weekly_email_recipients", "")
    recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
    if not recipients:
        flash("No recipients configured. Add email addresses in Settings.", "error")
        return redirect(url_for("weekly_email_preview"))
    today = today_ist()
    days_since_monday = today.weekday()
    monday = today - timedelta(days=days_since_monday)
    sunday = monday + timedelta(days=6)
    body = _compose_weekly_email_body(db, settings, monday, sunday)
    smtp_host = os.environ.get("SMTP_HOST")
    if not smtp_host:
        flash("SMTP not configured. Email not sent. See Settings for setup.", "warn")
        return redirect(url_for("weekly_email_preview"))
    try:
        import smtplib
        from email.mime.text import MIMEText
        smtp_port = int(os.environ.get("SMTP_PORT", "587"))
        smtp_user = os.environ.get("SMTP_USER")
        smtp_pass = os.environ.get("SMTP_PASS")
        smtp_from = os.environ.get("SMTP_FROM", smtp_user)
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = f"[TEST] Weekly Business Summary — {monday.strftime('%d %b %Y')}"
        msg["From"]    = smtp_from
        msg["To"]      = ", ".join(recipients)
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as s:
            s.starttls()
            if smtp_user and smtp_pass:
                s.login(smtp_user, smtp_pass)
            s.sendmail(smtp_from, recipients, msg.as_string())
        flash(f"Test email sent to {', '.join(recipients)}.", "success")
        log_audit("weekly_email_test_send", "weekly_email", None,
                  new_values={"recipients": recipients, "week_start": monday.isoformat()})
        # Log to weekly_email_log (INSERT OR REPLACE to handle retransmits)
        db.execute(
            """INSERT OR REPLACE INTO weekly_email_log
               (week_start, sent_at, recipients, status, triggered_by)
               VALUES (?, datetime('now'), ?, 'sent', 'manual_test')""",
            (monday.isoformat(), ",".join(recipients)),
        )
        db.commit()
    except Exception as e:
        flash(f"Email send failed: {type(e).__name__}. Check SMTP settings.", "error")
    return redirect(url_for("weekly_email_preview"))


# ---------------------------------------------------------------------------
# Onboarding
# ---------------------------------------------------------------------------

TOUR_VERSION = 1  # Increment to introduce a new tour without resetting dismissed users


def _get_onboarding(db, user_id):
    """Return (tour_status, checklist_hidden) for the current tour version."""
    row = db.execute(
        "SELECT tour_status, checklist_hidden FROM user_onboarding "
        "WHERE user_id = ? AND tour_version = ?",
        (user_id, TOUR_VERSION),
    ).fetchone()
    if row:
        return row["tour_status"], bool(row["checklist_hidden"])
    return "pending", False


@app.route("/onboarding/tour", methods=["POST"])
@login_required
def onboarding_tour_status():
    """Persist tour completion/dismissal for the current user."""
    status = request.form.get("status", "")
    if status not in ("completed", "dismissed"):
        return ("bad request", 400)
    db = get_db()
    user = get_current_user()
    db.execute(
        """INSERT INTO user_onboarding (user_id, tour_version, tour_status, updated_at)
           VALUES (?, ?, ?, datetime('now'))
           ON CONFLICT(user_id, tour_version)
           DO UPDATE SET tour_status=excluded.tour_status, updated_at=excluded.updated_at""",
        (user["id"], TOUR_VERSION, status),
    )
    db.commit()
    return ("", 204)


@app.route("/onboarding/checklist", methods=["POST"])
@login_required
def onboarding_checklist_toggle():
    """Persist checklist visibility preference for the current user."""
    hidden = 1 if request.form.get("hidden") == "1" else 0
    db = get_db()
    user = get_current_user()
    db.execute(
        """INSERT INTO user_onboarding (user_id, tour_version, checklist_hidden, updated_at)
           VALUES (?, ?, ?, datetime('now'))
           ON CONFLICT(user_id, tour_version)
           DO UPDATE SET checklist_hidden=excluded.checklist_hidden, updated_at=excluded.updated_at""",
        (user["id"], TOUR_VERSION, hidden),
    )
    db.commit()
    return ("", 204)


# ---------------------------------------------------------------------------

init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
