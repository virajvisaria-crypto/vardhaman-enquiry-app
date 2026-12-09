"""test_phase5a.py — Phase 5A: Secure Finance Import Framework

Synthetic test data only. No real financial workbooks are read or created.
All OOXML workbooks are generated programmatically using openpyxl.
"""
import io
import os
import sys
import json
import hashlib
import tempfile
import unittest
from datetime import date, timedelta

import openpyxl

# Point at the test database before importing app
_test_db = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = _test_db
os.environ.setdefault("SECRET_KEY", "test-phase5a-secret-key")

import app as _app

# ---------------------------------------------------------------------------
# Synthetic workbook helpers
# ---------------------------------------------------------------------------

def _sr_workbook(vouchers, period_start="1-Apr-26", period_end="30-Apr-26",
                 include_total=True, total_override=None):
    """Build a synthetic Sales Register OOXML workbook and return raw bytes.

    vouchers: list of (date_val, customer, vch_type, vch_no, debit, credit)
    date_val may be a Python date, serial integer, or string.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    # Rows 1–6: company info
    ws["A1"] = "Vardhaman Elastomer LLP (Test)"
    ws["A7"] = "Sales Register"
    ws["A8"] = f"{period_start} to {period_end}"
    ws["A9"] = "Date"
    ws["B9"] = "Particulars"
    ws["C9"] = "Vch Type"
    ws["D9"] = "Vch No."
    ws["E9"] = "Debit Amount"
    ws["F9"] = "Credit Amount"
    ws["A10"] = "Date"   # second header row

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
        footer_total = total_override if total_override is not None else calc_total
        ws.cell(row=row, column=1, value="Total:")
        ws.cell(row=row, column=5, value=footer_total)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _br_workbook(bills, snapshot_date="30-Apr-26", period_start="1-Apr-26",
                 include_total=True, total_override=None):
    """Build a synthetic Bills Receivable OOXML workbook and return raw bytes.

    bills: list of (inv_date, ref_no, party_name, pending_amt, due_date, overdue_days)
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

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
    ws["A11"] = "Date"  # second header row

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
        footer_total = total_override if total_override is not None else calc_total
        ws.cell(row=row, column=3, value="Total:")
        ws.cell(row=row, column=4, value=footer_total)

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
        # Ensure a test admin user exists
        from werkzeug.security import generate_password_hash
        db.execute(
            "INSERT OR IGNORE INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES (?, ?, ?, 1, 1, ?)",
            ("Test Admin", "admin@test.com",
             generate_password_hash("testpass123"), _app.now_str()),
        )
        db.commit()

    with client.session_transaction() as sess:
        # Log in by setting session directly
        with _app.app.app_context():
            db = _app.get_db()
            user = db.execute(
                "SELECT id FROM users WHERE email='admin@test.com'"
            ).fetchone()
            sess["user_id"] = user["id"]
            sess["_csrf_token"] = "test-csrf-token"

    return client


def _get_csrf(client):
    return "test-csrf-token"


# ---------------------------------------------------------------------------
# TestMigrations
# ---------------------------------------------------------------------------

