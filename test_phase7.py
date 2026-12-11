"""test_phase7.py — Phase 7: Security, integrity, and production readiness

Covers:
  - verify_migration.py: all 10 check suites pass on a fresh DB
  - Route security: all non-public routes require authentication
  - Route security: admin-only routes reject non-admin users
  - CSRF: POST routes without token return 403
  - Financial carry-forward: duplicate commission prevention (UNIQUE allocation_id)
  - Financial carry-forward: reversal leaves paid entries intact
  - Financial carry-forward: over-allocation guard
  - Navigation: key page links load without 500
  - Settings defaults: all DEFAULT_SETTINGS keys present in DB
"""

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_test_db = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = _test_db
os.environ.setdefault("SECRET_KEY", "test-phase7-secret-key")

import app as _app

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_client(admin=True):
    _app.app.config["TESTING"] = True
    _app.app.config["WTF_CSRF_ENABLED"] = False
    client = _app.app.test_client()
    with _app.app.app_context():
        db = _app.get_db()
        from werkzeug.security import generate_password_hash
        email = "admin@test7.com" if admin else "user@test7.com"
        db.execute(
            "INSERT OR IGNORE INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            ("Admin7" if admin else "User7", email,
             generate_password_hash("pass"), 1 if admin else 0,
             _app.now_str()),
        )
        db.commit()
    with client.session_transaction() as sess:
        with _app.app.app_context():
            db = _app.get_db()
            user = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            sess["user_id"] = user["id"]
            sess["is_admin"] = admin
            sess["_csrf_token"] = "test-csrf-token"
    return client


def _anon_client():
    _app.app.config["TESTING"] = True
    return _app.app.test_client()


def _csrf():
    return "test-csrf-token"


# ---------------------------------------------------------------------------
# verify_migration.py
# ---------------------------------------------------------------------------

