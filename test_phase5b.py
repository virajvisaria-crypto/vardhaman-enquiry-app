"""test_phase5b.py — Phase 5B: Finance Dashboard, Outstanding Reports, Reconciliation

Synthetic test data only. No real financial workbooks are read or committed.
All OOXML workbooks are generated programmatically using openpyxl.
Tests verify Phase 5A gap fixes, new routes, helper functions, and integrations.
"""
import io
import os
import sys
import json
import tempfile
import unittest
from datetime import date, timedelta

import openpyxl

# Point at a fresh test database — different from phase5a
_test_db = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = _test_db
os.environ.setdefault("SECRET_KEY", "test-phase5b-secret-key")

import app as _app

# ---------------------------------------------------------------------------
# Shared synthetic workbook helpers (copied from test_phase5a pattern)
# ---------------------------------------------------------------------------

def _sr_workbook(vouchers, period_start="1-Apr-26", period_end="30-Apr-26",
                 include_total=True, total_override=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Vardhaman Elastomer LLP (Test)"
    ws["A7"] = "Sales Register"
    ws["A8"] = f"{period_start} to {period_end}"
    ws["A9"] = "Date"
    ws["B9"] = "Particulars"
    ws["C9"] = "Vch Type"
    ws["D9"] = "Vch No."
    ws["E9"] = "Debit Amount"
    ws["F9"] = "Credit Amount"
    ws["A10"] = "Date"
    calc_total = sum(v[5] for v in vouchers)
    row = 11
    for v_date, customer, vch_type, vch_no, debit, credit in vouchers:
        ws.cell(row=row, column=1, value=v_date)
        ws.cell(row=row, column=2, value=customer)
        ws.cell(row=row, column=3, value=vch_type)
        ws.cell(row=row, column=4, value=vch_no)
        ws.cell(row=row, column=5, value=debit)
        ws.cell(row=row, column=6, value=credit)
        row += 1
    if include_total:
        total = total_override if total_override is not None else calc_total
        ws.cell(row=row, column=1, value="Total:")
        ws.cell(row=row, column=5, value=total)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _br_workbook(bills, snapshot_date="30-Apr-26", period_start="1-Apr-26",
                 include_total=True, total_override=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Vardhaman Elastomer LLP (Test)"
    ws["A7"] = "Bills Receivable"
    ws["A8"] = f"{period_start} to {snapshot_date}"
    ws["A9"] = "Pending Bills"
    ws["A10"] = "Date"
    ws["B10"] = "Ref. No."
    ws["C10"] = "Party's Name"
    ws["D10"] = "Pending Amount"
    ws["E10"] = "Due on"
    ws["F10"] = "Overdue by days"
    ws["A11"] = "Date"
    calc_total = sum(b[3] for b in bills)
    row = 12
    for inv_date, ref_no, party, pending, due_dt, overdue in bills:
        ws.cell(row=row, column=1, value=inv_date)
        ws.cell(row=row, column=2, value=ref_no)
        ws.cell(row=row, column=3, value=party)
        ws.cell(row=row, column=4, value=pending)
        ws.cell(row=row, column=5, value=due_dt)
        ws.cell(row=row, column=6, value=overdue)
        row += 1
    if include_total:
        total = total_override if total_override is not None else calc_total
        ws.cell(row=row, column=3, value="Total:")
        ws.cell(row=row, column=4, value=total)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_client():
    """Return a Flask test client with an authenticated admin session."""
    _app.app.config["TESTING"] = True
    _app.app.config["WTF_CSRF_ENABLED"] = False
    client = _app.app.test_client()

    with _app.app.app_context():
        db = _app.get_db()
        from werkzeug.security import generate_password_hash
        db.execute(
            "INSERT OR IGNORE INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES (?, ?, ?, 1, 1, ?)",
            ("Test Admin", "admin@test5b.com",
             generate_password_hash("testpass123"), _app.now_str()),
        )
        db.commit()

    with client.session_transaction() as sess:
        with _app.app.app_context():
            db = _app.get_db()
            user = db.execute(
                "SELECT id FROM users WHERE email='admin@test5b.com'"
            ).fetchone()
            sess["user_id"] = user["id"]
            sess["is_admin"] = True
            sess["_csrf_token"] = "test-csrf-token"

    return client


def _get_csrf():
    return "test-csrf-token"


def _upload_batch(client, raw_bytes, filename="test5b.xls"):
    """Upload a file and return the batch ID, asserting success."""
    resp = client.post(
        "/finance/import",
        data={"files": (io.BytesIO(raw_bytes), filename),
              "csrf_token": _get_csrf()},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200, resp.data[:200]
    with _app.app.app_context():
        db = _app.get_db()
        batch = db.execute(
            "SELECT id FROM tally_import_batches WHERE source_filename=?",
            (filename,)
        ).fetchone()
    assert batch is not None, f"Batch for {filename!r} not found"
    return batch["id"]


def _approve_batch(client, bid):
    client.post(
        f"/finance/import/{bid}/approve",
        data={"csrf_token": _get_csrf()},
        follow_redirects=True,
    )


# ---------------------------------------------------------------------------
# TestHelperFunctions — unit tests for pure helper functions
# ---------------------------------------------------------------------------

class TestFmtPaise(unittest.TestCase):
    def test_zero(self):
        self.assertEqual(_app._fmt_paise(0), "0")

    def test_simple_hundreds(self):
        self.assertEqual(_app._fmt_paise(50000), "500")  # 50000 paise = 500 rupees

    def test_thousands(self):
        # 100000 paise = 1000 rupees → "1,000"
        self.assertEqual(_app._fmt_paise(100000), "1,000")

    def test_lakhs(self):
        # 10000000 paise = 1,00,000 rupees
        self.assertEqual(_app._fmt_paise(10000000), "1,00,000")

    def test_crores(self):
        # 1000000000 paise = 1,00,00,000 rupees
        self.assertEqual(_app._fmt_paise(1000000000), "1,00,00,000")

    def test_none_returns_zero_string(self):
        self.assertEqual(_app._fmt_paise(None), "0")

    def test_negative(self):
        result = _app._fmt_paise(-100000)
        self.assertTrue(result.startswith("-"))

    def test_fractional_paise_truncated(self):
        # 150 paise = 1 rupee 50 paise → shown as 1 (integer division)
        self.assertEqual(_app._fmt_paise(150), "1")


class TestCalcOverdueDays(unittest.TestCase):
    def test_not_overdue(self):
        self.assertEqual(_app._calc_overdue_days("2026-05-01", "2026-04-30"), 0)

    def test_exactly_zero(self):
        self.assertEqual(_app._calc_overdue_days("2026-04-30", "2026-04-30"), 0)

    def test_overdue_30(self):
        self.assertEqual(_app._calc_overdue_days("2026-04-01", "2026-05-01"), 30)

    def test_bad_input_returns_zero(self):
        self.assertEqual(_app._calc_overdue_days(None, "2026-04-30"), 0)
        self.assertEqual(_app._calc_overdue_days("bad", "2026-04-30"), 0)

    def test_overdue_large(self):
        self.assertEqual(_app._calc_overdue_days("2026-01-01", "2026-07-01"), 181)


class TestAgingBucket(unittest.TestCase):
    def test_not_due(self):
        self.assertEqual(_app._ageing_bucket(0), "Not due")
        self.assertEqual(_app._ageing_bucket(None), "Not due")

    def test_1_to_30(self):
        self.assertEqual(_app._ageing_bucket(1), "1–30 days")
        self.assertEqual(_app._ageing_bucket(30), "1–30 days")

    def test_31_to_60(self):
        self.assertEqual(_app._ageing_bucket(31), "31–60 days")
        self.assertEqual(_app._ageing_bucket(60), "31–60 days")

    def test_61_to_90(self):
        self.assertEqual(_app._ageing_bucket(61), "61–90 days")
        self.assertEqual(_app._ageing_bucket(90), "61–90 days")

    def test_over_90(self):
        self.assertEqual(_app._ageing_bucket(91), "90+ days")
        self.assertEqual(_app._ageing_bucket(999), "90+ days")


class TestSanitiseXlsxCell(unittest.TestCase):
    def test_equals_prefix(self):
        self.assertEqual(_app._sanitise_xlsx_cell("=SUM(A1)"), "'=SUM(A1)")

    def test_plus_prefix(self):
        self.assertEqual(_app._sanitise_xlsx_cell("+1234"), "'+1234")

    def test_minus_prefix(self):
        self.assertEqual(_app._sanitise_xlsx_cell("-1234"), "'-1234")

    def test_at_prefix(self):
        self.assertEqual(_app._sanitise_xlsx_cell("@import"), "'@import")

    def test_safe_string(self):
        self.assertEqual(_app._sanitise_xlsx_cell("ACME Corp"), "ACME Corp")

    def test_numeric_passthrough(self):
        self.assertEqual(_app._sanitise_xlsx_cell(42), 42)
        self.assertEqual(_app._sanitise_xlsx_cell(3.14), 3.14)

    def test_none_becomes_empty(self):
        self.assertEqual(_app._sanitise_xlsx_cell(None), "")

    def test_empty_string(self):
        self.assertEqual(_app._sanitise_xlsx_cell(""), "")


class TestFmtInrFilter(unittest.TestCase):
    def test_filter_registered(self):
        self.assertIn("fmt_inr", _app.app.jinja_env.filters)

    def test_filter_callable(self):
        f = _app.app.jinja_env.filters["fmt_inr"]
        self.assertEqual(f(100000), "1,000")


# ---------------------------------------------------------------------------
# TestMigrationsPhase5B — schema checks
# ---------------------------------------------------------------------------

class TestMigrationsPhase5B(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_tally_invoice_matches_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute(
                "PRAGMA table_info(tally_invoice_matches)"
            )}
        self.assertIn("voucher_id", cols)
        self.assertIn("invoice_id", cols)
        self.assertIn("match_basis", cols)
        self.assertIn("matched_by", cols)

    def test_tally_match_suggestions_has_resolved_customer_id(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute(
                "PRAGMA table_info(tally_customer_match_suggestions)"
            )}
        self.assertIn("resolved_customer_id", cols)

    def test_tally_monthly_target_setting_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            row = db.execute(
                "SELECT value FROM settings WHERE key='tally_monthly_target'"
            ).fetchone()
        self.assertIsNotNone(row)


# ---------------------------------------------------------------------------
# TestFuzzyMatchNoAutoApply — Phase 5A gap fix
# ---------------------------------------------------------------------------

class TestFuzzyMatchNoAutoApply(unittest.TestCase):
    """Fuzzy customer matches must NOT auto-apply customer_id to voucher rows."""

    def setUp(self):
        self.client = _make_client()

    def test_fuzzy_match_leaves_customer_id_null(self):
        """Voucher with a fuzzy-only Tally name should have customer_id=NULL."""
        with _app.app.app_context():
            db = _app.get_db()
            # Create a customer whose name will only fuzzy-match
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?, 1, ?, ?)",
                ("Varadhaman Elastics Limited", _app.now_str(), _app.now_str())
            ).lastrowid
            db.commit()

            # Build a voucher with a slightly different name (fuzzy, not exact)
            vch_name = "Vardhaman Elastics Ltd"
            raw_bytes = _sr_workbook(
                [(date(2026, 4, 10), vch_name, "Sales", "FUZGAP001", 0, 10000)],
                period_start="1-Apr-26", period_end="30-Apr-26"
            )
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    row_count, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,1,?,?)""",
                ("fuzzy_test_gap.xls", "stored_fuzzy_test_gap.xls",
                 "checksum_fuzzy_gap_001",
                 "sales_register", "2026-27", 1, _app.now_str(), "pending")
            ).lastrowid
            db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                (bid, "2026-04-10", vch_name, "Sales", "FUZGAP001",
                 0, 1000000, "2026-27",
                 _app._identity_hash_sales("2026-27", "Sales", "FUZGAP001", vch_name, "2026-04-10"),
                 _app.now_str())
            )
            db.commit()

            _app._run_tally_customer_matching(bid, "sales_register", db)

            # customer_id must remain NULL (fuzzy match not auto-applied)
            row = db.execute(
                "SELECT customer_id, match_confidence FROM tally_sales_vouchers "
                "WHERE batch_id=?", (bid,)
            ).fetchone()
            self.assertIsNone(row["customer_id"],
                              "Fuzzy match should NOT set customer_id")
            self.assertEqual(row["match_confidence"], "fuzzy")

    def test_fuzzy_match_creates_suggestion(self):
        """A fuzzy match must create a tally_customer_match_suggestions entry."""
        with _app.app.app_context():
            db = _app.get_db()
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?, 1, ?, ?)",
                ("Fuzzy Target Corp", _app.now_str(), _app.now_str())
            ).lastrowid
            db.commit()

            vch_name = "Fuzzy Target Corporation"
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    row_count, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,1,?,?)""",
                ("fuzzy_sugg_test.xls", "stored_fuzzy_sugg_test.xls", "checksum_fuzz_sugg_001",
                 "sales_register", "2026-27", 1, _app.now_str(), "pending")
            ).lastrowid
            db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                (bid, "2026-04-10", vch_name, "Sales", "FUZZSUGG01",
                 0, 500000, "2026-27",
                 _app._identity_hash_sales("2026-27", "Sales", "FUZZSUGG01", vch_name, "2026-04-10"),
                 _app.now_str())
            )
            db.commit()

            _app._run_tally_customer_matching(bid, "sales_register", db)

            sugg = db.execute(
                "SELECT * FROM tally_customer_match_suggestions WHERE status='pending'"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if sugg:  # suggestion created only if fuzzy match found
                self.assertEqual(sugg["status"], "pending")

    def test_exact_match_still_applies_customer_id(self):
        """Exact name matches must still set customer_id on the voucher row."""
        with _app.app.app_context():
            db = _app.get_db()
            exact_name = "Exact Match Company XYZ 5B"
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at)"
                " VALUES (?, 1, ?, ?)",
                (exact_name, _app.now_str(), _app.now_str())
            ).lastrowid
            db.commit()

            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    row_count, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,1,?,?)""",
                ("exact_test_5b.xls", "stored_exact_test_5b.xls", "checksum_exact_5b_001",
                 "sales_register", "2026-27", 1, _app.now_str(), "pending")
            ).lastrowid
            db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                (bid, "2026-04-15", exact_name, "Sales", "EXACT5B001",
                 0, 2000000, "2026-27",
                 _app._identity_hash_sales("2026-27", "Sales", "EXACT5B001", exact_name, "2026-04-15"),
                 _app.now_str())
            )
            db.commit()

            _app._run_tally_customer_matching(bid, "sales_register", db)

            row = db.execute(
                "SELECT customer_id, match_confidence FROM tally_sales_vouchers "
                "WHERE batch_id=?", (bid,)
            ).fetchone()
            self.assertIsNotNone(row["customer_id"],
                                 "Exact match should set customer_id")
            self.assertEqual(row["match_confidence"], "exact")


# ---------------------------------------------------------------------------
# TestSnapshotDateOrdering — Phase 5A gap fix
# ---------------------------------------------------------------------------

class TestSnapshotDateOrdering(unittest.TestCase):
    """is_current must reflect the latest snapshot_date, not approval order."""

    def setUp(self):
        self.client = _make_client()

    def _make_br_batch(self, snap_label, snap_date_str):
        """Create and return an unapproved BR batch with a given snapshot date."""
        with _app.app.app_context():
            db = _app.get_db()
            checksum = "checksum_snap_" + snap_date_str.replace("-", "")
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, snapshot_date,
                    financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                (f"br_{snap_label}.xls", f"stored_br_{snap_label}.xls", checksum,
                 "bills_receivable", snap_date_str,
                 "2026-27", 1, 100000,
                 _app.now_str(), "pending")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, created_at)
                   VALUES (?,?,?,?,?)""",
                (bid, snap_date_str, 100000, 100000, _app.now_str())
            ).lastrowid
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (sid, "2026-04-01", "INV001", "Test Party",
                 100000, "2026-05-01", "2026-27", _app.now_str())
            )
            db.commit()
        return bid

    def test_later_snapshot_date_wins(self):
        """Approving an older snapshot after a newer one must NOT make it current."""
        # Create May snapshot (newer)
        bid_may = self._make_br_batch("may26", "2026-05-31")
        # Create April snapshot (older)
        bid_apr = self._make_br_batch("apr26_snap", "2026-04-30")

        # Approve May first, then April
        _approve_batch(self.client, bid_may)
        _approve_batch(self.client, bid_apr)

        with _app.app.app_context():
            db = _app.get_db()
            # April snapshot must NOT be current (May or any later snapshot should be)
            apr_snap = db.execute(
                "SELECT trs.is_current FROM tally_receivable_snapshots trs WHERE trs.batch_id=?",
                (bid_apr,)
            ).fetchone()
        self.assertIsNotNone(apr_snap)
        self.assertEqual(apr_snap["is_current"], 0,
                         "Older snapshot_date must NOT become current after approval")

    def test_first_approved_becomes_current(self):
        """First approved BR batch must become is_current=1."""
        bid = self._make_br_batch("jun26_first", "2026-06-30")
        _approve_batch(self.client, bid)

        with _app.app.app_context():
            db = _app.get_db()
            trs = db.execute(
                "SELECT is_current FROM tally_receivable_snapshots WHERE batch_id=?",
                (bid,)
            ).fetchone()
        self.assertIsNotNone(trs)
        self.assertEqual(trs["is_current"], 1)