class TestMigrations(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_tally_import_batches_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = [r[1] for r in db.execute(
                "PRAGMA table_info(tally_import_batches)"
            ).fetchall()]
        for col in ("id", "report_type", "source_filename", "file_checksum",
                    "status", "submitted_by", "submitted_at"):
            self.assertIn(col, cols, f"Missing column: {col}")

    def test_tally_sales_vouchers_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = [r[1] for r in db.execute(
                "PRAGMA table_info(tally_sales_vouchers)"
            ).fetchall()]
        for col in ("id", "batch_id", "voucher_date", "customer_name_raw",
                    "voucher_type", "voucher_no", "debit_paise", "credit_paise",
                    "financial_year", "identity_hash", "is_duplicate"):
            self.assertIn(col, cols, f"Missing column: {col}")

    def test_tally_receivable_tables_exist(self):
        with _app.app.app_context():
            db = _app.get_db()
            snap_cols = [r[1] for r in db.execute(
                "PRAGMA table_info(tally_receivable_snapshots)"
            ).fetchall()]
            item_cols = [r[1] for r in db.execute(
                "PRAGMA table_info(tally_receivable_items)"
            ).fetchall()]
        self.assertIn("is_current", snap_cols)
        self.assertIn("pending_paise", item_cols)
        self.assertIn("overdue_days", item_cols)

    def test_tally_audit_table_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = [r[1] for r in db.execute(
                "PRAGMA table_info(tally_import_audit)"
            ).fetchall()]
        self.assertIn("batch_id", cols)
        self.assertIn("action", cols)

    def test_migrations_applied(self):
        with _app.app.app_context():
            db = _app.get_db()
            applied = {r[0] for r in db.execute(
                "SELECT version FROM schema_migrations"
            ).fetchall()}
        for v in (22, 23, 24, 25, 26):
            self.assertIn(v, applied, f"Migration {v} not applied")


# ---------------------------------------------------------------------------
# TestExcelDateConversion
# ---------------------------------------------------------------------------

class TestExcelDateConversion(unittest.TestCase):
    def test_serial_modern_date(self):
        # Excel serial for 2026-04-01
        # = days since 1899-12-31 (adjusted for phantom 1900-02-29)
        from app import _excel_serial_to_date
        # Build expected: date(1899,12,31) + timedelta(45_000) ≈ 2023-03-20
        # For 2026-04-01: serial = (2026-04-01 - 1899-12-31).days + 1 (Excel counts from 1)
        d = date(2026, 4, 1)
        # Reverse-calculate the serial Excel would use
        base = date(1899, 12, 31)
        serial_no_bug = (d - base).days
        # Excel adds 1 for the phantom leap day (for dates after 1900-02-28)
        serial = serial_no_bug + 1  # +1 for Excel's phantom 1900-02-29
        result = _excel_serial_to_date(serial)
        self.assertEqual(result, d)

    def test_python_date_passthrough(self):
        from app import _excel_serial_to_date
        d = date(2026, 11, 15)
        self.assertEqual(_excel_serial_to_date(d), d)

    def test_string_date_dmy(self):
        from app import _excel_serial_to_date
        self.assertEqual(_excel_serial_to_date("1-Apr-26"), date(2026, 4, 1))

    def test_string_date_iso(self):
        from app import _excel_serial_to_date
        self.assertEqual(_excel_serial_to_date("2026-09-15"), date(2026, 9, 15))

    def test_none_returns_none(self):
        from app import _excel_serial_to_date
        self.assertIsNone(_excel_serial_to_date(None))

    def test_invalid_string_returns_none(self):
        from app import _excel_serial_to_date
        self.assertIsNone(_excel_serial_to_date("not-a-date"))


# ---------------------------------------------------------------------------
# TestAmountToPaise
# ---------------------------------------------------------------------------

class TestAmountToPaise(unittest.TestCase):
    def test_integer(self):
        from app import _amount_to_paise
        self.assertEqual(_amount_to_paise(50000), 5_000_000)

    def test_float(self):
        from app import _amount_to_paise
        self.assertEqual(_amount_to_paise(123.45), 12345)

    def test_string_with_commas(self):
        from app import _amount_to_paise
        self.assertEqual(_amount_to_paise("1,23,456.78"), 12345678)

    def test_none(self):
        from app import _amount_to_paise
        self.assertEqual(_amount_to_paise(None), 0)

    def test_blank_string(self):
        from app import _amount_to_paise
        self.assertEqual(_amount_to_paise(""), 0)

    def test_precision_rounding(self):
        from app import _amount_to_paise
        # 10000.01 → 1000001 paise (string input avoids floating-point precision issues)
        self.assertEqual(_amount_to_paise("10000.01"), 1000001)


# ---------------------------------------------------------------------------
# TestFinancialYear
# ---------------------------------------------------------------------------

class TestFinancialYear(unittest.TestCase):
    def test_april_is_new_fy(self):
        from app import _sales_financial_year
        self.assertEqual(_sales_financial_year(date(2026, 4, 1)), "2026-27")

    def test_march_is_old_fy(self):
        from app import _sales_financial_year
        self.assertEqual(_sales_financial_year(date(2027, 3, 31)), "2026-27")

    def test_january_is_old_fy(self):
        from app import _sales_financial_year
        self.assertEqual(_sales_financial_year(date(2027, 1, 15)), "2026-27")

    def test_april_next_fy(self):
        from app import _sales_financial_year
        self.assertEqual(_sales_financial_year(date(2025, 4, 1)), "2025-26")


# ---------------------------------------------------------------------------
# TestSalesRegisterParsing
# ---------------------------------------------------------------------------

class TestSalesRegisterParsing(unittest.TestCase):
    def _vouchers(self):
        return [
            (date(2026, 4, 5),  "ACME Polymers Pvt Ltd",   "Sales", "SR-001", 0,       50000.00),
            (date(2026, 4, 10), "Beta Rubbers Ltd",         "Sales", "SR-002", 0,       75000.00),
            (date(2026, 4, 20), "Gamma Industries",         "Sales", "SR-003", 0,       25000.00),
        ]

    def test_basic_parse(self):
        raw = _sr_workbook(self._vouchers())
        from app import _parse_sales_register
        result = _parse_sales_register(raw)
        self.assertEqual(len(result["vouchers"]), 3)
        self.assertEqual(result["calc_total_paise"], 15_000_000)
        self.assertEqual(result["source_total_paise"], 15_000_000)
        self.assertEqual(result["financial_year"], "2026-27")

    def test_voucher_fields(self):
        raw = _sr_workbook(self._vouchers())
        from app import _parse_sales_register
        v = _parse_sales_register(raw)["vouchers"][0]
        self.assertEqual(v["voucher_date"], "2026-04-05")
        self.assertEqual(v["customer_name_raw"], "ACME Polymers Pvt Ltd")
        self.assertEqual(v["voucher_type"], "Sales")
        self.assertEqual(v["voucher_no"], "SR-001")
        self.assertEqual(v["credit_paise"], 5_000_000)
        self.assertEqual(v["financial_year"], "2026-27")

    def test_identity_hash_present(self):
        raw = _sr_workbook(self._vouchers())
        from app import _parse_sales_register
        v = _parse_sales_register(raw)["vouchers"][0]
        self.assertIsNotNone(v["identity_hash"])
        self.assertEqual(len(v["identity_hash"]), 64)  # SHA-256 hex

    def test_total_mismatch_warning(self):
        raw = _sr_workbook(self._vouchers(), total_override=99999)
        from app import _parse_sales_register
        result = _parse_sales_register(raw)
        warnings = " ".join(result["warnings"])
        self.assertIn("differ", warnings)

    def test_no_total_row_warning(self):
        raw = _sr_workbook(self._vouchers(), include_total=False)
        from app import _parse_sales_register
        result = _parse_sales_register(raw)
        warnings = " ".join(result["warnings"])
        self.assertIn("total row", warnings.lower())

    def test_excel_serial_date_conversion(self):
        # Use an Excel serial integer instead of a Python date
        from app import _excel_serial_to_date
        d = date(2026, 6, 15)
        base = date(1899, 12, 31)
        serial = (d - base).days + 1  # +1 for Excel phantom leap day
        raw = _sr_workbook([(serial, "Test Customer", "Sales", "SER-001", 0, 10000)])
        from app import _parse_sales_register
        result = _parse_sales_register(raw)
        self.assertEqual(len(result["vouchers"]), 1)
        self.assertEqual(result["vouchers"][0]["voucher_date"], "2026-06-15")

    def test_period_header_parsed(self):
        raw = _sr_workbook(self._vouchers(), period_start="1-Apr-26", period_end="30-Apr-26")
        from app import _parse_sales_register
        result = _parse_sales_register(raw)
        self.assertEqual(result["report_period_start"], "2026-04-01")
        self.assertEqual(result["report_period_end"], "2026-04-30")

    def test_not_ooxml_returns_warning(self):
        from app import _parse_sales_register
        result = _parse_sales_register(b"not an excel file at all")
        self.assertTrue(len(result["warnings"]) > 0)

    def test_empty_file_no_rows_warning(self):
        raw = _sr_workbook([])
        from app import _parse_sales_register
        result = _parse_sales_register(raw)
        warnings = " ".join(result["warnings"])
        self.assertIn("no transaction", warnings.lower())


# ---------------------------------------------------------------------------
# TestBillsReceivableParsing
# ---------------------------------------------------------------------------

class TestBillsReceivableParsing(unittest.TestCase):
    def _bills(self):
        return [
            (date(2026, 4, 5),  "INV-001", "ACME Polymers",    50000.00, date(2026, 5, 5),  30),
            (date(2026, 3, 1),  "INV-FY25","Old Invoice Co",    15000.00, date(2026, 4, 1),  60),
            (date(2026, 4, 20), "INV-003", "Beta Rubbers Ltd",  25000.00, None,               0),
            (date(2026, 4, 25), "INV-004", "Gamma Industries",  10000.00, date(2026, 5, 25),  None),
        ]

    def test_basic_parse(self):
        raw = _br_workbook(self._bills())
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        self.assertEqual(len(result["items"]), 4)
        self.assertEqual(result["calc_total_paise"], 10_000_000)

    def test_item_fields(self):
        raw = _br_workbook(self._bills())
        from app import _parse_bills_receivable
        item = _parse_bills_receivable(raw)["items"][0]
        self.assertEqual(item["invoice_date"], "2026-04-05")
        self.assertEqual(item["ref_no"], "INV-001")
        self.assertEqual(item["customer_name_raw"], "ACME Polymers")
        self.assertEqual(item["pending_paise"], 5_000_000)
        self.assertEqual(item["due_date"], "2026-05-05")
        self.assertEqual(item["overdue_days"], 30)

    def test_older_fy_bills_preserved(self):
        """Bills from earlier financial years must be preserved."""
        raw = _br_workbook(self._bills())
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        # INV-FY25 is from March 2026 (FY 2025-26)
        ref_nos = [i["ref_no"] for i in result["items"]]
        self.assertIn("INV-FY25", ref_nos)

    def test_financial_year_older_invoice(self):
        raw = _br_workbook(self._bills())
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        old = next(i for i in result["items"] if i["ref_no"] == "INV-FY25")
        self.assertEqual(old["financial_year"], "2025-26")

    def test_zero_overdue_days(self):
        raw = _br_workbook(self._bills())
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        inv003 = next(i for i in result["items"] if i["ref_no"] == "INV-003")
        self.assertEqual(inv003["overdue_days"], 0)

    def test_blank_overdue_days_is_none(self):
        raw = _br_workbook(self._bills())
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        inv004 = next(i for i in result["items"] if i["ref_no"] == "INV-004")
        # None overdue_days -> should be stored as None or 0
        self.assertIn(inv004["overdue_days"], (None, 0))

    def test_snapshot_date_parsed(self):
        raw = _br_workbook(self._bills(), snapshot_date="30-Apr-26")
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        self.assertEqual(result["snapshot_date"], "2026-04-30")

    def test_total_mismatch_warning(self):
        raw = _br_workbook(self._bills(), total_override=999)
        from app import _parse_bills_receivable
        result = _parse_bills_receivable(raw)
        warnings = " ".join(result["warnings"])
        self.assertIn("differ", warnings)


# ---------------------------------------------------------------------------
# TestDetectReportType
# ---------------------------------------------------------------------------

class TestDetectReportType(unittest.TestCase):
    def test_sales_register_detected(self):
        raw = _sr_workbook([(date(2026, 4, 1), "X", "Sales", "SR-1", 0, 100)])
        from app import _detect_tally_report_type
        self.assertEqual(_detect_tally_report_type(raw), "sales_register")

    def test_bills_receivable_detected(self):
        raw = _br_workbook([(date(2026, 4, 1), "INV-1", "X", 100, None, None)])
        from app import _detect_tally_report_type
        self.assertEqual(_detect_tally_report_type(raw), "bills_receivable")

    def test_non_ooxml_returns_none(self):
        from app import _detect_tally_report_type
        self.assertIsNone(_detect_tally_report_type(b"not excel"))

    def test_ooxml_no_title_returns_none(self):
        """OOXML file without expected row 7 title returns None."""
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A7"] = "Some Other Report"
        buf = io.BytesIO()
        wb.save(buf)
        from app import _detect_tally_report_type
        self.assertIsNone(_detect_tally_report_type(buf.getvalue()))

    def test_xls_extension_ooxml_content(self):
        """The file is detected as OOXML regardless of .xls extension."""
        raw = _sr_workbook([(date(2026, 4, 1), "X", "Sales", "SR-1", 0, 100)])
        # Content is OOXML (starts with PK\x03\x04)
        self.assertEqual(raw[:4], b"PK\x03\x04")
        from app import _detect_tally_report_type
        self.assertEqual(_detect_tally_report_type(raw), "sales_register")


# ---------------------------------------------------------------------------
# TestFileChecksum
# ---------------------------------------------------------------------------

class TestFileChecksum(unittest.TestCase):
    def test_checksum_is_sha256(self):
        from app import _file_checksum
        data = b"hello world"
        expected = hashlib.sha256(data).hexdigest()
        self.assertEqual(_file_checksum(data), expected)

    def test_different_files_different_checksum(self):
        from app import _file_checksum
        a = _sr_workbook([(date(2026, 4, 1), "A", "Sales", "1", 0, 100)])
        b = _sr_workbook([(date(2026, 4, 1), "A", "Sales", "2", 0, 200)])
        self.assertNotEqual(_file_checksum(a), _file_checksum(b))


# ---------------------------------------------------------------------------
# TestIdentityHash
# ---------------------------------------------------------------------------

class TestIdentityHash(unittest.TestCase):
    def test_same_inputs_same_hash(self):
        from app import _identity_hash_sales
        h1 = _identity_hash_sales("2026-27", "Sales", "SR-001", "ACME Co", "2026-04-05")
        h2 = _identity_hash_sales("2026-27", "Sales", "SR-001", "ACME Co", "2026-04-05")
        self.assertEqual(h1, h2)

    def test_different_vch_no_different_hash(self):
        from app import _identity_hash_sales
        h1 = _identity_hash_sales("2026-27", "Sales", "SR-001", "ACME Co", "2026-04-05")
        h2 = _identity_hash_sales("2026-27", "Sales", "SR-002", "ACME Co", "2026-04-05")
        self.assertNotEqual(h1, h2)

    def test_customer_name_case_normalized(self):
        from app import _identity_hash_sales
        h1 = _identity_hash_sales("2026-27", "Sales", "SR-001", "ACME CO LTD", "2026-04-05")
        h2 = _identity_hash_sales("2026-27", "Sales", "SR-001", "acme co ltd", "2026-04-05")
        self.assertEqual(h1, h2)


# ---------------------------------------------------------------------------
# TestAuthAndCSRF
# ---------------------------------------------------------------------------

class TestAuthAndCSRF(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_finance_hub_requires_login(self):
        client = _app.app.test_client()
        resp = client.get("/finance")
        self.assertIn(resp.status_code, (302, 401))

    def test_finance_import_requires_login(self):
        client = _app.app.test_client()
        resp = client.get("/finance/import")
        self.assertIn(resp.status_code, (302, 401))

    def test_finance_batches_requires_login(self):
        client = _app.app.test_client()
        resp = client.get("/finance/batches")
        self.assertIn(resp.status_code, (302, 401))

    def test_finance_hub_accessible_to_admin(self):
        resp = self.client.get("/finance")
        self.assertEqual(resp.status_code, 200)

    def test_finance_import_post_without_csrf_blocked(self):
        client = _app.app.test_client()
        # Logged-in but no CSRF token
        with client.session_transaction() as sess:
            with _app.app.app_context():
                db = _app.get_db()
                u = db.execute("SELECT id FROM users LIMIT 1").fetchone()
                sess["user_id"] = u["id"]
                # deliberately omit _csrf_token

        resp = client.post("/finance/import", data={})
        self.assertIn(resp.status_code, (403, 302))

    def test_finance_approve_without_csrf_blocked(self):
        resp = _app.app.test_client().post("/finance/import/1/approve", data={})
        self.assertIn(resp.status_code, (302, 403))


# ---------------------------------------------------------------------------
# TestUploadValidation
# ---------------------------------------------------------------------------

class TestUploadValidation(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def test_no_file_flashes_error(self):
        resp = self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"No files", resp.data)

    def test_non_ooxml_rejected(self):
        resp = self.client.post(
            "/finance/import",
            data={
                "csrf_token": self.csrf,
                "files": (io.BytesIO(b"This is not Excel"), "test.xls"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"not a valid Excel OOXML", resp.data)

    def test_oversized_file_rejected(self):
        # Create a fake file just over 10 MB
        big_data = b"PK\x03\x04" + b"\x00" * (10 * 1024 * 1024 + 1)
        resp = self.client.post(
            "/finance/import",
            data={
                "csrf_token": self.csrf,
                "files": (io.BytesIO(big_data), "big.xls"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"10 MB", resp.data)

    def test_unrecognized_ooxml_rejected(self):
        """Valid OOXML but no Sales Register / Bills Receivable title."""
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A7"] = "Some Other Report"
        buf = io.BytesIO()
        wb.save(buf)
        resp = self.client.post(
            "/finance/import",
            data={
                "csrf_token": self.csrf,
                "files": (io.BytesIO(buf.getvalue()), "unknown.xls"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"could not identify", resp.data)

    def test_duplicate_file_rejected(self):
        """Re-uploading the same file (same checksum) is rejected."""
        raw = _sr_workbook([(date(2026, 4, 1), "ACME", "Sales", "SR-1", 0, 10000)])
        # First upload
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "april.xls")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        # Second upload — same bytes
        resp = self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "april.xls")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"already imported", resp.data)


# ---------------------------------------------------------------------------
# TestSalesRegisterImport
# ---------------------------------------------------------------------------

class TestSalesRegisterImport(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def _upload_sr(self, vouchers, filename="sales.xls"):
        raw = _sr_workbook(vouchers)
        return self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), filename)},
            content_type="multipart/form-data",
            follow_redirects=False,
        )

    def test_sales_register_import_creates_batch(self):
        resp = self._upload_sr(
            [(date(2026, 4, 5), "ACME Polymers", "Sales", "SR-001", 0, 50000)],
            filename="sr_apr.xls",
        )
        self.assertIn(resp.status_code, (200, 302))

    def test_batch_stored_in_db(self):
        self._upload_sr(
            [(date(2026, 5, 1), "Beta Rubbers", "Sales", "MAY-001", 0, 30000)],
            filename="sr_may_unique.xls",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT * FROM tally_import_batches WHERE source_filename='sr_may_unique.xls'"
            ).fetchone()
        self.assertIsNotNone(batch)
        self.assertEqual(batch["report_type"], "sales_register")
        self.assertEqual(batch["status"], "pending")

    def test_vouchers_stored_in_db(self):
        self._upload_sr(
            [(date(2026, 6, 1), "Test Customer X", "Sales", "JUN-001", 0, 20000)],
            filename="sr_jun_check.xls",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='sr_jun_check.xls'"
            ).fetchone()
            self.assertIsNotNone(batch)
            vcount = db.execute(
                "SELECT COUNT(*) FROM tally_sales_vouchers WHERE batch_id=?", (batch["id"],)
            ).fetchone()[0]
        self.assertEqual(vcount, 1)

    def test_audit_entry_created(self):
        self._upload_sr(
            [(date(2026, 7, 1), "Audit Test Co", "Sales", "JUL-001", 0, 10000)],
            filename="sr_jul_audit.xls",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='sr_jul_audit.xls'"
            ).fetchone()
            audit = db.execute(
                "SELECT action FROM tally_import_audit WHERE batch_id=? AND action='submitted'",
                (batch["id"],)
            ).fetchone()
        self.assertIsNotNone(audit)

    def test_multi_file_upload_creates_multiple_batches(self):
        raw1 = _sr_workbook(
            [(date(2026, 8, 1), "Co A", "Sales", "AUG-01", 0, 10000)],
            period_start="1-Aug-26", period_end="31-Aug-26",
        )
        raw2 = _sr_workbook(
            [(date(2026, 9, 1), "Co B", "Sales", "SEP-01", 0, 20000)],
            period_start="1-Sep-26", period_end="30-Sep-26",
        )
        from io import BytesIO
        resp = self.client.post(
            "/finance/import",
            data={
                "csrf_token": self.csrf,
                "files": [
                    (BytesIO(raw1), "aug.xls"),
                    (BytesIO(raw2), "sep.xls"),
                ],
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT COUNT(*) FROM tally_import_batches "
                "WHERE source_filename IN ('aug.xls','sep.xls')"
            ).fetchone()[0]
        self.assertEqual(count, 2)


# ---------------------------------------------------------------------------
# TestDuplicateVoucherDetection
# ---------------------------------------------------------------------------

class TestDuplicateVoucherDetection(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def _upload_and_approve(self, vouchers, filename):
        raw = _sr_workbook(vouchers)
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), filename)},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename=?", (filename,)
            ).fetchone()
            bid = batch["id"]
        self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": self.csrf},
        )
        return bid

    def test_repeat_import_marks_duplicates(self):
        # First import (approved)
        vouchers = [(date(2026, 4, 5), "ACME Dup Test", "Sales", "DUP-001", 0, 50000)]
        self._upload_and_approve(vouchers, "dup_first.xls")

        # Second import with same vouchers (different file → different checksum via different total)
        # To get a different checksum, add a second voucher
        vouchers2 = [
            (date(2026, 4, 5), "ACME Dup Test", "Sales", "DUP-001", 0, 50000),
            (date(2026, 4, 6), "New Customer",   "Sales", "DUP-002", 0, 10000),
        ]
        raw2 = _sr_workbook(vouchers2, period_start="1-Apr-26", period_end="30-Apr-26")
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw2), "dup_second.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='dup_second.xls'"
            ).fetchone()
            dup_count = db.execute(
                "SELECT COUNT(*) FROM tally_sales_vouchers "
                "WHERE batch_id=? AND is_duplicate=1",
                (batch["id"],)
            ).fetchone()[0]
        self.assertEqual(dup_count, 1)

    def test_within_batch_duplicates_flagged(self):
        """Identical vouchers within the same file are flagged as duplicates."""
        vouchers = [
            (date(2026, 4, 5), "Same Customer", "Sales", "SAME-001", 0, 10000),
            (date(2026, 4, 5), "Same Customer", "Sales", "SAME-001", 0, 10000),
        ]
        raw = _sr_workbook(vouchers, period_start="5-Apr-26", period_end="5-Apr-26")
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "intra_dup.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='intra_dup.xls'"
            ).fetchone()
            dup_count = db.execute(
                "SELECT COUNT(*) FROM tally_sales_vouchers "
                "WHERE batch_id=? AND is_duplicate=1",
                (batch["id"],)
            ).fetchone()[0]
        self.assertEqual(dup_count, 1)  # second occurrence flagged


