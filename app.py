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
from collections import defaultdict
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from email.mime.text import MIMEText
from functools import wraps
from urllib.parse import quote as urlquote

from flask import Flask, g, render_template, request, redirect, url_for, session, flash, Response, abort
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


@app.context_processor
def inject_globals():
    return {
        "current_user": get_current_user(),
        "settings": get_settings() if "user_id" in session else DEFAULT_SETTINGS,
        "csrf_token": _get_csrf_token(),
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
    """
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


@app.route("/logout")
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
    return redirect(url_for("enquiries"))


ARCHIVE_DAYS = 180  # ~6 months


def _query_enquiries(q, product_filter, delivery_from, delivery_to, sort, sort_dir, bucket="active"):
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
        # Once any product on an enquiry is confirmed, the whole enquiry moves
        # to the Orders page instead, it doesn't belong on Enquiries or Archive
        # anymore, regardless of whether its other products are still unconfirmed.
        if any(i["confirmed"] for i in items):
            continue
        categories = [i["product_category"] for i in items if i["product_category"]]
        if product_filter and product_filter not in categories:
            continue
        if len(categories) > 2:
            product_summary = f"{categories[0]}, {categories[1]} +{len(categories) - 2} more"
        else:
            product_summary = ", ".join(categories) if categories else "-"
        results.append({"e": e, "product_summary": product_summary, "confirmed": False})

    sort_keys = {
        "customer": lambda r: (r["e"]["customer_name"] or "").lower(),
        "enquiry_date": lambda r: r["e"]["enquiry_date"] or "",
        "product": lambda r: r["product_summary"].lower(),
        "delivery": lambda r: r["e"]["delivery_date"] or "9999-99-99",
    }
    if sort in sort_keys:
        results.sort(key=sort_keys[sort], reverse=(sort_dir == "desc"))
    return results


@app.route("/enquiries")
@login_required
def enquiries():
    q = request.args.get("q", "").strip()
    product_filter = request.args.get("product", "").strip()
    delivery_from = request.args.get("delivery_from", "").strip()
    delivery_to = request.args.get("delivery_to", "").strip()
    sort = request.args.get("sort", "")
    sort_dir = request.args.get("dir", "asc")

    results = _query_enquiries(q, product_filter, delivery_from, delivery_to, sort, sort_dir, bucket="active")

    db = get_db()
    all_categories = [
        r["product_category"] for r in db.execute(
            "SELECT DISTINCT product_category FROM enquiry_items "
            "WHERE product_category IS NOT NULL AND product_category != '' ORDER BY product_category"
        ).fetchall()
    ]

    def sort_link(col):
        next_dir = "desc" if sort == col and sort_dir == "asc" else "asc"
        return url_for("enquiries", q=q or None, product=product_filter or None,
                        delivery_from=delivery_from or None, delivery_to=delivery_to or None,
                        sort=col, dir=next_dir)

    return render_template(
        "list.html", enquiries=results, q=q, product_filter=product_filter,
        delivery_from=delivery_from, delivery_to=delivery_to, all_categories=all_categories,
        sort=sort, sort_dir=sort_dir, sort_link=sort_link, archive=False,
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
    (from the "+ Add another product" UI) are simply ignored."""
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
        slots.append({
            "item_id": form.get(f"item_{n}_id", "").strip(),
            "product_category": category,
            "specs": form.get(f"item_{n}_specs", "").strip(),
            "rate": rate_val,
            "rate_unit": form.get(f"item_{n}_rate_unit", "").strip(),
            "quantity": qty_val,
            "delete": form.get(f"item_{n}_delete") == "1",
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
        cur = db.execute(
            """INSERT INTO enquiries
               (customer_name, company_name, phone, email, delivery_date, enquiry_date,
                partner_name, user_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
            }]
        for item in items:
            db.execute(
                """INSERT INTO enquiry_items
                   (enquiry_id, product_category, specs, rate, rate_unit, quantity, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (eid, item["product_category"], item["specs"], item["rate"],
                 item["rate_unit"], item["quantity"], ts, ts),
            )
        db.commit()
        flash("Enquiry added.", "success")
        return redirect(url_for("enquiries"))
    db = get_db()
    product_categories = db.execute(
        "SELECT * FROM product_categories WHERE is_active=1 ORDER BY material, sort_order, name"
    ).fetchall()
    return render_template("form.html", enquiry=None, items=[], today=today_ist().isoformat(),
                           product_categories=product_categories)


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
    return render_template("detail.html", enquiry=enquiry, items=items_with_stage)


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
        db.execute(
            """UPDATE enquiries SET customer_name=?, company_name=?, phone=?, email=?,
               delivery_date=?, enquiry_date=?, partner_name=?, updated_at=? WHERE id=?""",
            (new_customer, new_company, new_phone, new_email,
             new_delivery, new_enq_date, new_partner, now_str(), eid),
        )
        ts = now_str()
        for item in parsed_items:
            if item["item_id"]:
                if item["delete"]:
                    db.execute("DELETE FROM enquiry_items WHERE id = ? AND enquiry_id = ?", (item["item_id"], eid))
                else:
                    db.execute(
                        """UPDATE enquiry_items SET product_category=?, specs=?, rate=?, rate_unit=?,
                           quantity=?, updated_at=? WHERE id=? AND enquiry_id=?""",
                        (item["product_category"], item["specs"], item["rate"], item["rate_unit"],
                         item["quantity"], ts, item["item_id"], eid),
                    )
            elif not item["delete"]:
                db.execute(
                    """INSERT INTO enquiry_items
                       (enquiry_id, product_category, specs, rate, rate_unit, quantity, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (eid, item["product_category"], item["specs"], item["rate"],
                     item["rate_unit"], item["quantity"], ts, ts),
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
    return render_template("form.html", enquiry=enquiry, items=items, today=today_ist().isoformat(),
                           product_categories=product_categories)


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

    # Forward cascade: marking a later stage implies every earlier stage happened
    # too, even if someone forgot to tick the earlier boxes for this line.
    if balance_received:
        dispatched = 1
    if dispatched:
        advance_received = 1
    if advance_received:
        confirmed = 1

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


@app.route("/enquiry/<int:eid>/item/<int:item_id>/order/advance-stage", methods=["POST"])
@login_required
def item_order_advance_stage(eid, item_id):
    db = get_db()
    item = db.execute("SELECT * FROM enquiry_items WHERE id = ? AND enquiry_id = ?", (item_id, eid)).fetchone()
    if item is not None:
        _advance_item(db, item, now_str())
        db.commit()
    return redirect(_safe_next(request.form.get("next"), url_for("enquiry_detail", eid=eid)))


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


@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    period = request.args.get("period", "month")
    custom_from = request.args.get("from", "").strip()
    custom_to = request.args.get("to", "").strip()
    today = today_ist()
    advance_pct = _advance_pct(get_settings())

    # ---- "Right now": the live pipeline. Never depends on the period picker,
    # so it always matches the Orders page. ----
    orders = _query_orders(True, "", "asc")
    order_values = {
        r["enquiry_id"]: _to_float(r["v"])
        for r in db.execute(
            "SELECT enquiry_id, SUM(rate * quantity) v FROM enquiry_items WHERE confirmed = 1 GROUP BY enquiry_id"
        ).fetchall()
    }
    stage_counts = [0, 0, 0, 0]
    stage_values = [0.0, 0.0, 0.0, 0.0]
    for o in orders:
        stage_counts[o["stage_index"]] += 1
        stage_values[o["stage_index"]] += order_values.get(o["row"]["id"], 0.0)
    biggest = max(stage_counts) or 1
    stages = [
        {"label": PIPELINE_LABELS[k], "count": stage_counts[k], "value": round(stage_values[k], 2),
         "pct": round(100 * stage_counts[k] / biggest)}
        for k in range(4)
    ]
    active_count = sum(stage_counts[:3])

    advance_due = balance_due = 0.0
    advance_lines = balance_lines = 0
    for r in db.execute(
        "SELECT rate, quantity, advance_received, dispatched FROM enquiry_items "
        "WHERE confirmed = 1 AND balance_received = 0"
    ).fetchall():
        value = _to_float(r["rate"]) * (_to_float(r["quantity"], 1.0) or 1.0)
        if not r["advance_received"]:
            advance_due += value * advance_pct / 100
            advance_lines += 1
        if r["dispatched"]:
            balance_due += value * (100 - advance_pct) / 100
            balance_lines += 1

    overdue_orders = sorted((o for o in orders if o["overdue"]), key=lambda o: o["row"]["delivery_date"] or "")
    overdue_unpaid = 0.0
    for r in db.execute(
        """SELECT i.rate, i.quantity, i.advance_received FROM enquiry_items i
           JOIN enquiries e ON e.id = i.enquiry_id
           WHERE i.confirmed = 1 AND i.balance_received = 0
           AND e.delivery_date IS NOT NULL AND e.delivery_date != '' AND e.delivery_date < ?""",
        (today.isoformat(),),
    ).fetchall():
        value = _to_float(r["rate"]) * (_to_float(r["quantity"], 1.0) or 1.0)
        overdue_unpaid += value * (100 - advance_pct) / 100 if r["advance_received"] else value

    # ---- "In this period": enquiries and sales, filtered by Enquiry Date ----
    if period == "custom" and custom_from and custom_to:
        date_clause = "WHERE e.enquiry_date BETWEEN ? AND ?"
        date_params = (custom_from, custom_to)
        period_label = f"{fdate(custom_from)} to {fdate(custom_to)}"
    else:
        if period not in PERIODS:
            period = "month"
        date_from, date_to = _period_range(period, today)
        period_label = PERIODS[period]
        if date_from:
            date_clause = "WHERE e.enquiry_date BETWEEN ? AND ?"
            date_params = (date_from.isoformat(), date_to.isoformat())
        else:
            date_clause = ""
            date_params = ()
    and_or_where = " AND" if date_clause else "WHERE"

    total_enquiries = db.execute(
        f"SELECT COUNT(*) c FROM enquiries e {date_clause}", date_params
    ).fetchone()["c"]
    confirmed_count = db.execute(
        f"""SELECT COUNT(DISTINCT e.id) c FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
            {date_clause}{and_or_where} i.confirmed = 1""",
        date_params,
    ).fetchone()["c"]
    confirmed_value = db.execute(
        f"""SELECT COALESCE(SUM(i.rate * i.quantity), 0) v FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
            {date_clause}{and_or_where} i.confirmed = 1""",
        date_params,
    ).fetchone()["v"]
    conversion_rate = round(100 * confirmed_count / total_enquiries, 1) if total_enquiries else 0

    per_enquiry_totals = db.execute(
        f"""SELECT SUM(i.rate * i.quantity) total FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
            {date_clause} GROUP BY e.id""",
        date_params,
    ).fetchall()
    totals = [r["total"] for r in per_enquiry_totals if r["total"] is not None]
    avg_quote_value = round(sum(totals) / len(totals), 2) if totals else 0

    by_category = db.execute(
        f"""SELECT COALESCE(NULLIF(TRIM(i.product_category), ''), 'Uncategorized') cat, COUNT(*) c
            FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id
            {date_clause} GROUP BY cat ORDER BY c DESC LIMIT 8""",
        date_params,
    ).fetchall()
    max_cat = max([r["c"] for r in by_category], default=1)

    stats = {
        "total_enquiries": total_enquiries,
        "confirmed_count": confirmed_count,
        "confirmed_value": round(confirmed_value, 2),
        "conversion_rate": conversion_rate,
        "avg_quote_value": avg_quote_value,
        "advance_due": round(advance_due, 2), "advance_lines": advance_lines,
        "balance_due": round(balance_due, 2), "balance_lines": balance_lines,
        "overdue_count": len(overdue_orders), "overdue_unpaid": round(overdue_unpaid, 2),
    }
    return render_template(
        "dashboard.html", stats=stats, stages=stages, active_count=active_count,
        overdue_orders=overdue_orders[:6], by_category=by_category, max_cat=max_cat,
        period=period, periods=PERIODS, period_label=period_label,
        custom_from=custom_from, custom_to=custom_to,
    )


# ---------------------------------------------------------------------------
# Settings (admin only)
# ---------------------------------------------------------------------------

@app.route("/settings", methods=["GET", "POST"])
@login_required
@admin_required
def settings_page():
    db = get_db()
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
        for key in DEFAULT_SETTINGS.keys():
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

@app.route("/masters/customers")
@login_required
def masters_customers():
    db = get_db()
    q = request.args.get("q", "").strip()
    query = """
        SELECT c.*, i.name as industry_name,
               COUNT(DISTINCT e.id) as enquiry_count,
               COUNT(DISTINCT CASE WHEN ei.confirmed=1 THEN ei.id END) as confirmed_item_count
        FROM customers c
        LEFT JOIN industries i ON i.id = c.industry_id
        LEFT JOIN enquiries e ON e.customer_id = c.id
        LEFT JOIN enquiry_items ei ON ei.enquiry_id = e.id
    """
    if q:
        query += " WHERE c.company_name LIKE ? OR c.contact_person LIKE ?"
        query += " GROUP BY c.id ORDER BY c.company_name"
        customers = db.execute(query, (f"%{q}%", f"%{q}%")).fetchall()
    else:
        query += " GROUP BY c.id ORDER BY c.company_name"
        customers = db.execute(query).fetchall()
    industries = db.execute("SELECT * FROM industries WHERE is_active=1 ORDER BY name").fetchall()
    return render_template("masters_customers.html", customers=customers, industries=industries, q=q)


@app.route("/masters/customers/<int:cid>")
@login_required
def masters_customer_profile(cid):
    db = get_db()
    customer = db.execute(
        "SELECT c.*, i.name as industry_name FROM customers c LEFT JOIN industries i ON i.id=c.industry_id WHERE c.id=?",
        (cid,)
    ).fetchone()
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("masters_customers"))
    aliases = db.execute("SELECT * FROM customer_aliases WHERE customer_id=?", (cid,)).fetchall()
    enquiries = db.execute("SELECT * FROM enquiries WHERE customer_id=? ORDER BY enquiry_date DESC", (cid,)).fetchall()
    enquiry_ids = [e["id"] for e in enquiries]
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
            _to_float(i["rate"]) * _to_float(i["quantity"], 1.0)
            for i in confirmed_items
        )
    industries = db.execute("SELECT * FROM industries WHERE is_active=1 ORDER BY name").fetchall()
    return render_template(
        "masters_customer_profile.html",
        customer=customer, aliases=aliases, enquiries=enquiries,
        confirmed_items=confirmed_items, confirmed_value=confirmed_value,
        industries=industries,
    )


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

init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