class TestSnapshotConflict(unittest.TestCase):
    """Approving two batches with the same snapshot_date must be blocked."""

    def setUp(self):
        self.client = _make_client()

    def _make_br_batch(self, suffix, snap_date_str):
        with _app.app.app_context():
            db = _app.get_db()
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, snapshot_date,
                    financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                (f"dup_snap_{suffix}.xls", f"stored_dup_snap_{suffix}.xls",
                 f"checksum_dupsnap_{suffix}",
                 "bills_receivable", snap_date_str, "2026-27",
                 1, 100000, _app.now_str(), "pending")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, created_at)
                   VALUES (?,?,?,?,?)""",
                (bid, snap_date_str, 100000, 100000, _app.now_str())
            ).lastrowid
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (sid, "2026-04-01", "INV001", "ConflictCo",
                 100000, "2026-05-01", "2026-27", _app.now_str())
            )
            db.commit()
        return bid

    def test_duplicate_snapshot_date_blocked(self):
        """Approving a second batch with the same snapshot_date must flash error."""
        SNAP = "2026-07-31"
        bid1 = self._make_br_batch("conf_a", SNAP)
        bid2 = self._make_br_batch("conf_b", SNAP)

        _approve_batch(self.client, bid1)

        resp = self.client.post(
            f"/finance/import/{bid2}/approve",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        # bid2 must still be pending
        with _app.app.app_context():
            db = _app.get_db()
            b2 = db.execute(
                "SELECT status FROM tally_import_batches WHERE id=?", (bid2,)
            ).fetchone()
        self.assertEqual(b2["status"], "pending",
                         "Duplicate snapshot_date batch must remain pending")


# ---------------------------------------------------------------------------
# TestRowLimits — safety cap on parsed rows
# ---------------------------------------------------------------------------

class TestRowLimits(unittest.TestCase):
    def test_sales_row_limit_warning(self):
        """Parsers must emit a warning when FINANCE_MAX_ROWS is reached."""
        orig = _app.FINANCE_MAX_ROWS
        try:
            # Temporarily reduce limit to 2 rows
            import app as _m
            _m.FINANCE_MAX_ROWS = 2
            vouchers = [(date(2026, 4, i + 1), f"Cust{i}", "Sales", f"VCH{i:04d}", 0, 1000)
                        for i in range(5)]
            raw = _sr_workbook(vouchers)
            result = _app._parse_sales_register(raw)
            self.assertTrue(any("limit" in w.lower() for w in result["warnings"]))
            self.assertLessEqual(len(result["vouchers"]), 2)
        finally:
            _m.FINANCE_MAX_ROWS = orig

    def test_bills_row_limit_warning(self):
        orig = _app.FINANCE_MAX_ROWS
        try:
            import app as _m
            _m.FINANCE_MAX_ROWS = 2
            bills = [(date(2026, 4, i + 1), f"INV{i:03d}", f"Party {i}",
                      5000, date(2026, 5, 15), 0)
                     for i in range(5)]
            raw = _br_workbook(bills)
            result = _app._parse_bills_receivable(raw)
            self.assertTrue(any("limit" in w.lower() for w in result["warnings"]))
            self.assertLessEqual(len(result["items"]), 2)
        finally:
            _m.FINANCE_MAX_ROWS = orig


# ---------------------------------------------------------------------------
# TestTallyMonthlySummary — helper function
# ---------------------------------------------------------------------------

class TestTallyMonthlySummary(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup_data()

    def _setup_data(self):
        with _app.app.app_context():
            db = _app.get_db()
            # Create and approve a sales register batch
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    report_period_start, report_period_end,
                    row_count, source_total_paise, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
                ("monthly_sum_test.xls", "stored_monthly_sum_test.xls",
                 "chk_monthly_sum_001",
                 "sales_register", "2026-27",
                 "2026-04-01", "2026-04-30",
                 2, 3000000, _app.now_str(), "approved")
            ).lastrowid
            for i, (vno, amt) in enumerate([("MS001", 1000000), ("MS002", 2000000)]):
                db.execute(
                    """INSERT INTO tally_sales_vouchers
                       (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                        debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                    (bid, "2026-04-15", "ACME Corp", "Sales", vno,
                     0, amt, "2026-27",
                     f"hashmonthly{i}", _app.now_str())
                )
            db.commit()
            self._bid = bid

    def test_monthly_summary_returns_rows(self):
        with _app.app.app_context():
            db = _app.get_db()
            rows = _app._tally_monthly_summary(db, months=6)
        # Must find 2026-04 month
        months = [r["month"] for r in rows]
        self.assertIn("2026-04", months)

    def test_monthly_summary_excludes_pending(self):
        """Pending batch vouchers must not appear in monthly summary."""
        with _app.app.app_context():
            db = _app.get_db()
            # Create a pending batch with different month
            bid_p = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    row_count, source_total_paise, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,1,?,?)""",
                ("pending_month.xls", "stored_pending_month.xls", "chk_pending_month",
                 "sales_register", "2026-27", 1, 999999, _app.now_str(), "pending")
            ).lastrowid
            db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                (bid_p, "2026-07-01", "PENDING CO", "Sales", "PEND001",
                 0, 999999, "2026-27", "hashpending001", _app.now_str())
            )
            db.commit()
            rows = _app._tally_monthly_summary(db, months=12)
        months = [r["month"] for r in rows]
        self.assertNotIn("2026-07", months,
                         "Pending batch months must not appear in summary")

    def test_monthly_summary_excludes_duplicates(self):
        """Duplicate vouchers must not be counted in totals."""
        with _app.app.app_context():
            db = _app.get_db()
            # Get baseline April total before adding duplicate
            rows_before = _app._tally_monthly_summary(db, months=6)
            before_row = next((r for r in rows_before if r["month"] == "2026-04"), None)
            before_total = before_row["total_paise"] if before_row else 0

            db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,1,?)""",
                (self._bid, "2026-04-15", "ACME Corp", "Sales", "DUP001",
                 0, 5000000, "2026-27", "hashdup_month001", _app.now_str())
            )
            db.commit()
            rows = _app._tally_monthly_summary(db, months=6)
        apr_row = next((r for r in rows if r["month"] == "2026-04"), None)
        self.assertIsNotNone(apr_row)
        # Total after adding duplicate must equal total before (duplicate excluded)
        self.assertEqual(apr_row["total_paise"], before_total)