# ---------------------------------------------------------------------------
# TestBillsReceivableImport
# ---------------------------------------------------------------------------

class TestBillsReceivableImport(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def _upload_br(self, bills, filename, snapshot_date="30-Apr-26"):
        raw = _br_workbook(bills, snapshot_date=snapshot_date)
        return self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), filename)},
            content_type="multipart/form-data",
            follow_redirects=False,
        )

    def test_br_import_creates_batch(self):
        self._upload_br(
            [(date(2026, 4, 1), "INV-001", "ACME BR Test", 50000, None, 0)],
            filename="br_apr_a.xls",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT * FROM tally_import_batches WHERE source_filename='br_apr_a.xls'"
            ).fetchone()
        self.assertIsNotNone(batch)
        self.assertEqual(batch["report_type"], "bills_receivable")

    def test_br_snapshot_created(self):
        self._upload_br(
            [(date(2026, 4, 1), "INV-S01", "Snapshot Test", 25000, None, 0)],
            filename="br_snap_b.xls",
            snapshot_date="30-Apr-26",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='br_snap_b.xls'"
            ).fetchone()
            snap = db.execute(
                "SELECT * FROM tally_receivable_snapshots WHERE batch_id=?", (batch["id"],)
            ).fetchone()
        self.assertIsNotNone(snap)
        self.assertEqual(snap["snapshot_date"], "2026-04-30")

    def test_br_items_stored(self):
        bills = [
            (date(2026, 4, 1), "INV-I01", "Item Test Co A", 10000, None, 0),
            (date(2026, 4, 2), "INV-I02", "Item Test Co B", 20000, None, 5),
        ]
        self._upload_br(bills, filename="br_items_c.xls")
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='br_items_c.xls'"
            ).fetchone()
            snap = db.execute(
                "SELECT id FROM tally_receivable_snapshots WHERE batch_id=?", (batch["id"],)
            ).fetchone()
            count = db.execute(
                "SELECT COUNT(*) FROM tally_receivable_items WHERE snapshot_id=?",
                (snap["id"],)
            ).fetchone()[0]
        self.assertEqual(count, 2)

    def test_br_older_bills_preserved(self):
        """Bills from earlier financial years must be stored (not filtered out)."""
        bills = [
            (date(2025, 11, 1), "OLD-FY25", "Old FY Customer", 30000, None, 90),
            (date(2026, 4, 1),  "NEW-FY26", "New FY Customer", 20000, None, 0),
        ]
        self._upload_br(bills, filename="br_older_fy.xls", snapshot_date="30-Apr-26")
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='br_older_fy.xls'"
            ).fetchone()
            snap = db.execute(
                "SELECT id FROM tally_receivable_snapshots WHERE batch_id=?", (batch["id"],)
            ).fetchone()
            count = db.execute(
                "SELECT COUNT(*) FROM tally_receivable_items WHERE snapshot_id=?",
                (snap["id"],)
            ).fetchone()[0]
        self.assertEqual(count, 2)


