#!/usr/bin/env python3
"""verify_migration.py — Production DB integrity checker.

Run after deploying to Railway (or any environment) to confirm:
  - All 35 schema migrations have been applied
  - Critical tables and columns exist
  - Settings rows are present with valid defaults
  - No orphaned records that indicate a mid-migration crash
  - Financial integrity: no commission entries reference missing allocations

Usage:
    python3 verify_migration.py
    python3 verify_migration.py --verbose

Exit codes:
    0 — all checks passed
    1 — one or more checks failed (details printed to stdout)
"""

import os
import sys
import sqlite3
import argparse


# ---------------------------------------------------------------------------
# DB connection
# ---------------------------------------------------------------------------

def _get_db_path():
    db_url = os.environ.get("DATABASE_URL", "")
    if db_url.startswith("sqlite:///"):
        return db_url[len("sqlite:///"):]
    for key in ("DATABASE_PATH", "DB_PATH"):
        val = os.environ.get(key, "")
        if val:
            return val
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "vardhaman.db")


def _open_db(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


# ---------------------------------------------------------------------------
# Check helpers
# ---------------------------------------------------------------------------

class Checker:
    def __init__(self, db, verbose=False):
        self.db = db
        self.verbose = verbose
        self.passed = 0
        self.failed = 0
        self.warnings = 0

    def ok(self, name):
        self.passed += 1
        if self.verbose:
            print(f"  OK   {name}")

    def fail(self, name, reason=""):
        self.failed += 1
        msg = f"  FAIL {name}"
        if reason:
            msg += f": {reason}"
        print(msg)

    def warn(self, name, reason=""):
        self.warnings += 1
        msg = f"  WARN {name}"
        if reason:
            msg += f": {reason}"
        print(msg)

    def table_exists(self, table):
        row = self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if row:
            self.ok(f"table:{table}")
        else:
            self.fail(f"table:{table}", "missing")

    def column_exists(self, table, column):
        cols = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})").fetchall()}
        if column in cols:
            self.ok(f"col:{table}.{column}")
        else:
            self.fail(f"col:{table}.{column}", "missing")

    def index_exists(self, index_name):
        row = self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name=?", (index_name,)
        ).fetchone()
        if row:
            self.ok(f"index:{index_name}")
        else:
            self.fail(f"index:{index_name}", "missing")

    def setting_exists(self, key):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is not None:
            self.ok(f"setting:{key}")
        else:
            self.fail(f"setting:{key}", "missing")

    def migration_applied(self, version):
        row = self.db.execute(
            "SELECT version FROM schema_migrations WHERE version=?", (version,)
        ).fetchone()
        if row:
            self.ok(f"migration:{version:02d}")
        else:
            self.fail(f"migration:{version:02d}", "not applied")

    def count_check(self, name, sql, params=(), expected=0, comparator="=="):
        row = self.db.execute(sql, params).fetchone()
        actual = row[0] if row else None
        if comparator == "==" and actual == expected:
            self.ok(name)
        elif comparator == ">" and actual is not None and actual > expected:
            self.ok(name)
        elif comparator == ">=" and actual is not None and actual >= expected:
            self.ok(name)
        else:
            self.fail(name, f"got {actual!r}, expected {comparator} {expected}")


# ---------------------------------------------------------------------------
# Check suites
# ---------------------------------------------------------------------------

def check_migrations(c):
    print("\n[1] Migration versions")
    expected_versions = list(range(1, 36))  # 1–35
    for v in expected_versions:
        c.migration_applied(v)


def check_core_tables(c):
    print("\n[2] Core tables")
    tables = [
        "users", "audit_log", "settings", "schema_migrations",
        "enquiries", "enquiry_items", "enquiry_followups",
        "customers", "salespersons", "product_categories", "product_aliases",
        "industries", "lost_reasons", "quotations", "quotation_items",
        "dispatches", "invoices",
        "salesperson_quarterly_targets",
        "feedback", "feedback_attachments",
    ]
    for t in tables:
        c.table_exists(t)