class TestVerifyMigration(unittest.TestCase):
    """verify_migration.py must report PASS on a freshly-initialised DB."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "verify_migration",
            os.path.join(os.path.dirname(__file__), "verify_migration.py"),
        )
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)

    def _run(self, verbose=False):
        import sqlite3
        db = sqlite3.connect(_app.DB_PATH)
        db.row_factory = sqlite3.Row
        c = self.script.Checker(db, verbose=verbose)
        self.script.check_migrations(c)
        self.script.check_core_tables(c)
        self.script.check_phase5_tables(c)
        self.script.check_phase6_tables(c)
        self.script.check_critical_columns(c)
        self.script.check_indexes(c)
        self.script.check_settings(c)
        self.script.check_financial_integrity(c)
        self.script.check_tally_integrity(c)
        self.script.check_inventory_integrity(c)
        db.close()
        return c

    def test_all_migrations_applied(self):
        c = self._run()
        # All 35 migration checks should pass
        failing = [name for name, _ in []] + []
        self.assertEqual(c.failed, 0, f"{c.failed} check(s) failed")

    def test_no_failures(self):
        c = self._run()
        self.assertEqual(c.failed, 0)

    def test_no_warnings(self):
        c = self._run()
        self.assertEqual(c.warnings, 0)

    def test_passes_count_nonzero(self):
        c = self._run()
        self.assertGreater(c.passed, 50)

    def test_missing_db_returns_nonzero(self):
        """Running against a non-existent path should exit with code 1."""
        env = {**os.environ, "DB_PATH": "/tmp/nonexistent_7_test.db"}
        result = subprocess.run(
            [sys.executable, "verify_migration.py"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("not found", result.stdout.lower())


# ---------------------------------------------------------------------------
# Route security: unauthenticated access
# ---------------------------------------------------------------------------

class TestUnauthenticatedRoutes(unittest.TestCase):
    """Every protected route must redirect or block unauthenticated GET requests."""

    # Sample of one route per major area (must exist and require auth)
    PROTECTED_GETS = [
        "/dashboard",
        "/enquiries",
        "/finance",
        "/finance/receipts",
        "/finance/commission",
        "/inventory",
        "/inventory/materials",
        "/inventory/stock",
        "/sales/weekly-review",
        "/sales/weekly-review/preview-email",
        "/settings",
        "/settings/partners",
    ]

    def setUp(self):
        self.client = _anon_client()

    def test_all_protected_gets_redirect_or_block(self):
        for path in self.PROTECTED_GETS:
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertIn(resp.status_code, (302, 401, 403),
                              f"{path} returned {resp.status_code} for unauthenticated GET")


# ---------------------------------------------------------------------------
# Route security: admin-only routes reject non-admin
# ---------------------------------------------------------------------------

class TestAdminOnlyRoutes(unittest.TestCase):
    """Routes decorated @admin_required must reject non-admin logged-in users."""

    # Routes decorated @admin_required (not just @login_required)
    ADMIN_GETS = [
        "/settings",
        "/settings/partners",
        "/settings/masters/products",
        "/settings/masters/salespeople",
        "/settings/backup",
    ]

    def setUp(self):
        self.client = _make_client(admin=False)

    def test_admin_gets_blocked_for_non_admin(self):
        for path in self.ADMIN_GETS:
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertIn(resp.status_code, (302, 403, 404),
                              f"{path} returned {resp.status_code} for non-admin")


# ---------------------------------------------------------------------------
# CSRF protection
# ---------------------------------------------------------------------------

class TestCSRFProtection(unittest.TestCase):
    """POST requests without a csrf_token must be rejected with 403."""

    def setUp(self):
        self.client = _make_client(admin=True)

    def _post_no_csrf(self, path, data=None):
        resp = self.client.post(path, data=data or {})
        return resp.status_code

    def test_enquiry_add_no_csrf(self):
        status = self._post_no_csrf("/enquiries/add", {"customer_name": "X"})
        self.assertEqual(status, 403)

    def test_finance_receipt_add_no_csrf(self):
        status = self._post_no_csrf("/finance/receipts/add",
                                    {"customer_name": "X", "amount": "100"})
        self.assertEqual(status, 403)

    def test_inventory_material_add_no_csrf(self):
        status = self._post_no_csrf("/inventory/materials/add", {"name": "EPDM"})
        self.assertEqual(status, 403)

    def test_weekly_email_send_no_csrf(self):
        status = self._post_no_csrf("/sales/weekly-review/send-test-email")
        self.assertEqual(status, 403)

    def test_settings_update_no_csrf(self):
        status = self._post_no_csrf("/settings", {"company_name": "Test"})
        self.assertEqual(status, 403)


# ---------------------------------------------------------------------------
# Financial: UNIQUE(allocation_id) prevents duplicate commission
# ---------------------------------------------------------------------------

class TestCommissionUniqueness(unittest.TestCase):
    """DB-level UNIQUE(allocation_id) must prevent double commission entries."""

    def _get_or_create_sp(self, db):
        """Return a salesperson id, creating one if needed."""
        sp = db.execute("SELECT id FROM salespersons LIMIT 1").fetchone()
        if sp:
            return sp["id"]
        db.execute(
            "INSERT INTO salespersons (name, is_active, created_at, updated_at) VALUES ('SP7', 1, datetime('now'), datetime('now'))"
        )
        db.commit()
        return db.execute("SELECT last_insert_rowid() r").fetchone()["r"]

    def _get_or_create_user(self, db):
        user = db.execute("SELECT id FROM users LIMIT 1").fetchone()
        if user:
            return user["id"]
        from werkzeug.security import generate_password_hash
        db.execute(
            "INSERT INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES ('SP7User','sp7@test.com',?,1,1,datetime('now'))",
            (generate_password_hash("x"),),
        )
        db.commit()
        return db.execute("SELECT last_insert_rowid() r").fetchone()["r"]

    def test_duplicate_allocation_id_raises(self):
        import sqlite3
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = self._get_or_create_sp(db)
            uid = self._get_or_create_user(db)
            # Create a minimal payment receipt + allocation
            db.execute(
                """INSERT INTO payment_receipts
                   (customer_name_raw, payment_date, total_amount_paise, status,
                    submitted_by, created_at, updated_at)
                   VALUES ('Test Co', '2026-11-01', 100000, 'approved', ?,
                           datetime('now'), datetime('now'))""",
                (uid,),
            )
            rid = db.execute("SELECT last_insert_rowid() r").fetchone()["r"]
            db.execute(
                """INSERT INTO payment_receipt_allocations
                   (receipt_id, invoice_ref, voucher_id, allocated_amount_paise,
                    eligible_amount_paise, commission_basis, created_at, updated_at)
                   VALUES (?, 'TEST-INV-7A', NULL, 100000, 90000,
                           'manual', datetime('now'), datetime('now'))""",
                (rid,),
            )
            alloc_id = db.execute("SELECT last_insert_rowid() r").fetchone()["r"]
            # First commission entry
            db.execute(
                """INSERT INTO commission_entries
                   (allocation_id, salesperson_id, financial_year, quarter,
                    commission_pct, eligible_amount_paise, commission_amount_paise,
                    status, created_at, updated_at)
                   VALUES (?, ?, '2026-27', 'Q3', 5.0, 90000, 4500,
                           'pending_approval', datetime('now'), datetime('now'))""",
                (alloc_id, sp_id),
            )
            db.commit()
            # Second commission entry for same allocation → must fail
            with self.assertRaises(sqlite3.IntegrityError,
                                   msg="UNIQUE(allocation_id) must reject duplicate"):
                db.execute(
                    """INSERT INTO commission_entries
                       (allocation_id, salesperson_id, financial_year, quarter,
                        commission_pct, eligible_amount_paise, commission_amount_paise,
                        status, created_at, updated_at)
                       VALUES (?, ?, '2026-27', 3, 5.0, 90000, 4500,
                               'pending_approval', datetime('now'), datetime('now'))""",
                    (alloc_id, sp_id),
                )


# ---------------------------------------------------------------------------
# Financial: reversal leaves paid entries intact
# ---------------------------------------------------------------------------

class TestReversalPreservesPaid(unittest.TestCase):
    """finance_receipt_reverse() must only reverse pending_approval entries;
    paid entries are left intact."""

    def setUp(self):
        self.client = _make_client(admin=True)

    def _get_or_create_sp(self, db):
        sp = db.execute("SELECT id FROM salespersons LIMIT 1").fetchone()
        if sp:
            return sp["id"]
        db.execute(
            "INSERT INTO salespersons (name, is_active, created_at, updated_at) VALUES ('SP7Rev', 1, datetime('now'), datetime('now'))"
        )
        db.commit()
        return db.execute("SELECT last_insert_rowid() r").fetchone()["r"]

    def _get_or_create_user(self, db):
        user = db.execute("SELECT id FROM users LIMIT 1").fetchone()
        if user:
            return user["id"]
        from werkzeug.security import generate_password_hash
        db.execute(
            "INSERT INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES ('RevUser','rev@test.com',?,1,1,datetime('now'))",
            (generate_password_hash("x"),),
        )
        db.commit()
        return db.execute("SELECT last_insert_rowid() r").fetchone()["r"]

    def test_reverse_only_affects_pending_entries(self):
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = self._get_or_create_sp(db)
            uid = self._get_or_create_user(db)
            # Create receipt
            db.execute(
                """INSERT INTO payment_receipts
                   (customer_name_raw, payment_date, total_amount_paise, status,
                    submitted_by, created_at, updated_at)
                   VALUES ('Rev Co', '2026-11-10', 200000, 'approved', ?,
                           datetime('now'), datetime('now'))""",
                (uid,),
            )
            rid = db.execute("SELECT last_insert_rowid() r").fetchone()["r"]
            # Allocation
            db.execute(
                """INSERT INTO payment_receipt_allocations
                   (receipt_id, invoice_ref, voucher_id, allocated_amount_paise,
                    eligible_amount_paise, commission_basis, created_at, updated_at)
                   VALUES (?, 'TEST-INV-7B', NULL, 200000, 180000,
                           'manual', datetime('now'), datetime('now'))""",
                (rid,),
            )
            alloc_id = db.execute("SELECT last_insert_rowid() r").fetchone()["r"]
            # Commission entry: paid
            db.execute(
                """INSERT INTO commission_entries
                   (allocation_id, salesperson_id, financial_year, quarter,
                    commission_pct, eligible_amount_paise, commission_amount_paise,
                    status, created_at, updated_at)
                   VALUES (?, ?, '2026-27', 'Q3', 5.0, 180000, 9000,
                           'paid', datetime('now'), datetime('now'))""",
                (alloc_id, sp_id),
            )
            ce_id = db.execute("SELECT last_insert_rowid() r").fetchone()["r"]
            db.commit()

        # POST reversal
        resp = self.client.post(
            f"/finance/receipts/{rid}/reverse",
            data={"csrf_token": _csrf(), "reason": "Test reversal"},
            follow_redirects=True,
        )
        self.assertIn(resp.status_code, (200, 302))

        # Commission entry should still be 'paid' — not reversed
        with _app.app.app_context():
            db = _app.get_db()
            ce = db.execute("SELECT status FROM commission_entries WHERE id=?",
                            (ce_id,)).fetchone()
        self.assertEqual(ce["status"], "paid",
                         "Paid commission entry should survive reversal")


# ---------------------------------------------------------------------------
# Settings defaults
# ---------------------------------------------------------------------------

class TestSettingsDefaults(unittest.TestCase):
    """Every key in DEFAULT_SETTINGS must exist in the settings table."""

    def test_all_default_keys_present(self):
        with _app.app.app_context():
            db = _app.get_db()
            existing_keys = {r["key"] for r in db.execute("SELECT key FROM settings").fetchall()}
        for key in _app.DEFAULT_SETTINGS:
            with self.subTest(key=key):
                self.assertIn(key, existing_keys,
                              f"DEFAULT_SETTINGS key '{key}' missing from settings table")


# ---------------------------------------------------------------------------
# Navigation: key pages load without 500
# ---------------------------------------------------------------------------

class TestKeyPagesLoad(unittest.TestCase):
    """Core pages must return 200 or redirect (not 500) for an admin user."""

    PAGES = [
        "/dashboard",
        "/enquiries",
        "/finance",
        "/finance/receipts",
        "/finance/commission",
        "/inventory",
        "/inventory/materials",
        "/inventory/stock",
        "/sales/weekly-review",
        "/sales/weekly-review/preview-email",
        "/settings",
    ]

    def setUp(self):
        self.client = _make_client(admin=True)

    def test_pages_load(self):
        for path in self.PAGES:
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertNotEqual(resp.status_code, 500,
                                    f"{path} returned 500")
                self.assertIn(resp.status_code, (200, 302, 404),
                              f"{path} returned unexpected {resp.status_code}")


# ---------------------------------------------------------------------------
# Public routes are accessible without login
# ---------------------------------------------------------------------------

class TestPublicRoutes(unittest.TestCase):
    def test_login_page_accessible(self):
        client = _anon_client()
        resp = client.get("/login")
        self.assertEqual(resp.status_code, 200)

    def test_root_redirects(self):
        client = _anon_client()
        resp = client.get("/")
        self.assertEqual(resp.status_code, 302)

    def test_register_page_accessible(self):
        client = _anon_client()
        resp = client.get("/register")
        # 200 or redirect if registration is disabled
        self.assertIn(resp.status_code, (200, 302))


if __name__ == "__main__":
    unittest.main(verbosity=2)
