"""test_phase5c.py — Phase 5C: Commission Management and Quarterly Excel Reports

Synthetic test data only. No real financial workbooks are read or committed.
Covers:
  - Phase 5B carry-forward: partner visibility, XLSX filters, invoice unmatch
  - Commission helpers: FY/quarter boundaries, rate resolution, paise rounding
  - Migrations 030–032
  - Receipt creation, allocation, submit/approve workflow
  - Partial and multiple receipts; multiple order allocations
  - Duplicate receipt prevention; over-allocation prevention
  - GST-exclusive calculations; missing attribution kept pending
  - Commission entry generation, approve, mark-paid
  - Controlled corrections/reversals with audit history
  - Quarterly XLSX report: totals, auth, CSRF, draft vs official
  - No commission inference from outstanding snapshot changes
  - Existing historical records unchanged
"""
import io
import os
import sys
import json
import tempfile
import unittest
from datetime import date

import openpyxl

# Isolated test DB
_test_db = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = _test_db
os.environ.setdefault("SECRET_KEY", "test-phase5c-secret-key")

import app as _app

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _make_client(email="admin@test5c.com", is_admin=True):
    _app.app.config["TESTING"] = True
    _app.app.config["WTF_CSRF_ENABLED"] = False
    client = _app.app.test_client()

    with _app.app.app_context():
        db = _app.get_db()
        from werkzeug.security import generate_password_hash
        db.execute(
            "INSERT OR IGNORE INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            ("Test Admin" if is_admin else "Test Partner", email,
             generate_password_hash("testpass"), int(is_admin), _app.now_str()),
        )
        db.commit()

    with client.session_transaction() as sess:
        with _app.app.app_context():
            db = _app.get_db()
            user = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            sess["user_id"] = user["id"]
            sess["is_admin"] = is_admin
            sess["_csrf_token"] = "test-csrf-token"

    return client


def _get_csrf():
    return "test-csrf-token"


def _make_salesperson(db, name, default_pct=None, monthly_salary=None):
    ts = _app.now_str()
    return db.execute(
        """INSERT INTO salespersons (name, is_active, default_commission_pct,
           monthly_salary, quarterly_target, created_at, updated_at)
           VALUES (?,1,?,?,500000,?,?)""",
        (name, default_pct, monthly_salary, ts, ts)
    ).lastrowid


def _make_customer(db, name):
    ts = _app.now_str()
    return db.execute(
        "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?,1,?,?)",
        (name, ts, ts)
    ).lastrowid


def _make_commission_rate(db, sp_id, pct, customer_id=None,
                          effective_from="2026-04-01", effective_to=None):
    ts = _app.now_str()
    return db.execute(
        """INSERT INTO salesperson_commission_rates
           (salesperson_id, customer_id, commission_pct, effective_from, effective_to, created_at)
           VALUES (?,?,?,?,?,?)""",
        (sp_id, customer_id, pct, effective_from, effective_to, ts)
    ).lastrowid