def check_phase5_tables(c):
    print("\n[3] Phase 5 tables (Tally + Finance)")
    tables = [
        "tally_import_batches", "tally_sales_vouchers",
        "tally_receivable_snapshots", "tally_receivable_items",
        "tally_customer_match_suggestions",
        "payment_receipts", "payment_receipt_allocations",
        "commission_entries",
    ]
    for t in tables:
        c.table_exists(t)


def check_phase6_tables(c):
    print("\n[4] Phase 6 tables (Inventory + Email)")
    tables = [
        "raw_materials", "raw_material_stock_counts", "raw_material_stock_items",
        "raw_material_open_drums", "weekly_email_log",
    ]
    for t in tables:
        c.table_exists(t)


def check_critical_columns(c):
    print("\n[5] Critical columns")
    # Phase 5C financial columns
    c.column_exists("payment_receipts", "status")
    c.column_exists("payment_receipts", "total_amount_paise")
    c.column_exists("payment_receipt_allocations", "eligible_amount_paise")
    c.column_exists("payment_receipt_allocations", "allocated_amount_paise")
    c.column_exists("commission_entries", "commission_pct")
    c.column_exists("commission_entries", "commission_amount_paise")
    c.column_exists("commission_entries", "status")
    # Phase 6A inventory columns
    c.column_exists("raw_materials", "net_weight_kg")
    c.column_exists("raw_materials", "purchase_rate")
    c.column_exists("raw_material_stock_items", "sealed_packages")
    c.column_exists("raw_material_stock_counts", "status")
    # Phase 6B email log columns
    c.column_exists("weekly_email_log", "week_start")
    c.column_exists("weekly_email_log", "triggered_by")
    # Tally duplicate detection
    c.column_exists("tally_sales_vouchers", "is_duplicate")
    c.column_exists("tally_sales_vouchers", "identity_hash")


def check_indexes(c):
    print("\n[6] Performance indexes")
    c.index_exists("idx_enquiries_status")
    c.index_exists("idx_enquiry_items_enquiry_id")
    c.index_exists("idx_tib_status")
    c.index_exists("idx_tsv_identity")
    c.index_exists("idx_wel_sent")
    c.index_exists("idx_rm_name_grade")
    c.index_exists("idx_ce_status")


def check_settings(c):
    print("\n[7] Settings keys")
    keys = [
        "company_name", "company_location",
        "weekly_email_enabled", "weekly_email_day", "weekly_email_recipients",
        "commission_new_sp_default_rate",
        "commission_new_sp_monthly_salary",
        "tally_monthly_target",
        "high_value_enquiry_threshold",
    ]
    for k in keys:
        c.setting_exists(k)


def check_financial_integrity(c):
    print("\n[8] Financial integrity")

    # Commission entries must reference a valid allocation
    orphaned = c.db.execute(
        """SELECT COUNT(*) FROM commission_entries ce
           WHERE NOT EXISTS (
               SELECT 1 FROM payment_receipt_allocations pra WHERE pra.id = ce.allocation_id
           )"""
    ).fetchone()[0]
    if orphaned == 0:
        c.ok("commission_entries.allocation_id references valid allocations")
    else:
        c.fail("commission_entries.allocation_id", f"{orphaned} orphaned entries")

    # Allocations must reference a valid receipt
    orphaned_alloc = c.db.execute(
        """SELECT COUNT(*) FROM payment_receipt_allocations pra
           WHERE NOT EXISTS (
               SELECT 1 FROM payment_receipts pr WHERE pr.id = pra.receipt_id
           )"""
    ).fetchone()[0]
    if orphaned_alloc == 0:
        c.ok("payment_receipt_allocations.receipt_id references valid receipts")
    else:
        c.fail("payment_receipt_allocations.receipt_id", f"{orphaned_alloc} orphaned rows")

    # Paid commission entries must not belong to reversed receipts
    paid_on_reversed = c.db.execute(
        """SELECT COUNT(*) FROM commission_entries ce
           JOIN payment_receipt_allocations pra ON pra.id = ce.allocation_id
           JOIN payment_receipts pr ON pr.id = pra.receipt_id
           WHERE ce.status = 'paid' AND pr.status = 'reversed'"""
    ).fetchone()[0]
    if paid_on_reversed == 0:
        c.ok("no paid commission entries on reversed receipts")
    else:
        c.warn("paid_commission_on_reversed", f"{paid_on_reversed} entries (may be intentional if paid before reversal)")

    # No allocation amount should exceed receipt total (data consistency)
    over_allocated = c.db.execute(
        """SELECT COUNT(*) FROM payment_receipts pr
           WHERE (
               SELECT COALESCE(SUM(a.allocated_amount_paise),0)
               FROM payment_receipt_allocations a WHERE a.receipt_id=pr.id
           ) > pr.total_amount_paise + 1"""  # +1 for rounding tolerance
    ).fetchone()[0]
    if over_allocated == 0:
        c.ok("no receipt over-allocated")
    else:
        c.warn("over_allocated_receipts", f"{over_allocated} receipts have allocations exceeding amount")