# ---------------------------------------------------------------------------
# TestApprovalWorkflow
# ---------------------------------------------------------------------------

class TestApprovalWorkflow(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def _create_batch(self, filename="wf_test.xls"):
        # Use filename as part of voucher_no to ensure each file has a unique checksum
        vno = filename.replace(".xls", "").upper()[:12]
        raw = _sr_workbook(
            [(date(2026, 10, 1), f"Workflow Co {vno}", "Sales", vno, 0, 10000)],
            period_start="1-Oct-26", period_end="31-Oct-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), filename)},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename=?", (filename,)
            ).fetchone()
        self.assertIsNotNone(batch, f"Batch not created for {filename}")
        return batch["id"]

    def test_batch_starts_pending(self):
        bid = self._create_batch("wf_pending.xls")
        with _app.app.app_context():
            db = _app.get_db()
            status = db.execute(
                "SELECT status FROM tally_import_batches WHERE id=?", (bid,)
            ).fetchone()["status"]
        self.assertEqual(status, "pending")

    def test_approve_changes_status(self):
        bid = self._create_batch("wf_approve.xls")
        self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": self.csrf},
        )
        with _app.app.app_context():
            db = _app.get_db()
            status = db.execute(
                "SELECT status FROM tally_import_batches WHERE id=?", (bid,)
            ).fetchone()["status"]
        self.assertEqual(status, "approved")

    def test_reject_changes_status(self):
        bid = self._create_batch("wf_reject.xls")
        self.client.post(
            f"/finance/import/{bid}/reject",
            data={"csrf_token": self.csrf, "rejection_reason": "Bad data"},
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT status, rejection_reason FROM tally_import_batches WHERE id=?", (bid,)
            ).fetchone()
        self.assertEqual(batch["status"], "rejected")
        self.assertIn("Bad data", batch["rejection_reason"])

    def test_approve_logs_audit(self):
        bid = self._create_batch("wf_audit.xls")
        self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": self.csrf},
        )
        with _app.app.app_context():
            db = _app.get_db()
            audit = db.execute(
                "SELECT action FROM tally_import_audit "
                "WHERE batch_id=? AND action='approved'",
                (bid,)
            ).fetchone()
        self.assertIsNotNone(audit)

    def test_cannot_approve_twice(self):
        bid = self._create_batch("wf_double.xls")
        self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": self.csrf},
        )
        resp = self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": self.csrf},
            follow_redirects=True,
        )
        self.assertIn(b"not in pending", resp.data)

    def test_approve_bills_receivable_sets_current(self):
        raw = _br_workbook(
            [(date(2026, 4, 1), "INV-CUR-01", "Current Snap Co", 10000, None, 0)],
            snapshot_date="30-Apr-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "br_current.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='br_current.xls'"
            ).fetchone()
            bid = batch["id"]
        self.client.post(
            f"/finance/import/{bid}/approve",
            data={"csrf_token": self.csrf},
        )
        with _app.app.app_context():
            db = _app.get_db()
            snap = db.execute(
                "SELECT is_current FROM tally_receivable_snapshots WHERE batch_id=?", (bid,)
            ).fetchone()
        self.assertEqual(snap["is_current"], 1)

    def test_newer_snapshot_replaces_current(self):
        """Approving a second BR snapshot unsets the previous current flag."""
        raw1 = _br_workbook(
            [(date(2026, 4, 1), "INV-S1-01", "Snap1 Co", 10000, None, 0)],
            snapshot_date="30-Apr-26",
        )
        raw2 = _br_workbook(
            [(date(2026, 4, 1), "INV-S2-01", "Snap2 Co", 20000, None, 0)],
            snapshot_date="31-May-26",
        )
        for raw, fname in [(raw1, "br_snap1.xls"), (raw2, "br_snap2.xls")]:
            self.client.post(
                "/finance/import",
                data={"csrf_token": self.csrf,
                      "files": (io.BytesIO(raw), fname)},
                content_type="multipart/form-data",
            )
        with _app.app.app_context():
            db = _app.get_db()
            b1 = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='br_snap1.xls'"
            ).fetchone()
            b2 = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='br_snap2.xls'"
            ).fetchone()
        # Approve snap1 then snap2
        self.client.post(
            f"/finance/import/{b1['id']}/approve",
            data={"csrf_token": self.csrf},
        )
        self.client.post(
            f"/finance/import/{b2['id']}/approve",
            data={"csrf_token": self.csrf},
        )
        with _app.app.app_context():
            db = _app.get_db()
            snaps = db.execute(
                "SELECT batch_id, is_current FROM tally_receivable_snapshots "
                "WHERE batch_id IN (?,?)", (b1["id"], b2["id"])
            ).fetchall()
            is_current_flags = [s["is_current"] for s in snaps]
            snap2_current = next(
                (s["is_current"] for s in snaps if s["batch_id"] == b2["id"]), 0
            )
        self.assertEqual(sum(is_current_flags), 1)  # exactly one is current
        self.assertEqual(snap2_current, 1)  # snap2 (most recent) should be current