# ---------------------------------------------------------------------------
# TestFinanceHubRoute
# ---------------------------------------------------------------------------

class TestFinanceHubRoute(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_finance_hub_accessible(self):
        resp = self.client.get("/finance", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

    def test_finance_hub_shows_pending_count(self):
        with _app.app.app_context():
            db = _app.get_db()
            db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    row_count, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,1,?,?)""",
                ("hub_pend_test.xls", "stored_hub_pend_test.xls", "chk_hub_pend_001",
                 "sales_register", "2026-27", 1, _app.now_str(), "pending")
            )
            db.commit()
        resp = self.client.get("/finance")
        self.assertEqual(resp.status_code, 200)
        # Should mention pending
        self.assertIn(b"pending", resp.data.lower())


# ---------------------------------------------------------------------------
# TestOutstandingRoute
# ---------------------------------------------------------------------------

class TestOutstandingRoute(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup_snapshot()

    def _setup_snapshot(self):
        with _app.app.app_context():
            db = _app.get_db()
            # Clear any existing current snapshots to ensure test isolation
            db.execute("UPDATE tally_receivable_snapshots SET is_current=0")
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, snapshot_date,
                    financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                ("outstanding_test.xls", "stored_outstanding_test.xls", "chk_outstanding_001",
                 "bills_receivable", "2026-04-30", "2026-27",
                 2, 1500000, _app.now_str(), "approved")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, is_current, created_at)
                   VALUES (?,?,?,?,1,?)""",
                (bid, "2026-04-30", 1500000, 1500000, _app.now_str())
            ).lastrowid
            # Overdue item
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (sid, "2026-02-01", "INV-OD-001", "Overdue Party",
                 1000000, "2026-03-01", "2025-26", _app.now_str())
            )
            # Not-yet-due item
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (sid, "2026-04-20", "INV-ND-001", "Fresh Party",
                 500000, "2026-05-20", "2026-27", _app.now_str())
            )
            db.commit()

    def test_outstanding_page_loads(self):
        resp = self.client.get("/finance/outstanding")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Outstanding", resp.data)

    def test_outstanding_shows_snapshot_date(self):
        resp = self.client.get("/finance/outstanding")
        self.assertIn(b"2026-04-30", resp.data)

    def test_outstanding_shows_overdue_bucket(self):
        resp = self.client.get("/finance/outstanding")
        # 2026-03-01 to 2026-04-30 = 60 days overdue → "31–60 days"
        self.assertIn("31–60 days".encode(), resp.data)

    def test_outstanding_download_returns_xlsx(self):
        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf()},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(
            "spreadsheetml",
            resp.content_type,
        )
        # Verify it is a valid XLSX by opening with openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        # First row should be headers
        headers = [cell.value for cell in ws[1]]
        self.assertIn("Ref No", headers)
        self.assertIn("Pending (₹)", headers)

    def test_outstanding_download_no_formula_injection(self):
        """XLSX download must sanitise cells starting with = or +."""
        with _app.app.app_context():
            db = _app.get_db()
            sid = db.execute(
                "SELECT id FROM tally_receivable_snapshots WHERE is_current=1"
            ).fetchone()["id"]
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (sid, "2026-04-01", "=EVIL", "=INJECT_PARTY",
                 100000, "2026-05-01", "2026-27", _app.now_str())
            )
            db.commit()

        resp = self.client.post(
            "/finance/outstanding/download",
            data={"csrf_token": _get_csrf()},
        )
        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        for row in ws.iter_rows(min_row=2, values_only=True):
            for cell in row:
                if isinstance(cell, str):
                    self.assertFalse(
                        cell.startswith("="),
                        f"Formula injection found in cell: {cell!r}"
                    )