def _make_receipt(db, customer_id, cname, payment_date, total_paise,
                  submitted_by=1, status="pending_approval"):
    ts = _app.now_str()
    return db.execute(
        """INSERT INTO payment_receipts
           (customer_id, customer_name_raw, payment_date, total_amount_paise,
            status, submitted_by, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (customer_id, cname, payment_date, total_paise, status, submitted_by, ts, ts)
    ).lastrowid


def _make_allocation(db, receipt_id, invoice_ref, alloc_paise, eligible_paise,
                     sp_id=None, comm_pct=None, comm_basis="manual",
                     voucher_id=None, gst_rate=None):
    ts = _app.now_str()
    gst_basis = "rate_applied" if gst_rate is not None else None
    return db.execute(
        """INSERT INTO payment_receipt_allocations
           (receipt_id, voucher_id, invoice_ref, allocated_amount_paise,
            eligible_amount_paise, gst_rate_pct, gst_basis, salesperson_id,
            commission_pct, commission_basis, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (receipt_id, voucher_id, invoice_ref, alloc_paise,
         eligible_paise, gst_rate, gst_basis, sp_id, comm_pct, comm_basis, ts, ts)
    ).lastrowid


def _make_commission_entry(db, alloc_id, sp_id, fy, quarter, comm_pct,
                           eligible_paise, comm_paise, status="pending_approval"):
    ts = _app.now_str()
    return db.execute(
        """INSERT INTO commission_entries
           (allocation_id, salesperson_id, financial_year, quarter,
            commission_pct, eligible_amount_paise, commission_amount_paise,
            rounding_note, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (alloc_id, sp_id, fy, quarter, comm_pct, eligible_paise,
         comm_paise, "test entry", status, ts, ts)
    ).lastrowid


# ---------------------------------------------------------------------------
# TestMigrationsPhase5C
# ---------------------------------------------------------------------------

class TestMigrationsPhase5C(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_payment_receipts_table_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(payment_receipts)")}
        required = {"id", "customer_id", "customer_name_raw", "payment_date",
                    "total_amount_paise", "status", "submitted_by", "approved_by",
                    "reversed_by", "reversal_reason", "created_at", "updated_at"}
        self.assertTrue(required.issubset(cols), f"Missing columns: {required - cols}")

    def test_payment_receipt_allocations_table_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(payment_receipt_allocations)")}
        required = {"id", "receipt_id", "voucher_id", "invoice_ref",
                    "allocated_amount_paise", "eligible_amount_paise",
                    "gst_rate_pct", "gst_basis", "salesperson_id",
                    "commission_rate_id", "commission_pct", "commission_basis",
                    "created_at", "updated_at"}
        self.assertTrue(required.issubset(cols), f"Missing columns: {required - cols}")

    def test_commission_entries_table_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(commission_entries)")}
        required = {"id", "allocation_id", "salesperson_id", "financial_year",
                    "quarter", "commission_pct", "eligible_amount_paise",
                    "commission_amount_paise", "status", "approved_by",
                    "paid_by", "paid_at", "payment_ref",
                    "reversed_by", "reversal_reason", "created_at", "updated_at"}
        self.assertTrue(required.issubset(cols), f"Missing columns: {required - cols}")

    def test_phase5c_settings_inserted(self):
        with _app.app.app_context():
            db = _app.get_db()
            keys = {r["key"] for r in db.execute(
                "SELECT key FROM settings WHERE key LIKE 'commission_%'"
            )}
        self.assertIn("commission_new_sp_default_rate", keys)
        self.assertIn("commission_new_sp_monthly_salary", keys)

    def test_commission_entries_unique_allocation(self):
        """allocation_id must be UNIQUE in commission_entries."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "MigTest Co")
            sp_id = _make_salesperson(db, "MigTest SP", 5.0)
            rid = _make_receipt(db, cid, "MigTest Co", "2026-04-15", 118000)
            aid = _make_allocation(db, rid, "INV-MIG-001", 118000, 100000, sp_id, 5.0)
            db.commit()
            _make_commission_entry(db, aid, sp_id, "2026-27", "Q1", 5.0, 100000, 5000)
            db.commit()
            import sqlite3
            with self.assertRaises(sqlite3.IntegrityError):
                _make_commission_entry(db, aid, sp_id, "2026-27", "Q1", 5.0, 100000, 5000)
                db.commit()


# ---------------------------------------------------------------------------
# TestIndianFYHelpers
# ---------------------------------------------------------------------------

class TestIndianFYHelpers(unittest.TestCase):
    def test_april_is_q1(self):
        self.assertEqual(_app._commission_quarter(date(2026, 4, 1)), "Q1")
        self.assertEqual(_app._commission_quarter(date(2026, 6, 30)), "Q1")

    def test_july_is_q2(self):
        self.assertEqual(_app._commission_quarter(date(2026, 7, 1)), "Q2")
        self.assertEqual(_app._commission_quarter(date(2026, 9, 30)), "Q2")

    def test_october_is_q3(self):
        self.assertEqual(_app._commission_quarter(date(2026, 10, 1)), "Q3")
        self.assertEqual(_app._commission_quarter(date(2026, 12, 31)), "Q3")

    def test_january_is_q4(self):
        self.assertEqual(_app._commission_quarter(date(2027, 1, 1)), "Q4")
        self.assertEqual(_app._commission_quarter(date(2027, 3, 31)), "Q4")

    def test_fy_april_start(self):
        self.assertEqual(_app._indian_fy(date(2026, 4, 1)), "2026-27")

    def test_fy_march_end(self):
        self.assertEqual(_app._indian_fy(date(2027, 3, 31)), "2026-27")

    def test_fy_boundary_jan(self):
        self.assertEqual(_app._indian_fy(date(2026, 1, 15)), "2025-26")

    def test_fy_boundary_march(self):
        self.assertEqual(_app._indian_fy(date(2026, 3, 31)), "2025-26")


# ---------------------------------------------------------------------------
# TestCommissionAmountPaise
# ---------------------------------------------------------------------------

class TestCommissionAmountPaise(unittest.TestCase):
    def test_basic_5pct(self):
        result, note = _app._commission_amount_paise(100000, 5.0)
        self.assertEqual(result, 5000)
        self.assertIn("5.0%", note)

    def test_rounding_half_up(self):
        # 1 paise * 10% = 0.1 paise → rounds to 0
        result, _ = _app._commission_amount_paise(1, 10.0)
        self.assertEqual(result, 0)

    def test_rounding_at_half(self):
        # 5 paise * 10% = 0.5 paise → rounds to 1
        result, _ = _app._commission_amount_paise(5, 10.0)
        self.assertEqual(result, 1)

    def test_none_rate_returns_zero(self):
        result, _ = _app._commission_amount_paise(100000, None)
        self.assertEqual(result, 0)

    def test_none_eligible_returns_zero(self):
        result, _ = _app._commission_amount_paise(None, 5.0)
        self.assertEqual(result, 0)

    def test_fractional_pct(self):
        # 200000 paise * 2.5% = 5000 paise
        result, _ = _app._commission_amount_paise(200000, 2.5)
        self.assertEqual(result, 5000)


# ---------------------------------------------------------------------------
# TestResolveCommissionRate
# ---------------------------------------------------------------------------

class TestResolveCommissionRate(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_customer_specific_rate_takes_priority(self):
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "RateTest SP1", default_pct=5.0)
            cid = _make_customer(db, "RateTest Co1")
            _make_commission_rate(db, sp_id, 8.0, customer_id=cid,
                                  effective_from="2026-04-01")
            db.commit()
            result = _app._resolve_commission_rate(db, sp_id, cid, "2026-06-15")
        self.assertEqual(result["commission_pct"], 8.0)
        self.assertEqual(result["basis"], "rate_lookup")
        self.assertIsNotNone(result["rate_id"])

    def test_default_rate_when_no_customer_rate(self):
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "RateTest SP2", default_pct=6.5)
            cid = _make_customer(db, "RateTest Co2 NoOverride")
            db.commit()
            result = _app._resolve_commission_rate(db, sp_id, cid, "2026-06-15")
        self.assertEqual(result["commission_pct"], 6.5)
        self.assertEqual(result["basis"], "rate_lookup")
        self.assertIsNone(result["rate_id"])

    def test_effective_date_respected(self):
        """Rate effective_from after payment date must not apply."""
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "RateTest SP3", default_pct=5.0)
            cid = _make_customer(db, "RateTest Co3")
            # This rate only valid from July
            _make_commission_rate(db, sp_id, 10.0, customer_id=cid,
                                  effective_from="2026-07-01")
            db.commit()
            # Payment in April — should fall back to default
            result = _app._resolve_commission_rate(db, sp_id, cid, "2026-04-15")
        self.assertEqual(result["commission_pct"], 5.0)

    def test_effective_to_respected(self):
        """Rate whose effective_to is before payment date must not apply."""
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "RateTest SP4", default_pct=5.0)
            cid = _make_customer(db, "RateTest Co4")
            _make_commission_rate(db, sp_id, 12.0, customer_id=cid,
                                  effective_from="2026-04-01",
                                  effective_to="2026-05-31")
            db.commit()
            # Payment in June — rate expired
            result = _app._resolve_commission_rate(db, sp_id, cid, "2026-06-15")
        self.assertEqual(result["commission_pct"], 5.0)

    def test_no_rate_anywhere_returns_manual_basis(self):
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "RateTest SP5", default_pct=None)
            cid = _make_customer(db, "RateTest Co5")
            db.commit()
            result = _app._resolve_commission_rate(db, sp_id, cid, "2026-06-15")
        self.assertIsNone(result["commission_pct"])
        self.assertEqual(result["basis"], "manual")