# ---------------------------------------------------------------------------
# TestBatchPreviewPage
# ---------------------------------------------------------------------------

class TestBatchPreviewPage(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def test_preview_page_loads(self):
        raw = _sr_workbook(
            [(date(2026, 11, 1), "Preview Co", "Sales", "PV-001", 0, 10000)],
            period_start="1-Nov-26", period_end="30-Nov-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "preview_test.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='preview_test.xls'"
            ).fetchone()
        resp = self.client.get(f"/finance/import/{batch['id']}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Preview", resp.data)
        self.assertIn(b"preview_test.xls", resp.data)

    def test_nonexistent_batch_404(self):
        resp = self.client.get("/finance/import/999999")
        self.assertEqual(resp.status_code, 404)

    def test_batches_list_loads(self):
        resp = self.client.get("/finance/batches")
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestHistoricalRecordsUnchanged
# ---------------------------------------------------------------------------

class TestHistoricalRecordsUnchanged(unittest.TestCase):
    """Finance import must not modify existing enquiry, order or invoice records."""

    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)

    def _count_enquiries(self):
        with _app.app.app_context():
            db = _app.get_db()
            return db.execute("SELECT COUNT(*) FROM enquiries").fetchone()[0]

    def _count_invoices(self):
        with _app.app.app_context():
            db = _app.get_db()
            return db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]

    def test_enquiries_unchanged_after_import(self):
        before = self._count_enquiries()
        raw = _sr_workbook(
            [(date(2026, 4, 1), "History Co", "Sales", "HIST-001", 0, 100)],
            period_start="1-Apr-26", period_end="30-Apr-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "hist_enq.xls")},
            content_type="multipart/form-data",
        )
        self.assertEqual(self._count_enquiries(), before)

    def test_invoices_unchanged_after_import(self):
        before = self._count_invoices()
        raw = _br_workbook(
            [(date(2026, 4, 1), "INV-NM-01", "No Match Co", 5000, None, 0)],
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "hist_inv.xls")},
            content_type="multipart/form-data",
        )
        self.assertEqual(self._count_invoices(), before)

    def test_enquiries_unchanged_after_approve(self):
        before = self._count_enquiries()
        raw = _sr_workbook(
            [(date(2026, 4, 1), "Approve Hist Co", "Sales", "APH-001", 0, 100)],
            period_start="1-Apr-26", period_end="30-Apr-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "hist_app.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='hist_app.xls'"
            ).fetchone()
        self.client.post(
            f"/finance/import/{batch['id']}/approve",
            data={"csrf_token": self.csrf},
        )
        self.assertEqual(self._count_enquiries(), before)