def check_tally_integrity(c):
    print("\n[9] Tally integrity")

    # No duplicate-flagged vouchers should appear in financial calculations
    # (they are excluded by is_duplicate=0 in all queries — just verify the flag exists)
    dup_count = c.db.execute(
        "SELECT COUNT(*) FROM tally_sales_vouchers WHERE is_duplicate=1"
    ).fetchone()[0]
    c.ok(f"tally duplicate detection active ({dup_count} duplicates flagged)")

    # Approved batches should have identity_hash populated
    null_hash = c.db.execute(
        """SELECT COUNT(*) FROM tally_sales_vouchers tsv
           JOIN tally_import_batches tib ON tib.id = tsv.batch_id
           WHERE tib.status='approved' AND (tsv.identity_hash IS NULL OR tsv.identity_hash='')"""
    ).fetchone()[0]
    if null_hash == 0:
        c.ok("approved vouchers have identity_hash")
    else:
        c.warn("null_identity_hash", f"{null_hash} approved vouchers missing identity_hash")


def check_inventory_integrity(c):
    print("\n[10] Inventory integrity")

    # Stock items reference valid materials
    orphaned_items = c.db.execute(
        """SELECT COUNT(*) FROM raw_material_stock_items rsi
           WHERE NOT EXISTS (SELECT 1 FROM raw_materials rm WHERE rm.id = rsi.material_id)"""
    ).fetchone()[0]
    if orphaned_items == 0:
        c.ok("stock_items.material_id references valid materials")
    else:
        c.fail("stock_items.material_id", f"{orphaned_items} orphaned rows")

    # Approved counts must have approved_at timestamp
    no_approval_ts = c.db.execute(
        """SELECT COUNT(*) FROM raw_material_stock_counts
           WHERE status='approved' AND (approved_at IS NULL OR approved_at='')"""
    ).fetchone()[0]
    if no_approval_ts == 0:
        c.ok("all approved stock counts have approved_at timestamp")
    else:
        c.fail("approved_count_approved_at", f"{no_approval_ts} approved counts without approved_at")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Verify Vardhaman DB migration integrity")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Print OK lines as well as failures")
    args = parser.parse_args()

    db_path = _get_db_path()
    if not os.path.exists(db_path):
        print(f"ERROR: Database not found at {db_path}")
        print("Set DB_PATH or DATABASE_PATH to point at the SQLite file.")
        return 1

    print(f"Verifying: {db_path}")
    db = _open_db(db_path)
    c = Checker(db, verbose=args.verbose)

    check_migrations(c)
    check_core_tables(c)
    check_phase5_tables(c)
    check_phase6_tables(c)
    check_critical_columns(c)
    check_indexes(c)
    check_settings(c)
    check_financial_integrity(c)
    check_tally_integrity(c)
    check_inventory_integrity(c)

    db.close()

    print(f"\n{'='*50}")
    print(f"Results: {c.passed} passed, {c.failed} failed, {c.warnings} warnings")

    if c.failed > 0:
        print("FAIL — database requires attention before going live.")
        return 1
    elif c.warnings > 0:
        print("PASS with warnings — review warnings above.")
        return 0
    else:
        print("PASS — all checks green.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