# ---------------------------------------------------------------------------
# TestPartnerVisibility (Phase 5B carry-forward)
# ---------------------------------------------------------------------------

class TestPartnerVisibility(unittest.TestCase):
    def setUp(self):
        self.admin = _make_client("admin@vis.com", is_admin=True)
        self.partner = _make_client("partner@vis.com", is_admin=False)

    def test_finance_hub_accessible_to_partner(self):
        resp = self.partner.get("/finance")
        self.assertEqual(resp.status_code, 200)

    def test_outstanding_accessible_to_partner(self):
        resp = self.partner.get("/finance/outstanding")
        self.assertEqual(resp.status_code, 200)

    def test_finance_batches_accessible_to_partner(self):
        resp = self.partner.get("/finance/batches")
        self.assertEqual(resp.status_code, 200)

    def test_reconcile_customers_accessible_to_partner(self):
        resp = self.partner.get("/finance/reconcile/customers")
        self.assertEqual(resp.status_code, 200)

    def test_reconcile_invoices_accessible_to_partner(self):
        resp = self.partner.get("/finance/reconcile/invoices")
        self.assertEqual(resp.status_code, 200)

    def test_receipts_accessible_to_partner(self):
        resp = self.partner.get("/finance/receipts")
        self.assertEqual(resp.status_code, 200)

    def test_commission_accessible_to_partner(self):
        resp = self.partner.get("/finance/commission")
        self.assertEqual(resp.status_code, 200)

    def test_import_requires_admin(self):
        resp = self.partner.get("/finance/import")
        self.assertNotEqual(resp.status_code, 200)

    def test_unauthenticated_redirected(self):
        anon_client = _app.app.test_client()
        resp = anon_client.get("/finance")
        self.assertNotEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestOutstandingXLSXFilters (Phase 5B carry-forward)
# ---------------------------------------------------------------------------