# ---------------------------------------------------------------------------
# TestCustomerMatching
# ---------------------------------------------------------------------------

class TestCustomerMatching(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.csrf = _get_csrf(self.client)
        # Create a known customer
        with _app.app.app_context():
            db = _app.get_db()
            ts = _app.now_str()
            db.execute(
                "INSERT OR IGNORE INTO customers "
                "(company_name, is_active, created_at, updated_at) VALUES (?,1,?,?)",
                ("Exact Match Polymers Pvt Ltd", ts, ts),
            )
            db.commit()

    def test_exact_customer_match(self):
        raw = _sr_workbook(
            [(date(2026, 4, 1), "Exact Match Polymers Pvt Ltd", "Sales", "EM-001", 0, 10000)],
            period_start="1-Apr-26", period_end="30-Apr-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "cust_exact.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='cust_exact.xls'"
            ).fetchone()
            voucher = db.execute(
                "SELECT customer_id, match_confidence FROM tally_sales_vouchers WHERE batch_id=?",
                (batch["id"],)
            ).fetchone()
        self.assertIsNotNone(voucher["customer_id"])
        self.assertEqual(voucher["match_confidence"], "exact")

    def test_unmatched_customer_stored_without_error(self):
        raw = _sr_workbook(
            [(date(2026, 4, 1), "Completely Unknown Company XYZ", "Sales", "UN-001", 0, 500)],
            period_start="1-Apr-26", period_end="30-Apr-26",
        )
        self.client.post(
            "/finance/import",
            data={"csrf_token": self.csrf,
                  "files": (io.BytesIO(raw), "cust_none.xls")},
            content_type="multipart/form-data",
        )
        with _app.app.app_context():
            db = _app.get_db()
            batch = db.execute(
                "SELECT id FROM tally_import_batches WHERE source_filename='cust_none.xls'"
            ).fetchone()
            voucher = db.execute(
                "SELECT customer_id, match_confidence FROM tally_sales_vouchers WHERE batch_id=?",
                (batch["id"],)
            ).fetchone()
        self.assertIsNone(voucher["customer_id"])
        self.assertEqual(voucher["match_confidence"], "none")


# ---------------------------------------------------------------------------
# TestGitignoreProtection
# ---------------------------------------------------------------------------

class TestGitignoreProtection(unittest.TestCase):
    def test_finance_uploads_in_gitignore(self):
        gitignore_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), ".gitignore"
        )
        with open(gitignore_path) as f:
            content = f.read()
        self.assertIn("finance_uploads/", content)

    def test_db_files_in_gitignore(self):
        gitignore_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), ".gitignore"
        )
        with open(gitignore_path) as f:
            content = f.read()
        self.assertIn("*.db", content)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def run_suite():
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    test_classes = [
        TestMigrations,
        TestExcelDateConversion,
        TestAmountToPaise,
        TestFinancialYear,
        TestSalesRegisterParsing,
        TestBillsReceivableParsing,
        TestDetectReportType,
        TestFileChecksum,
        TestIdentityHash,
        TestAuthAndCSRF,
        TestUploadValidation,
        TestSalesRegisterImport,
        TestDuplicateVoucherDetection,
        TestBillsReceivableImport,
        TestApprovalWorkflow,
        TestBatchPreviewPage,
        TestHistoricalRecordsUnchanged,
        TestCustomerMatching,
        TestGitignoreProtection,
    ]
    for cls in test_classes:
        suite.addTests(loader.loadTestsFromTestCase(cls))

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    # Clean up test DB
    try:
        if os.path.exists(_test_db):
            os.unlink(_test_db)
    except OSError:
        pass

    return result


if __name__ == "__main__":
    result = run_suite()
    sys.exit(0 if result.wasSuccessful() else 1)