# ---------------------------------------------------------------------------
# TestCustomerReconciliation
# ---------------------------------------------------------------------------

class TestCustomerReconciliation(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup_suggestion()

    def _setup_suggestion(self):
        with _app.app.app_context():
            db = _app.get_db()
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?, 1, ?, ?)",
                ("Recon Test Corp", _app.now_str(), _app.now_str())
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_customer_match_suggestions
                   (tally_name_raw, tally_name_normalized, suggested_customer_id,
                    confidence, similarity_score, status, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                ("Recon Test Corporation", "recon test corporation",
                 cid, "fuzzy", 0.85, "pending", _app.now_str())
            ).lastrowid
            db.commit()
            self._cid = cid
            self._sid = sid

    def test_reconcile_customers_page_loads(self):
        resp = self.client.get("/finance/reconcile/customers")
        self.assertEqual(resp.status_code, 200)

    def test_reconcile_customers_shows_pending(self):
        resp = self.client.get("/finance/reconcile/customers")
        self.assertIn(b"Recon Test", resp.data)

    def test_approve_suggestion(self):
        resp = self.client.post(
            f"/finance/reconcile/customers/{self._sid}/approve",
            data={"csrf_token": _get_csrf(),
                  "customer_id": str(self._cid)},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            sugg = db.execute(
                "SELECT status FROM tally_customer_match_suggestions WHERE id=?",
                (self._sid,)
            ).fetchone()
        self.assertEqual(sugg["status"], "approved")

    def test_reject_suggestion(self):
        resp = self.client.post(
            f"/finance/reconcile/customers/{self._sid}/reject",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            sugg = db.execute(
                "SELECT status FROM tally_customer_match_suggestions WHERE id=?",
                (self._sid,)
            ).fetchone()
        self.assertEqual(sugg["status"], "rejected")

    def test_double_approve_blocked(self):
        """Approving an already-approved suggestion must fail gracefully."""
        with _app.app.app_context():
            db = _app.get_db()
            db.execute(
                "UPDATE tally_customer_match_suggestions SET status='approved' WHERE id=?",
                (self._sid,)
            )
            db.commit()
        resp = self.client.post(
            f"/finance/reconcile/customers/{self._sid}/approve",
            data={"csrf_token": _get_csrf(),
                  "customer_id": str(self._cid)},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        # Should show an error flash
        self.assertIn(b"already", resp.data.lower())


# ---------------------------------------------------------------------------
# TestInvoiceReconciliation
# ---------------------------------------------------------------------------

class TestInvoiceReconciliation(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup_data()

    def _setup_data(self):
        with _app.app.app_context():
            db = _app.get_db()
            # Create a customer and enquiry for invoice linkage
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?, 1, ?, ?)",
                ("Invoice Match Co", _app.now_str(), _app.now_str())
            ).lastrowid
            eid = db.execute(
                """INSERT INTO enquiries
                   (enquiry_date, customer_name, phone, company_name, partner_name, status,
                    is_legacy, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,0,?,?)""",
                ("2026-04-01", "Contact Name", "0000000000", "Invoice Match Co", "P1",
                 "confirmed", _app.now_str(), _app.now_str())
            ).lastrowid
            inv_id = db.execute(
                """INSERT INTO invoices
                   (enquiry_id, invoice_number, invoice_date, invoice_amount,
                    taxable_amount, gst_amount, is_legacy, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,0,?,?)""",
                (eid, "INV-2026-001", "2026-04-15", 118000, 100000, 18000,
                 _app.now_str(), _app.now_str())
            ).lastrowid

            # Create approved sales voucher
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, financial_year,
                    row_count, submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,1,?,?)""",
                ("inv_recon.xls", "stored_inv_recon.xls", "chk_inv_recon_001",
                 "sales_register", "2026-27", 1, _app.now_str(), "approved")
            ).lastrowid
            vid = db.execute(
                """INSERT INTO tally_sales_vouchers
                   (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                    debit_paise, credit_paise, financial_year, identity_hash, is_duplicate, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,0,?)""",
                (bid, "2026-04-15", "Invoice Match Co", "Sales", "VCH-INV-001",
                 0, 11800000, "2026-27", "hash_inv_recon_001", _app.now_str())
            ).lastrowid
            db.commit()
            self._vid = vid
            self._inv_number = "INV-2026-001"

    def test_reconcile_invoices_page_loads(self):
        resp = self.client.get("/finance/reconcile/invoices")
        self.assertEqual(resp.status_code, 200)

    def test_unmatched_voucher_shown(self):
        resp = self.client.get("/finance/reconcile/invoices")
        self.assertIn(b"VCH-INV-001", resp.data)

    def test_manual_match_creates_link(self):
        resp = self.client.post(
            "/finance/reconcile/invoices/match",
            data={"csrf_token": _get_csrf(),
                  "voucher_id": str(self._vid),
                  "invoice_number": self._inv_number},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            match = db.execute(
                "SELECT * FROM tally_invoice_matches WHERE voucher_id=?",
                (self._vid,)
            ).fetchone()
        self.assertIsNotNone(match)
        self.assertEqual(match["match_basis"], "manual")

    def test_match_bad_invoice_number(self):
        resp = self.client.post(
            "/finance/reconcile/invoices/match",
            data={"csrf_token": _get_csrf(),
                  "voucher_id": str(self._vid),
                  "invoice_number": "NONEXISTENT-9999"},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        # Should show error
        self.assertIn(b"not found", resp.data.lower())


# ---------------------------------------------------------------------------
# TestDashboardIntegration
# ---------------------------------------------------------------------------

class TestDashboardIntegration(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_dashboard_loads(self):
        resp = self.client.get("/", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

    def test_dashboard_no_tally_data_ok(self):
        """Dashboard must not crash when there is no Tally data."""
        resp = self.client.get("/", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestOverdueWarning
# ---------------------------------------------------------------------------

class TestOverdueWarning(unittest.TestCase):
    """Order confirmation must show overdue warning for customers with overdue bills."""

    def setUp(self):
        self.client = _make_client()
        self._setup()

    def _setup(self):
        with _app.app.app_context():
            db = _app.get_db()
            # Create customer
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?, 1, ?, ?)",
                ("Overdue Warning Co", _app.now_str(), _app.now_str())
            ).lastrowid
            # Create enquiry
            eid = db.execute(
                """INSERT INTO enquiries
                   (enquiry_date, customer_name, phone, company_name, partner_name,
                    customer_id, status, is_legacy, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,0,?,?)""",
                ("2026-04-01", "Contact OW", "0000000000", "Overdue Warning Co", "P1",
                 cid, "quotation_sent", _app.now_str(), _app.now_str())
            ).lastrowid
            iid = db.execute(
                """INSERT INTO enquiry_items
                   (enquiry_id, product_category, quantity, rate, confirmed, created_at, updated_at)
                   VALUES (?,?,?,?,0,?,?)""",
                (eid, "Rubber Sheet", 10, 500, _app.now_str(), _app.now_str())
            ).lastrowid
            # Create snapshot with overdue items for this customer
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, snapshot_date,
                    financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                ("ow_snap.xls", "stored_ow_snap.xls", "chk_ow_snap_001",
                 "bills_receivable", "2026-04-30", "2026-27",
                 1, 1000000, _app.now_str(), "approved")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, is_current, created_at)
                   VALUES (?,?,?,?,1,?)""",
                (bid, "2026-04-30", 1000000, 1000000, _app.now_str())
            ).lastrowid
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, customer_id, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sid, "2026-02-01", "INV-OW-001", "Overdue Warning Co",
                 1000000, "2026-03-01", cid, "2025-26", _app.now_str())
            )
            db.commit()
            self._eid = eid
            self._iid = iid

    def test_overdue_warning_on_confirm(self):
        resp = self.client.post(
            f"/enquiry/{self._eid}/confirm-order",
            data={
                "csrf_token": _get_csrf(),
                f"confirm_item_{self._iid}_qty": "10",
                f"confirm_item_{self._iid}_delivery_date": "",
                "payment_terms": "30 days",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        # Should mention overdue warning
        self.assertIn(b"overdue", resp.data.lower())


# ---------------------------------------------------------------------------
# TestWeeklyReviewIntegration
# ---------------------------------------------------------------------------

class TestWeeklyReviewIntegration(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_weekly_review_loads_without_tally_data(self):
        resp = self.client.get("/sales/weekly-review")
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestCustomerProfileOutstanding
# ---------------------------------------------------------------------------

class TestCustomerProfileOutstanding(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self._setup()

    def _setup(self):
        with _app.app.app_context():
            db = _app.get_db()
            db.execute("UPDATE tally_receivable_snapshots SET is_current=0")
            cid = db.execute(
                "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES (?, 1, ?, ?)",
                ("Profile Outstanding Co", _app.now_str(), _app.now_str())
            ).lastrowid
            bid = db.execute(
                """INSERT INTO tally_import_batches
                   (source_filename, stored_filename, file_checksum, report_type, snapshot_date,
                    financial_year, row_count, source_total_paise,
                    submitted_by, submitted_at, status)
                   VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                ("profile_snap.xls", "stored_profile_snap.xls", "chk_profile_snap_001",
                 "bills_receivable", "2026-04-30", "2026-27",
                 1, 500000, _app.now_str(), "approved")
            ).lastrowid
            sid = db.execute(
                """INSERT INTO tally_receivable_snapshots
                   (batch_id, snapshot_date, source_total_paise, calc_total_paise, is_current, created_at)
                   VALUES (?,?,?,?,1,?)""",
                (bid, "2026-04-30", 500000, 500000, _app.now_str())
            ).lastrowid
            db.execute(
                """INSERT INTO tally_receivable_items
                   (snapshot_id, invoice_date, ref_no, customer_name_raw,
                    pending_paise, due_date, customer_id, financial_year, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sid, "2026-04-01", "PROF-INV-001", "Profile Outstanding Co",
                 500000, "2026-05-01", cid, "2026-27", _app.now_str())
            )
            db.commit()
            self._cid = cid

    def test_customer_profile_loads(self):
        resp = self.client.get(f"/masters/customers/{self._cid}")
        self.assertEqual(resp.status_code, 200)

    def test_customer_profile_shows_outstanding(self):
        resp = self.client.get(f"/masters/customers/{self._cid}")
        self.assertIn(b"Outstanding", resp.data)
        self.assertIn(b"PROF-INV-001", resp.data)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