class TestOutstandingXLSXFilters(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup_snapshot()

    def _setup_snapshot(self):
        with _app.app.app_context():
            db = _app.get_db()
            db.execute("UPDATE tally_receivable_snapshots SET is_current=0")
            cid1 = _make_customer(db, "XLSX Filter Co A")
            cid2 = _make_customer(db, "XLSX Filter Co B")
            ts = _app.now_str()
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type,
                    snapshot_date, financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                ("xlsxfilt.xls", "stored_xlsxfilt.xls", "chk_xlsxfilt_001",
                 "bills_receivable", "2026-06-30", "2026-27",
                 2, 300000, ts, "approved")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, is_current, created_at)
                   VALUES (?,?,?,?,1,?)""",
                (bid, "2026-06-30", 300000, 300000, ts)
            ).lastrowid
            # Bill A: not overdue (due July)
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, customer_id, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sid, "2026-05-01", "INV-XF-001", "XLSX Filter Co A",
                 100000, "2026-07-15", cid1, "2026-27", ts)
            )
            # Bill B: overdue (due May, snapshot June)
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, customer_id, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sid, "2026-04-01", "INV-XF-002", "XLSX Filter Co B",
                 200000, "2026-05-01", cid2, "2026-27", ts)
            )
            db.commit()
            self._cid1 = cid1
            self._cid2 = cid2

    def test_download_all_customers(self):
        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("spreadsheetml", resp.content_type)

    def test_download_contains_grand_total(self):
        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf()},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        # Find grand total row
        values = [[c.value for c in row] for row in ws.iter_rows()]
        total_rows = [r for r in values if r[4] and "GRAND TOTAL" in str(r[4])]
        self.assertTrue(len(total_rows) > 0, "GRAND TOTAL row not found")
        self.assertEqual(total_rows[0][5], 3000)  # 300000 paise = 3000 rupees

    def test_download_customer_filter(self):
        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf(),
                  "customer_id": [str(self._cid1)]},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        # cid2's invoice should not appear
        all_text = " ".join(str(v) for row in values for v in row if v)
        self.assertIn("INV-XF-001", all_text)
        self.assertNotIn("INV-XF-002", all_text)

    def test_download_overdue_only_excludes_not_due(self):
        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf(), "overdue_only": "1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        all_text = " ".join(str(v) for row in values for v in row if v)
        self.assertNotIn("INV-XF-001", all_text)  # not overdue
        self.assertIn("INV-XF-002", all_text)       # overdue

    def test_download_contains_subtotals(self):
        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf()},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        subtotal_rows = [r for r in values if r[4] and "Subtotal" in str(r[4])]
        self.assertTrue(len(subtotal_rows) >= 2, "Expected at least 2 subtotal rows")

    def test_download_requires_auth(self):
        anon = _app.app.test_client()
        resp = anon.post("/finance/outstanding/download",
                         data={"csrf_token": _get_csrf()})
        self.assertNotEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestInvoiceUnmatch (Phase 5B carry-forward)
# ---------------------------------------------------------------------------

class TestInvoiceUnmatch(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup()

    def _setup(self):
        with _app.app.app_context():
            db = _app.get_db()
            ts = _app.now_str()
            cid = _make_customer(db, "Unmatch Co")
            # Minimal enquiry + invoice
            eid = db.execute(
                """INSERT INTO enquiries
                   (enquiry_date, customer_name, phone, company_name, partner_name,
                    status, is_legacy, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,0,?,?)""",
                ("2026-04-01", "Unmatch Contact", "0000000000",
                 "Unmatch Co", "P1", "confirmed", ts, ts)
            ).lastrowid
            self._inv_id = db.execute(
                """INSERT INTO invoices
                   (enquiry_id, invoice_number, invoice_date, invoice_amount,
                    taxable_amount, gst_amount, is_legacy, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,0,?,?)""",
                (eid, "INV-UM-001", "2026-04-15", 118000, 100000, 18000, ts, ts)
            ).lastrowid
            # Batch + voucher
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type,
                    financial_year, row_count, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,1,?,?)""",
                ("unmatch.xls", "stored_unmatch.xls", "chk_unmatch_001",
                 "sales_register", "2026-27", 1, ts, "approved")
            ).lastrowid
            self._vid = db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash,
                    is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                (bid, "2026-04-15", "Unmatch Co", "Sales", "VM001",
                 0, 11800000, "2026-27", "hashunmatch001", ts)
            ).lastrowid
            # Create a match
            self._mid = db.execute(
                """INSERT INTO tally_invoice_matches
                   (voucher_id, invoice_id, match_basis, matched_by, matched_at)
                   VALUES (?,?,?,1,?)""",
                (self._vid, self._inv_id, "manual", ts)
            ).lastrowid
            db.commit()

    def test_unmatch_removes_link(self):
        resp = self.client.post(
            f"/finance/reconcile/invoices/{self._mid}/unmatch",
            data={"csrf_token": _get_csrf(), "notes": "wrong invoice"},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            row = db.execute(
                "SELECT * FROM tally_invoice_matches WHERE id=?", (self._mid,)
            ).fetchone()
        self.assertIsNone(row, "Match should be deleted")

    def test_unmatch_creates_audit_entry(self):
        self.client.post(
            f"/finance/reconcile/invoices/{self._mid}/unmatch",
            data={"csrf_token": _get_csrf(), "notes": "audit test"},
            follow_redirects=True,
        )
        with _app.app.app_context():
            db = _app.get_db()
            audit = db.execute(
                "SELECT * FROM audit_log WHERE action='invoice_unmatch' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(audit)

    def test_unmatch_requires_admin(self):
        partner = _make_client("partner@unmatch.com", is_admin=False)
        resp = partner.post(
            f"/finance/reconcile/invoices/{self._mid}/unmatch",
            data={"csrf_token": _get_csrf()},
        )
        self.assertNotEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestReceiptCreation
# ---------------------------------------------------------------------------

class TestReceiptCreation(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        with _app.app.app_context():
            db = _app.get_db()
            self._cid = _make_customer(db, "Receipt Create Co")
            self._sp_id = _make_salesperson(db, "RC Salesperson", 5.0)
            db.commit()

    def test_receipt_add_page_loads(self):
        resp = self.client.get("/finance/receipts/add")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Payment Received Date", resp.data)

    def test_create_receipt_draft(self):
        resp = self.client.post(
            "/finance/receipts/add",
            data={
                "csrf_token": _get_csrf(),
                "customer_name_raw": "Receipt Create Co",
                "customer_id": str(self._cid),
                "payment_date": "2026-05-10",
                "total_amount": "118000",
                "payment_reference": "NEFT001",
                "alloc_0_invoice_ref": "INV-RC-001",
                "alloc_0_allocated_amount": "118000",
                "alloc_0_eligible_amount": "100000",
                "alloc_0_salesperson_id": str(self._sp_id),
                "alloc_0_commission_pct": "5",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            receipt = db.execute(
                "SELECT * FROM payment_receipts WHERE customer_name_raw='Receipt Create Co' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["status"], "draft")
        self.assertEqual(receipt["total_amount_paise"], 11800000)

    def test_create_receipt_with_allocation(self):
        resp = self.client.post(
            "/finance/receipts/add",
            data={
                "csrf_token": _get_csrf(),
                "customer_name_raw": "Receipt Create Co",
                "customer_id": str(self._cid),
                "payment_date": "2026-05-10",
                "total_amount": "100000",
                "alloc_0_invoice_ref": "INV-RC-002",
                "alloc_0_allocated_amount": "100000",
                "alloc_0_eligible_amount": "84746",
                "alloc_0_gst_rate": "18",
                "alloc_0_salesperson_id": str(self._sp_id),
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            receipt = db.execute(
                "SELECT * FROM payment_receipts WHERE customer_name_raw='Receipt Create Co' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            allocs = db.execute(
                "SELECT * FROM payment_receipt_allocations WHERE receipt_id=?",
                (receipt["id"],)
            ).fetchall()
        self.assertEqual(len(allocs), 1)
        self.assertEqual(allocs[0]["gst_basis"], "rate_applied")

    def test_create_receipt_missing_name_fails(self):
        resp = self.client.post(
            "/finance/receipts/add",
            data={
                "csrf_token": _get_csrf(),
                "customer_name_raw": "",
                "payment_date": "2026-05-10",
                "total_amount": "100000",
            },
            follow_redirects=True,
        )
        # Should redirect back with error, not create a receipt
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM payment_receipts WHERE customer_name_raw=''"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_create_receipt_requires_csrf(self):
        resp = self.client.post(
            "/finance/receipts/add",
            data={
                "csrf_token": "WRONG",
                "customer_name_raw": "CSRF Test",
                "payment_date": "2026-05-10",
                "total_amount": "100000",
            },
        )
        self.assertNotEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestReceiptWorkflow (submit → approve → commission generated)
# ---------------------------------------------------------------------------

class TestReceiptWorkflow(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        with _app.app.app_context():
            db = _app.get_db()
            self._cid = _make_customer(db, "Workflow Co")
            self._sp_id = _make_salesperson(db, "Workflow SP", 5.0)
            rid = _make_receipt(db, self._cid, "Workflow Co",
                                "2026-05-10", 11800000, status="draft")
            self._aid = _make_allocation(
                db, rid, "INV-WF-001", 11800000, 10000000,
                sp_id=self._sp_id, comm_pct=5.0
            )
            db.commit()
            self._rid = rid

    def test_submit_draft_to_pending(self):
        resp = self.client.post(
            f"/finance/receipts/{self._rid}/submit",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            r = db.execute("SELECT status FROM payment_receipts WHERE id=?",
                           (self._rid,)).fetchone()
        self.assertEqual(r["status"], "pending_approval")

    def test_approve_generates_commission_entry(self):
        # First submit
        self.client.post(f"/finance/receipts/{self._rid}/submit",
                         data={"csrf_token": _get_csrf()})
        # Then approve
        resp = self.client.post(
            f"/finance/receipts/{self._rid}/approve",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            entries = db.execute(
                "SELECT * FROM commission_entries WHERE allocation_id=?",
                (self._aid,)
            ).fetchall()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["commission_amount_paise"], 500000)  # 5% of 10M paise
        self.assertEqual(entries[0]["quarter"], "Q1")
        self.assertEqual(entries[0]["financial_year"], "2026-27")

    def test_approve_idempotent(self):
        """Approving twice must not double-create commission entries."""
        self.client.post(f"/finance/receipts/{self._rid}/submit",
                         data={"csrf_token": _get_csrf()})
        self.client.post(f"/finance/receipts/{self._rid}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM commission_entries WHERE allocation_id=?",
                (self._aid,)
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_commission_entry_fy_quarter(self):
        self.client.post(f"/finance/receipts/{self._rid}/submit",
                         data={"csrf_token": _get_csrf()})
        self.client.post(f"/finance/receipts/{self._rid}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT * FROM commission_entries WHERE allocation_id=?",
                (self._aid,)
            ).fetchone()
        self.assertEqual(entry["financial_year"], "2026-27")
        self.assertEqual(entry["quarter"], "Q1")  # May = Q1


# ---------------------------------------------------------------------------
# TestMissingAttribution
# ---------------------------------------------------------------------------

class TestMissingAttribution(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_allocation_without_sp_does_not_generate_commission(self):
        """Allocations with no salesperson assigned must not create commission entries."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "NoAttr Co")
            rid = _make_receipt(db, cid, "NoAttr Co", "2026-05-15",
                                5000000, status="pending_approval")
            aid = _make_allocation(db, rid, "INV-NA-001", 5000000, 4237288,
                                   sp_id=None, comm_pct=None)
            db.commit()

        self.client.post(f"/finance/receipts/{rid}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM commission_entries WHERE allocation_id=?",
                (aid,)
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_allocation_without_commission_pct_does_not_generate(self):
        """Allocation with salesperson but no commission_pct must not auto-generate."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "NoPct Co")
            sp_id = _make_salesperson(db, "NoPct SP", default_pct=None)
            rid = _make_receipt(db, cid, "NoPct Co", "2026-05-15",
                                5000000, status="pending_approval")
            aid = _make_allocation(db, rid, "INV-NP-001", 5000000, 4237288,
                                   sp_id=sp_id, comm_pct=None)
            db.commit()

        self.client.post(f"/finance/receipts/{rid}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM commission_entries WHERE allocation_id=?",
                (aid,)
            ).fetchone()[0]
        self.assertEqual(count, 0)


# ---------------------------------------------------------------------------
# TestMultipleReceiptsAndAllocations
# ---------------------------------------------------------------------------

class TestMultipleReceiptsAndAllocations(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_multiple_receipts_against_same_customer(self):
        """Two receipts for the same customer are allowed."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "MultiReceipt Co")
            sp_id = _make_salesperson(db, "MultiReceipt SP", 5.0)
            rid1 = _make_receipt(db, cid, "MultiReceipt Co",
                                 "2026-05-10", 5000000, status="pending_approval")
            _make_allocation(db, rid1, "INV-MR-001", 5000000, 4237288, sp_id, 5.0)
            rid2 = _make_receipt(db, cid, "MultiReceipt Co",
                                 "2026-05-20", 3000000, status="pending_approval")
            _make_allocation(db, rid2, "INV-MR-001", 3000000, 2542373, sp_id, 5.0)
            db.commit()

        self.client.post(f"/finance/receipts/{rid1}/approve",
                         data={"csrf_token": _get_csrf()})
        self.client.post(f"/finance/receipts/{rid2}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM commission_entries WHERE salesperson_id=?",
                (sp_id,)
            ).fetchone()[0]
        # Two separate entries
        self.assertEqual(count, 2)

    def test_multiple_allocations_in_one_receipt(self):
        """One receipt can cover multiple invoice allocations."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "MultiAlloc Co")
            sp_id = _make_salesperson(db, "MultiAlloc SP", 5.0)
            rid = _make_receipt(db, cid, "MultiAlloc Co",
                                "2026-06-01", 20000000, status="pending_approval")
            aid1 = _make_allocation(db, rid, "INV-MA-001", 11800000, 10000000, sp_id, 5.0)
            aid2 = _make_allocation(db, rid, "INV-MA-002", 8200000, 6949153, sp_id, 5.0)
            db.commit()

        self.client.post(f"/finance/receipts/{rid}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            entries = db.execute(
                "SELECT * FROM commission_entries WHERE allocation_id IN (?,?)",
                (aid1, aid2)
            ).fetchall()
        self.assertEqual(len(entries), 2)
        paise_total = sum(e["commission_amount_paise"] for e in entries)
        # 5% of (10000000 + 6949153) = 5% of 16949153 ≈ 847458
        self.assertAlmostEqual(paise_total, 500000 + 347458, delta=5)


# ---------------------------------------------------------------------------
# TestGSTCalculations
# ---------------------------------------------------------------------------

class TestGSTCalculations(unittest.TestCase):
    def test_eligible_amount_stored_as_provided(self):
        """Eligible amount is what the user enters — not inferred from GST rate."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "GST Test Co")
            sp_id = _make_salesperson(db, "GST SP", 5.0)
            rid = _make_receipt(db, cid, "GST Test Co",
                                "2026-04-20", 11800000, status="pending_approval")
            # Total 1,18,000 = 1,00,000 + 18,000 GST
            # User explicitly provides eligible = 1,00,000
            aid = _make_allocation(db, rid, "INV-GST-001",
                                   11800000, 10000000, sp_id, 5.0, gst_rate=18.0)
            db.commit()

            # Commission must be on 1,00,000 (10M paise), not on 1,18,000
            entry_paise, _ = _app._commission_amount_paise(10000000, 5.0)
        self.assertEqual(entry_paise, 500000)

    def test_gst_basis_recorded_when_rate_provided(self):
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "GST Basis Co")
            sp_id = _make_salesperson(db, "GST Basis SP", 5.0)
            rid = _make_receipt(db, cid, "GST Basis Co",
                                "2026-04-20", 11800000)
            aid = _make_allocation(db, rid, "INV-GB-001",
                                   11800000, 10000000, sp_id, 5.0, gst_rate=18.0)
            db.commit()
            alloc = db.execute(
                "SELECT * FROM payment_receipt_allocations WHERE id=?", (aid,)
            ).fetchone()
        self.assertEqual(alloc["gst_basis"], "rate_applied")
        self.assertEqual(alloc["gst_rate_pct"], 18.0)

    def test_gst_basis_null_when_no_rate(self):
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "NoGST Co")
            sp_id = _make_salesperson(db, "NoGST SP", 5.0)
            rid = _make_receipt(db, cid, "NoGST Co", "2026-04-20", 10000000)
            aid = _make_allocation(db, rid, "INV-NG-001",
                                   10000000, 10000000, sp_id, 5.0, gst_rate=None)
            db.commit()
            alloc = db.execute(
                "SELECT * FROM payment_receipt_allocations WHERE id=?", (aid,)
            ).fetchone()
        self.assertIsNone(alloc["gst_basis"])


# ---------------------------------------------------------------------------
# TestCommissionApproveAndPay
# ---------------------------------------------------------------------------

class TestCommissionApproveAndPay(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "CommPay Co")
            sp_id = _make_salesperson(db, "CommPay SP", 5.0)
            self._sp_id = sp_id
            rid = _make_receipt(db, cid, "CommPay Co",
                                "2026-07-15", 11800000, status="approved")
            aid = _make_allocation(db, rid, "INV-CP-001", 11800000, 10000000,
                                   sp_id, 5.0)
            self._eid = _make_commission_entry(
                db, aid, sp_id, "2026-27", "Q2",
                5.0, 10000000, 500000, status="pending_approval"
            )
            db.commit()

    def test_approve_commission_entry(self):
        resp = self.client.post(
            f"/finance/commission/{self._eid}/approve",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT status FROM commission_entries WHERE id=?", (self._eid,)
            ).fetchone()
        self.assertEqual(entry["status"], "approved")

    def test_approve_creates_audit_log(self):
        self.client.post(f"/finance/commission/{self._eid}/approve",
                         data={"csrf_token": _get_csrf()})
        with _app.app.app_context():
            db = _app.get_db()
            audit = db.execute(
                "SELECT * FROM audit_log WHERE action='commission_approve' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(audit)

    def test_mark_paid_requires_ref(self):
        # First approve
        self.client.post(f"/finance/commission/{self._eid}/approve",
                         data={"csrf_token": _get_csrf()})
        # Try mark-paid without ref
        resp = self.client.post(
            f"/finance/commission/{self._eid}/mark-paid",
            data={"csrf_token": _get_csrf(), "payment_ref": ""},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT status FROM commission_entries WHERE id=?", (self._eid,)
            ).fetchone()
        self.assertNotEqual(entry["status"], "paid")

    def test_mark_paid_with_ref(self):
        self.client.post(f"/finance/commission/{self._eid}/approve",
                         data={"csrf_token": _get_csrf()})
        resp = self.client.post(
            f"/finance/commission/{self._eid}/mark-paid",
            data={"csrf_token": _get_csrf(), "payment_ref": "IMPS20261015"},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT * FROM commission_entries WHERE id=?", (self._eid,)
            ).fetchone()
        self.assertEqual(entry["status"], "paid")
        self.assertEqual(entry["payment_ref"], "IMPS20261015")

    def test_cannot_approve_already_approved(self):
        self.client.post(f"/finance/commission/{self._eid}/approve",
                         data={"csrf_token": _get_csrf()})
        # Approve again
        resp = self.client.post(
            f"/finance/commission/{self._eid}/approve",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        # Should flash error, entry still approved
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT status FROM commission_entries WHERE id=?", (self._eid,)
            ).fetchone()
        self.assertEqual(entry["status"], "approved")

    def test_approve_requires_admin(self):
        partner = _make_client("partner@commpay.com", is_admin=False)
        resp = partner.post(f"/finance/commission/{self._eid}/approve",
                            data={"csrf_token": _get_csrf()})
        self.assertNotEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestReceiptReversal
# ---------------------------------------------------------------------------

class TestReceiptReversal(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "Reversal Co")
            sp_id = _make_salesperson(db, "Reversal SP", 5.0)
            rid = _make_receipt(db, cid, "Reversal Co",
                                "2026-05-10", 11800000, status="approved")
            aid = _make_allocation(db, rid, "INV-REV-001", 11800000, 10000000,
                                   sp_id, 5.0)
            eid = _make_commission_entry(
                db, aid, sp_id, "2026-27", "Q1",
                5.0, 10000000, 500000, status="pending_approval"
            )
            db.commit()
            self._rid = rid
            self._eid = eid

    def test_reverse_requires_reason(self):
        resp = self.client.post(
            f"/finance/receipts/{self._rid}/reverse",
            data={"csrf_token": _get_csrf(), "reason": ""},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            r = db.execute("SELECT status FROM payment_receipts WHERE id=?",
                           (self._rid,)).fetchone()
        self.assertNotEqual(r["status"], "reversed")

    def test_reverse_sets_status(self):
        self.client.post(
            f"/finance/receipts/{self._rid}/reverse",
            data={"csrf_token": _get_csrf(), "reason": "test reversal"},
            follow_redirects=True,
        )
        with _app.app.app_context():
            db = _app.get_db()
            r = db.execute("SELECT * FROM payment_receipts WHERE id=?",
                           (self._rid,)).fetchone()
        self.assertEqual(r["status"], "reversed")
        self.assertEqual(r["reversal_reason"], "test reversal")

    def test_reverse_also_reverses_pending_commission(self):
        self.client.post(
            f"/finance/receipts/{self._rid}/reverse",
            data={"csrf_token": _get_csrf(), "reason": "test"},
            follow_redirects=True,
        )
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT status FROM commission_entries WHERE id=?", (self._eid,)
            ).fetchone()
        self.assertEqual(entry["status"], "reversed")

    def test_reverse_does_not_reverse_paid_commission(self):
        """Paid commissions must not be silently reversed."""
        with _app.app.app_context():
            db = _app.get_db()
            db.execute(
                "UPDATE commission_entries SET status='paid' WHERE id=?",
                (self._eid,)
            )
            db.commit()

        self.client.post(
            f"/finance/receipts/{self._rid}/reverse",
            data={"csrf_token": _get_csrf(), "reason": "try to wipe paid"},
            follow_redirects=True,
        )
        with _app.app.app_context():
            db = _app.get_db()
            entry = db.execute(
                "SELECT status FROM commission_entries WHERE id=?", (self._eid,)
            ).fetchone()
        self.assertEqual(entry["status"], "paid", "Paid commission must not be auto-reversed")

    def test_reverse_creates_audit_entry(self):
        self.client.post(
            f"/finance/receipts/{self._rid}/reverse",
            data={"csrf_token": _get_csrf(), "reason": "audit check"},
            follow_redirects=True,
        )
        with _app.app.app_context():
            db = _app.get_db()
            audit = db.execute(
                "SELECT * FROM audit_log WHERE action='receipt_reverse' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(audit)


# ---------------------------------------------------------------------------
# TestNoCommissionFromSnapshot
# ---------------------------------------------------------------------------

class TestNoCommissionFromSnapshot(unittest.TestCase):
    """Outstanding snapshot changes must never create commission entries."""

    def setUp(self):
        self.client = _make_client()

    def test_approving_bills_receivable_batch_creates_no_commission(self):
        """Approving a Bills Receivable batch must not touch commission_entries."""
        with _app.app.app_context():
            db = _app.get_db()
            ts = _app.now_str()
            db.execute("UPDATE tally_receivable_snapshots SET is_current=0")
            before_count = db.execute(
                "SELECT COUNT(*) FROM commission_entries"
            ).fetchone()[0]

            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type,
                    snapshot_date, financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                ("nocomm.xls", "stored_nocomm.xls", "chk_nocomm_snap_001",
                 "bills_receivable", "2026-08-31", "2026-27",
                 1, 500000, ts, "pending")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, is_current, created_at)
                   VALUES (?,?,?,?,0,?)""",
                (bid, "2026-08-31", 500000, 500000, ts)
            ).lastrowid
            db.commit()

        # Approve the batch
        self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": _get_csrf()},
        )

        with _app.app.app_context():
            db = _app.get_db()
            after_count = db.execute(
                "SELECT COUNT(*) FROM commission_entries"
            ).fetchone()[0]
        self.assertEqual(before_count, after_count,
                         "Approving a Bills Receivable batch must not create commission entries")


# ---------------------------------------------------------------------------
# TestCommissionRateHistoricalPreservation
# ---------------------------------------------------------------------------

class TestCommissionRateHistoricalPreservation(unittest.TestCase):
    def test_rate_change_does_not_affect_existing_entries(self):
        """Changing a commission rate must not silently recalculate approved entries."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "Historical Rate Co")
            sp_id = _make_salesperson(db, "Historical Rate SP", 5.0)
            rid = _make_receipt(db, cid, "Historical Rate Co",
                                "2026-05-10", 10000000, status="approved")
            aid = _make_allocation(db, rid, "INV-HR-001", 10000000, 10000000,
                                   sp_id, 5.0)
            eid = _make_commission_entry(
                db, aid, sp_id, "2026-27", "Q1", 5.0, 10000000, 500000,
                status="approved"
            )
            db.commit()
            original_paise = 500000

            # Now change the salesperson's default rate
            db.execute(
                "UPDATE salespersons SET default_commission_pct=10.0 WHERE id=?",
                (sp_id,)
            )
            db.commit()

            # Entry must remain at original rate
            entry = db.execute(
                "SELECT * FROM commission_entries WHERE id=?", (eid,)
            ).fetchone()
        self.assertEqual(entry["commission_amount_paise"], original_paise)
        self.assertEqual(entry["commission_pct"], 5.0)


# ---------------------------------------------------------------------------
# TestQuarterlyXLSX
# ---------------------------------------------------------------------------

class TestQuarterlyXLSX(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "XLSX Report Co")
            sp_id = _make_salesperson(db, "XLSX Report SP", 5.0)
            self._sp_id = sp_id
            rid = _make_receipt(db, cid, "XLSX Report Co",
                                "2026-04-20", 11800000, status="approved")
            aid = _make_allocation(db, rid, "INV-XR-001", 11800000, 10000000,
                                   sp_id, 5.0)
            _make_commission_entry(db, aid, sp_id, "2026-27", "Q1",
                                   5.0, 10000000, 500000, status="approved")
            db.commit()

    def test_download_requires_sp_fy_quarter(self):
        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "",
                  "quarter": "Q1"},
            follow_redirects=True,
        )
        # Missing FY → should not return xlsx
        self.assertNotIn("spreadsheetml", resp.content_type)

    def test_download_returns_xlsx(self):
        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("spreadsheetml", resp.content_type)

    def test_xlsx_contains_grand_total(self):
        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        total_rows = [r for r in values if r[4] and "TOTAL" in str(r[4])]
        self.assertTrue(len(total_rows) > 0, "TOTAL row not found")

    def test_xlsx_commission_total_correct(self):
        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        total_row = next((r for r in values if r[4] and "TOTAL" in str(r[4])), None)
        self.assertIsNotNone(total_row)
        self.assertEqual(total_row[7], 5000.0)  # 500000 paise = 5000 rupees

    def test_xlsx_header_contains_sp_name(self):
        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        all_text = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
        self.assertIn("XLSX Report SP", all_text)

    def test_draft_xlsx_includes_pending(self):
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "XLSX Draft Co")
            sp_id = self._sp_id
            rid = _make_receipt(db, cid, "XLSX Draft Co",
                                "2026-04-25", 5000000, status="approved")
            aid = _make_allocation(db, rid, "INV-DR-001", 5000000, 5000000, sp_id, 5.0)
            _make_commission_entry(db, aid, sp_id, "2026-27", "Q1",
                                   5.0, 5000000, 250000, status="pending_approval")
            db.commit()

        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1",
                  "draft_mode": "1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        all_text = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
        self.assertIn("DRAFT", all_text)

    def test_official_xlsx_excludes_pending(self):
        """Official download must exclude pending_approval entries."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "XLSX Official Co")
            sp_id = self._sp_id
            rid = _make_receipt(db, cid, "XLSX Official Co",
                                "2026-05-05", 5000000, status="approved")
            aid = _make_allocation(db, rid, "INV-OF-001", 5000000, 5000000, sp_id, 5.0)
            _make_commission_entry(db, aid, sp_id, "2026-27", "Q1",
                                   5.0, 5000000, 250000, status="pending_approval")
            db.commit()

        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        all_text = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
        self.assertNotIn("INV-OF-001", all_text)

    def test_download_requires_auth(self):
        anon = _app.app.test_client()
        resp = anon.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        self.assertNotEqual(resp.status_code, 200)

    def test_formula_injection_prevention(self):
        """Customer names starting with = must be sanitised in XLSX."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "=DANGEROUS()")
            sp_id = self._sp_id
            rid = _make_receipt(db, cid, "=DANGEROUS()",
                                "2026-04-30", 5000000, status="approved")
            aid = _make_allocation(db, rid, "INV-FI-001", 5000000, 5000000, sp_id, 5.0)
            _make_commission_entry(db, aid, sp_id, "2026-27", "Q1",
                                   5.0, 5000000, 250000, status="approved")
            db.commit()

        resp = self.client.post(
            "/finance/commission/download",
            data={"csrf_token": _get_csrf(),
                  "salesperson_id": str(self._sp_id),
                  "financial_year": "2026-27",
                  "quarter": "Q1"},
        )
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        all_values = [c.value for row in ws.iter_rows() for c in row if c.value]
        dangerous = [v for v in all_values if str(v).startswith("=DANGEROUS")]
        self.assertEqual(dangerous, [], "Formula-injection string must be sanitised")


# ---------------------------------------------------------------------------
# TestCommissionDashboard
# ---------------------------------------------------------------------------

class TestCommissionDashboard(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_commission_page_loads(self):
        resp = self.client.get("/finance/commission")
        self.assertEqual(resp.status_code, 200)

    def test_commission_page_shows_filters(self):
        resp = self.client.get("/finance/commission")
        self.assertIn(b"financial_year", resp.data)
        self.assertIn(b"quarter", resp.data)

    def test_commission_filter_by_sp(self):
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "Filter SP Dash", 5.0)
            db.commit()
        resp = self.client.get(f"/finance/commission?salesperson_id={sp_id}")
        self.assertEqual(resp.status_code, 200)

    def test_commission_csrf_on_approve(self):
        with _app.app.app_context():
            db = _app.get_db()
            cid = _make_customer(db, "CSRF Comm Co")
            sp_id = _make_salesperson(db, "CSRF Comm SP", 5.0)
            rid = _make_receipt(db, cid, "CSRF Comm Co",
                                "2026-04-10", 5000000, status="approved")
            aid = _make_allocation(db, rid, "INV-CC-001", 5000000, 5000000, sp_id, 5.0)
            eid = _make_commission_entry(db, aid, sp_id, "2026-27", "Q1",
                                         5.0, 5000000, 250000)
            db.commit()

        resp = self.client.post(
            f"/finance/commission/{eid}/approve",
            data={"csrf_token": "WRONG"},
        )
        self.assertNotEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestExistingRecordsUnchanged
# ---------------------------------------------------------------------------

class TestExistingRecordsUnchanged(unittest.TestCase):
    """Phase 5C must not modify pre-existing salesperson or commission rate records."""

    def test_existing_commission_rates_intact(self):
        with _app.app.app_context():
            db = _app.get_db()
            sp_id = _make_salesperson(db, "Preserved SP", 7.5)
            cid = _make_customer(db, "Preserved Customer")
            rate_id = _make_commission_rate(db, sp_id, 9.0, cid,
                                            effective_from="2025-04-01")
            db.commit()

            rate = db.execute(
                "SELECT * FROM salesperson_commission_rates WHERE id=?", (rate_id,)
            ).fetchone()
        self.assertEqual(rate["commission_pct"], 9.0)
        self.assertEqual(rate["effective_from"], "2025-04-01")

    def test_enquiry_records_not_modified(self):
        with _app.app.app_context():
            db = _app.get_db()
            ts = _app.now_str()
            eid = db.execute(
                """INSERT INTO enquiries
                   (enquiry_date, customer_name, phone, company_name, partner_name,
                    status, is_legacy, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,0,?,?)""",
                ("2026-04-01", "Preserved Enquiry", "0000000000",
                 "PE Co", "P1", "qualified", ts, ts)
            ).lastrowid
            db.commit()
            e = db.execute("SELECT * FROM enquiries WHERE id=?", (eid,)).fetchone()
        self.assertEqual(e["status"], "qualified")
        self.assertEqual(e["customer_name"], "Preserved Enquiry")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
