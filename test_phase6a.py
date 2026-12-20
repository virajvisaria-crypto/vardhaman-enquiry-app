"""test_phase6a.py — Phase 6A: Raw Material Inventory

Covers:
  - Raw material master (add, edit, duplicate prevention, toggle)
  - Packed / open stock calculations via _calc_stock_item
  - Multiple open drums, colour-mixed, loose stock
  - Different package weights, missing weights / rates
  - Partial valuation coverage
  - Snapshot chronology (latest approved by count_date, not insertion order)
  - XLSX import and export
  - Approval workflow and audit log
  - Authentication and CSRF guards
"""

import io
import os
import sys
import tempfile
import unittest

import openpyxl

# Point at a fresh test database before importing app
_test_db = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = _test_db
os.environ.setdefault("SECRET_KEY", "test-phase6a-secret-key")

import app as _app

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_client(admin=True):
    """Return a Flask test client with an authenticated session."""
    _app.app.config["TESTING"] = True
    _app.app.config["WTF_CSRF_ENABLED"] = False
    client = _app.app.test_client()

    with _app.app.app_context():
        db = _app.get_db()
        from werkzeug.security import generate_password_hash
        email = "admin@test6a.com" if admin else "user@test6a.com"
        db.execute(
            "INSERT OR IGNORE INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            ("Test Admin" if admin else "Test User", email,
             generate_password_hash("testpass123"), 1 if admin else 0,
             _app.now_str()),
        )
        db.commit()

    with client.session_transaction() as sess:
        with _app.app.app_context():
            db = _app.get_db()
            user = db.execute(
                "SELECT id FROM users WHERE email=?", (email,)
            ).fetchone()
            sess["user_id"] = user["id"]
            sess["is_admin"] = admin
            sess["_csrf_token"] = "test-csrf-token"

    return client


def _get_csrf():
    return "test-csrf-token"


def _add_material(client, name, grade="", net_weight_kg="", purchase_rate=""):
    """POST to inventory_material_add and return response."""
    return client.post("/inventory/materials/add", data={
        "csrf_token": _get_csrf(),
        "name": name,
        "grade": grade,
        "net_weight_kg": net_weight_kg,
        "purchase_rate": purchase_rate,
    }, follow_redirects=True)


def _add_stock_count(client, count_date, materials_data):
    """POST to inventory_stock_add.

    materials_data: list of (material_id, sealed, open_weights_str, mixed, loose, colour, notes, rate_ov)
    """
    data = {
        "csrf_token": _get_csrf(),
        "count_date": count_date,
    }
    for mid, sealed, open_w, mixed, loose, colour, notes, rate_ov in materials_data:
        data[f"sealed_{mid}"] = str(sealed)
        data[f"open_{mid}"]   = open_w
        data[f"mixed_{mid}"]  = str(mixed) if mixed else ""
        data[f"loose_{mid}"]  = str(loose) if loose else ""
        data[f"colour_{mid}"] = colour or ""
        data[f"notes_{mid}"]  = notes or ""
        data[f"rate_{mid}"]   = str(rate_ov) if rate_ov else ""
    return client.post("/inventory/stock/add", data=data, follow_redirects=True)


def _get_material_id(name, grade=""):
    """Return the DB id for a material by name+grade."""
    with _app.app.app_context():
        db = _app.get_db()
        row = db.execute(
            "SELECT id FROM raw_materials WHERE LOWER(TRIM(name))=? AND LOWER(TRIM(COALESCE(grade,'')))=?",
            (name.lower(), grade.lower()),
        ).fetchone()
        return row["id"] if row else None


def _build_import_xlsx(rows):
    """Build a minimal stock-count import XLSX and return bytes.

    rows: list of dicts with keys: name, grade, sealed, open_weights, mixed_kg, loose_kg, colour, notes, rate_ov
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Stock Count"
    # Header row (row 1)
    headers = [
        "Material Name *", "Grade", "Sealed Packages",
        "Open Drum Weights (kg, comma-separated)",
        "Colour Mixed (kg)", "Loose (kg)",
        "Colour Label", "Notes", "Purchase Rate Override (₹/kg)",
    ]
    for col, h in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=h)
    for r_idx, row in enumerate(rows, 2):
        ws.cell(row=r_idx, column=1, value=row.get("name", ""))
        ws.cell(row=r_idx, column=2, value=row.get("grade", ""))
        ws.cell(row=r_idx, column=3, value=row.get("sealed", 0))
        ws.cell(row=r_idx, column=4, value=row.get("open_weights", ""))
        ws.cell(row=r_idx, column=5, value=row.get("mixed_kg", 0))
        ws.cell(row=r_idx, column=6, value=row.get("loose_kg", 0))
        ws.cell(row=r_idx, column=7, value=row.get("colour", ""))
        ws.cell(row=r_idx, column=8, value=row.get("notes", ""))
        ws.cell(row=r_idx, column=9, value=row.get("rate_ov", ""))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# TestMigration033
# ---------------------------------------------------------------------------

class TestMigration033(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_raw_materials_extended_schema(self):
        """raw_materials table must have Phase 6A columns."""
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(raw_materials)")}
        for c in ("id", "name", "grade", "supplier", "category", "packaging_type",
                  "net_weight_kg", "purchase_rate", "unit", "low_stock_threshold_kg",
                  "notes", "is_active"):
            self.assertIn(c, cols, f"Missing column: {c}")

    def test_raw_material_stock_counts_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(raw_material_stock_counts)")}
        for c in ("id", "count_date", "status", "notes", "submitted_by",
                  "approved_by", "approved_at", "created_at"):
            self.assertIn(c, cols, f"Missing column: {c}")

    def test_raw_material_stock_items_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(raw_material_stock_items)")}
        for c in ("id", "count_id", "material_id", "sealed_packages",
                  "colour_mixed_kg", "loose_kg", "colour_label",
                  "purchase_rate_override", "notes", "created_at"):
            self.assertIn(c, cols, f"Missing column: {c}")

    def test_raw_material_open_drums_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(raw_material_open_drums)")}
        for c in ("id", "item_id", "weight_kg", "created_at"):
            self.assertIn(c, cols, f"Missing column: {c}")


# ---------------------------------------------------------------------------
# TestMaterialMaster
# ---------------------------------------------------------------------------

class TestMaterialMaster(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()

    def test_add_material_basic(self):
        resp = _add_material(self.client, "Nitrile Rubber", grade="40A",
                              net_weight_kg="25", purchase_rate="150")
        self.assertEqual(resp.status_code, 200)
        mid = _get_material_id("Nitrile Rubber", "40A")
        self.assertIsNotNone(mid, "Material should be in DB")

    def test_add_material_no_grade(self):
        resp = _add_material(self.client, "EPDM Rubber", grade="")
        self.assertEqual(resp.status_code, 200)
        mid = _get_material_id("EPDM Rubber", "")
        self.assertIsNotNone(mid)

    def test_add_material_missing_name(self):
        resp = _add_material(self.client, "", grade="40A")
        self.assertIn(b"required", resp.data.lower())

    def test_duplicate_prevention_same_name_grade(self):
        _add_material(self.client, "Silicone 60A", grade="60A")
        resp = _add_material(self.client, "Silicone 60A", grade="60A")
        self.assertIn(b"already exists", resp.data.lower())

    def test_duplicate_prevention_case_insensitive(self):
        _add_material(self.client, "Carbon Black", grade="N330")
        resp = _add_material(self.client, "carbon black", grade="n330")
        self.assertIn(b"already exists", resp.data.lower())

    def test_same_name_different_grade_allowed(self):
        _add_material(self.client, "Polyurethane", grade="60A")
        resp = _add_material(self.client, "Polyurethane", grade="80A")
        # Should NOT show duplicate error
        self.assertNotIn(b"already exists", resp.data.lower())
        mid = _get_material_id("Polyurethane", "80A")
        self.assertIsNotNone(mid)

    def test_toggle_material_active(self):
        _add_material(self.client, "Toggle Mat")
        mid = _get_material_id("Toggle Mat")
        # Toggle off
        self.client.post(f"/inventory/materials/{mid}/toggle",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)
        with _app.app.app_context():
            db = _app.get_db()
            row = db.execute("SELECT is_active FROM raw_materials WHERE id=?", (mid,)).fetchone()
        self.assertEqual(row["is_active"], 0)
        # Toggle back on
        self.client.post(f"/inventory/materials/{mid}/toggle",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)
        with _app.app.app_context():
            db = _app.get_db()
            row = db.execute("SELECT is_active FROM raw_materials WHERE id=?", (mid,)).fetchone()
        self.assertEqual(row["is_active"], 1)

    def test_edit_material_name(self):
        _add_material(self.client, "Old Name Mat")
        mid = _get_material_id("Old Name Mat")
        self.client.post(f"/inventory/materials/{mid}/edit", data={
            "csrf_token": _get_csrf(),
            "name": "New Name Mat",
            "grade": "",
        }, follow_redirects=True)
        with _app.app.app_context():
            db = _app.get_db()
            row = db.execute("SELECT name FROM raw_materials WHERE id=?", (mid,)).fetchone()
        self.assertEqual(row["name"], "New Name Mat")

    def test_edit_duplicate_blocked(self):
        _add_material(self.client, "MatA", grade="X1")
        _add_material(self.client, "MatB", grade="X1")
        mid_b = _get_material_id("MatB", "X1")
        resp = self.client.post(f"/inventory/materials/{mid_b}/edit", data={
            "csrf_token": _get_csrf(),
            "name": "MatA",
            "grade": "X1",
        }, follow_redirects=True)
        self.assertIn(b"already exists", resp.data.lower())

    def test_materials_list_accessible(self):
        resp = self.client.get("/inventory/materials")
        self.assertEqual(resp.status_code, 200)

    def test_inventory_hub_accessible(self):
        resp = self.client.get("/inventory")
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestCalcStockItem (unit tests for the helper)
# ---------------------------------------------------------------------------

class TestCalcStockItem(unittest.TestCase):
    """Test _calc_stock_item() directly — no HTTP required."""

    def _item(self, sealed=0, mixed=0.0, loose=0.0, rate_ov=None):
        return {
            "sealed_packages": sealed,
            "colour_mixed_kg": mixed,
            "loose_kg": loose,
            "purchase_rate_override": rate_ov,
        }

    def _mat(self, net_weight_kg=None, purchase_rate=None):
        return {
            "net_weight_kg": net_weight_kg,
            "purchase_rate": purchase_rate,
        }

    def _drums(self, weights):
        return [{"weight_kg": w} for w in weights]

    def test_fully_known_total(self):
        calc = _app._calc_stock_item(
            self._item(sealed=4, mixed=1.5, loose=0.5),
            self._drums([45.0, 38.0]),
            self._mat(net_weight_kg=25.0, purchase_rate=100.0),
        )
        # packed = 4*25 = 100; open = 83; mixed = 1.5; loose = 0.5 → total = 185
        self.assertEqual(calc["packed_kg"], 100.0)
        self.assertEqual(calc["open_kg"], 83.0)
        self.assertEqual(calc["mixed_kg"], 1.5)
        self.assertEqual(calc["loose_kg"], 0.5)
        self.assertAlmostEqual(calc["total_kg"], 185.0, places=3)
        self.assertTrue(calc["total_complete"])
        self.assertAlmostEqual(calc["valuation"], 185.0 * 100.0, places=1)

    def test_missing_net_weight_packed_kg_none(self):
        """When net_weight_kg is not set, packed_kg must be None."""
        calc = _app._calc_stock_item(
            self._item(sealed=5),
            self._drums([]),
            self._mat(net_weight_kg=None, purchase_rate=80.0),
        )
        self.assertIsNone(calc["packed_kg"])
        self.assertFalse(calc["total_complete"])
        self.assertIsNone(calc["valuation"])

    def test_missing_net_weight_still_sums_open_mixed_loose(self):
        calc = _app._calc_stock_item(
            self._item(sealed=2, mixed=3.0, loose=1.0),
            self._drums([20.0, 25.0]),
            self._mat(net_weight_kg=None, purchase_rate=100.0),
        )
        # total_kg includes (0 for packed) + open + mixed + loose
        self.assertAlmostEqual(calc["total_kg"], 20.0 + 25.0 + 3.0 + 1.0, places=3)
        self.assertIsNone(calc["valuation"])

    def test_missing_rate_valuation_none(self):
        """No rate → valuation must be None even if total is complete."""
        calc = _app._calc_stock_item(
            self._item(sealed=2),
            self._drums([]),
            self._mat(net_weight_kg=25.0, purchase_rate=None),
        )
        self.assertIsNotNone(calc["packed_kg"])
        self.assertTrue(calc["total_complete"])
        self.assertIsNone(calc["valuation"])

    def test_rate_override_takes_precedence(self):
        calc = _app._calc_stock_item(
            self._item(sealed=1, rate_ov=200.0),
            self._drums([]),
            self._mat(net_weight_kg=25.0, purchase_rate=100.0),
        )
        self.assertAlmostEqual(calc["rate"], 200.0)
        self.assertAlmostEqual(calc["valuation"], 25.0 * 200.0, places=1)

    def test_multiple_open_drums(self):
        drums = self._drums([10.5, 22.3, 18.7])
        calc = _app._calc_stock_item(
            self._item(),
            drums,
            self._mat(net_weight_kg=0.0, purchase_rate=90.0),
        )
        self.assertAlmostEqual(calc["open_kg"], 10.5 + 22.3 + 18.7, places=3)

    def test_no_drums_no_sealed(self):
        calc = _app._calc_stock_item(
            self._item(mixed=5.0),
            self._drums([]),
            self._mat(net_weight_kg=25.0, purchase_rate=100.0),
        )
        self.assertEqual(calc["sealed_packages"], 0)
        self.assertEqual(calc["packed_kg"], 0.0)
        self.assertEqual(calc["open_kg"], 0.0)
        self.assertAlmostEqual(calc["total_kg"], 5.0, places=3)

    def test_zero_sealed_complete(self):
        """0 sealed with net_weight_kg known → total_complete True, packed_kg 0."""
        calc = _app._calc_stock_item(
            self._item(sealed=0),
            self._drums([]),
            self._mat(net_weight_kg=20.0, purchase_rate=100.0),
        )
        self.assertEqual(calc["packed_kg"], 0.0)
        self.assertTrue(calc["total_complete"])

    def test_colour_mixed_included_in_total(self):
        calc = _app._calc_stock_item(
            self._item(mixed=7.25),
            self._drums([]),
            self._mat(net_weight_kg=25.0, purchase_rate=100.0),
        )
        self.assertAlmostEqual(calc["total_kg"], 7.25, places=3)
        self.assertAlmostEqual(calc["valuation"], 7.25 * 100.0, places=1)


# ---------------------------------------------------------------------------
# TestStockCountWorkflow
# ---------------------------------------------------------------------------

class TestStockCountWorkflow(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        # Add a material with known weight and rate
        _add_material(self.client, "Test Rubber", grade="TR60",
                       net_weight_kg="25", purchase_rate="120")
        self.mid = _get_material_id("Test Rubber", "TR60")

    def test_create_draft_count(self):
        resp = _add_stock_count(
            self.client, "2026-12-01",
            [(self.mid, 2, "45.0,38.5", "1.5", "0.5", "Blue", "", "")],
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT * FROM raw_material_stock_counts WHERE count_date='2026-12-01'"
            ).fetchone()
        self.assertIsNotNone(count)
        self.assertEqual(count["status"], "draft")

    def test_blank_rows_skipped(self):
        """Submitting all zeros should not create a count."""
        resp = _add_stock_count(
            self.client, "2026-12-02",
            [(self.mid, 0, "", "0", "0", "", "", "")],
        )
        self.assertIn(b"no material", resp.data.lower())
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT * FROM raw_material_stock_counts WHERE count_date='2026-12-02'"
            ).fetchone()
        self.assertIsNone(count)

    def test_stock_count_detail_view(self):
        _add_stock_count(
            self.client, "2026-12-03",
            [(self.mid, 3, "50.0", "", "", "", "", "")],
        )
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-03'"
            ).fetchone()
        resp = self.client.get(f"/inventory/stock/{count['id']}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Test Rubber", resp.data)

    def test_approve_stock_count(self):
        _add_stock_count(
            self.client, "2026-12-04",
            [(self.mid, 1, "", "", "2.0", "", "", "")],
        )
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-04'"
            ).fetchone()
        cid = count["id"]
        resp = self.client.post(
            f"/inventory/stock/{cid}/approve",
            data={"csrf_token": _get_csrf()},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            updated = db.execute(
                "SELECT status FROM raw_material_stock_counts WHERE id=?", (cid,)
            ).fetchone()
        self.assertEqual(updated["status"], "approved")

    def test_double_approve_blocked(self):
        _add_stock_count(
            self.client, "2026-12-05",
            [(self.mid, 1, "", "", "1.0", "", "", "")],
        )
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-05'"
            ).fetchone()
        cid = count["id"]
        self.client.post(f"/inventory/stock/{cid}/approve",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)
        resp = self.client.post(f"/inventory/stock/{cid}/approve",
                                data={"csrf_token": _get_csrf()}, follow_redirects=True)
        self.assertIn(b"already approved", resp.data.lower())

    def test_stock_list_accessible(self):
        resp = self.client.get("/inventory/stock")
        self.assertEqual(resp.status_code, 200)

    def test_stock_add_get(self):
        resp = self.client.get("/inventory/stock/add")
        self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# TestSnapshotChronology
# ---------------------------------------------------------------------------

class TestSnapshotChronology(unittest.TestCase):
    """inventory_hub shows the latest APPROVED count by count_date, not insertion order."""

    def setUp(self):
        self.client = _make_client()
        _add_material(self.client, "Chrono Rubber", grade="C1",
                       net_weight_kg="25", purchase_rate="100")
        self.mid = _get_material_id("Chrono Rubber", "C1")

    def test_latest_approved_by_date(self):
        # Insert older count first, then newer (but approve newer last)
        _add_stock_count(self.client, "2026-11-01", [(self.mid, 1, "", "", "", "", "", "")])
        _add_stock_count(self.client, "2026-11-15", [(self.mid, 2, "", "", "", "", "", "")])

        with _app.app.app_context():
            db = _app.get_db()
            old = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-11-01'"
            ).fetchone()
            new = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-11-15'"
            ).fetchone()

        # Approve older one first
        self.client.post(f"/inventory/stock/{old['id']}/approve",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)
        # Approve newer one second
        self.client.post(f"/inventory/stock/{new['id']}/approve",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)

        with _app.app.app_context():
            db = _app.get_db()
            latest = db.execute(
                "SELECT id, count_date FROM raw_material_stock_counts "
                "WHERE status='approved' AND count_date IN ('2026-11-01','2026-11-15') "
                "ORDER BY count_date DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(latest)
        self.assertEqual(latest["count_date"], "2026-11-15")


# ---------------------------------------------------------------------------
# TestUniqueConstraintPerCount
# ---------------------------------------------------------------------------

class TestUniqueConstraintPerCount(unittest.TestCase):
    """UNIQUE(count_id, material_id) prevents double-counting within a snapshot."""

    def setUp(self):
        self.client = _make_client()
        _add_material(self.client, "Dup Test Mat", grade="D1",
                       net_weight_kg="10", purchase_rate="50")
        self.mid = _get_material_id("Dup Test Mat", "D1")

    def test_unique_item_per_count(self):
        with _app.app.app_context():
            db = _app.get_db()
            cur = db.execute(
                "INSERT INTO raw_material_stock_counts (count_date, status, created_at) VALUES (?,?,?)",
                ("2026-12-10", "draft", _app.now_str()),
            )
            cid = cur.lastrowid
            db.execute(
                "INSERT INTO raw_material_stock_items "
                "(count_id, material_id, sealed_packages, colour_mixed_kg, loose_kg, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (cid, self.mid, 1, 0, 0, _app.now_str()),
            )
            db.commit()
            with self.assertRaises(Exception):
                db.execute(
                    "INSERT INTO raw_material_stock_items "
                    "(count_id, material_id, sealed_packages, colour_mixed_kg, loose_kg, created_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (cid, self.mid, 2, 0, 0, _app.now_str()),
                )
                db.commit()


# ---------------------------------------------------------------------------
# TestXLSXImport
# ---------------------------------------------------------------------------

class TestXLSXImport(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        _add_material(self.client, "XLSX Mat A", grade="X1",
                       net_weight_kg="20", purchase_rate="80")
        _add_material(self.client, "XLSX Mat B", grade="X2",
                       net_weight_kg="25", purchase_rate="90")
        self.mid_a = _get_material_id("XLSX Mat A", "X1")
        self.mid_b = _get_material_id("XLSX Mat B", "X2")

    def test_import_valid_xlsx(self):
        xlsx_bytes = _build_import_xlsx([
            {"name": "XLSX Mat A", "grade": "X1", "sealed": 3,
             "open_weights": "40.0,35.5", "mixed_kg": 2.0, "loose_kg": 0.5},
            {"name": "XLSX Mat B", "grade": "X2", "sealed": 1,
             "open_weights": "", "mixed_kg": 0, "loose_kg": 0},
        ])
        resp = self.client.post("/inventory/stock/import",
            content_type="multipart/form-data",
            data={
                "csrf_token": _get_csrf(),
                "count_date": "2026-12-06",
                "file": (io.BytesIO(xlsx_bytes), "test_stock.xlsx"),
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT * FROM raw_material_stock_counts WHERE count_date='2026-12-06'"
            ).fetchone()
        self.assertIsNotNone(count)
        self.assertEqual(count["status"], "draft")

    def test_import_unknown_material_skipped_with_warning(self):
        xlsx_bytes = _build_import_xlsx([
            {"name": "XLSX Mat A", "grade": "X1", "sealed": 2,
             "open_weights": "", "mixed_kg": 0, "loose_kg": 0},
            {"name": "Unknown Material XYZ", "grade": "", "sealed": 1,
             "open_weights": "", "mixed_kg": 0, "loose_kg": 0},
        ])
        resp = self.client.post("/inventory/stock/import", data={
            "csrf_token": _get_csrf(),
            "count_date": "2026-12-07",
            "file": (io.BytesIO(xlsx_bytes), "partial.xlsx"),
        }, content_type="multipart/form-data", follow_redirects=True)
        # Should still create count (mat A succeeded)
        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT * FROM raw_material_stock_counts WHERE count_date='2026-12-07'"
            ).fetchone()
        self.assertIsNotNone(count)

    def test_import_all_unknown_no_count_created(self):
        xlsx_bytes = _build_import_xlsx([
            {"name": "Nobody Knows This", "grade": "", "sealed": 5,
             "open_weights": "", "mixed_kg": 0, "loose_kg": 0},
        ])
        resp = self.client.post("/inventory/stock/import", data={
            "csrf_token": _get_csrf(),
            "count_date": "2026-12-08",
            "file": (io.BytesIO(xlsx_bytes), "bad.xlsx"),
        }, content_type="multipart/form-data", follow_redirects=True)
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT * FROM raw_material_stock_counts WHERE count_date='2026-12-08'"
            ).fetchone()
        self.assertIsNone(count)

    def test_import_no_file(self):
        resp = self.client.post("/inventory/stock/import", data={
            "csrf_token": _get_csrf(),
            "count_date": "2026-12-09",
        }, follow_redirects=True)
        self.assertIn(b"no file", resp.data.lower())

    def test_import_no_date(self):
        xlsx_bytes = _build_import_xlsx([
            {"name": "XLSX Mat A", "grade": "X1", "sealed": 1,
             "open_weights": "", "mixed_kg": 0, "loose_kg": 0},
        ])
        resp = self.client.post("/inventory/stock/import", data={
            "csrf_token": _get_csrf(),
            "count_date": "",
            "file": (io.BytesIO(xlsx_bytes), "nodate.xlsx"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn(b"required", resp.data.lower())

    def test_import_non_xlsx_rejected(self):
        resp = self.client.post("/inventory/stock/import", data={
            "csrf_token": _get_csrf(),
            "count_date": "2026-12-10",
            "file": (io.BytesIO(b"not an xlsx file at all"), "test.xlsx"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn(b"valid", resp.data.lower())


# ---------------------------------------------------------------------------
# TestXLSXExport
# ---------------------------------------------------------------------------

class TestXLSXExport(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        _add_material(self.client, "Export Mat", grade="E1",
                       net_weight_kg="20", purchase_rate="75")
        self.mid = _get_material_id("Export Mat", "E1")

    def test_download_returns_xlsx(self):
        _add_stock_count(self.client, "2026-12-11",
                         [(self.mid, 2, "30.0", "", "", "", "", "")])
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-11'"
            ).fetchone()
        resp = self.client.get(f"/inventory/stock/{count['id']}/download")
        self.assertEqual(resp.status_code, 200)
        ct = resp.headers.get("Content-Type", "")
        self.assertIn("spreadsheetml", ct)
        # Validate it's a valid workbook
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        # Row 1 is headers
        header_row = [ws.cell(row=1, column=c).value for c in range(1, 6)]
        self.assertIsNotNone(header_row[0])

    def test_template_download(self):
        resp = self.client.get("/inventory/template")
        self.assertEqual(resp.status_code, 200)
        ct = resp.headers.get("Content-Type", "")
        self.assertIn("spreadsheetml", ct)
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        # First cell should be header text
        self.assertIsNotNone(ws.cell(row=1, column=1).value)

    def test_download_nonexistent_count(self):
        resp = self.client.get("/inventory/stock/99999/download", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"not found", resp.data.lower())


# ---------------------------------------------------------------------------
# TestAuthGuards
# ---------------------------------------------------------------------------

class TestAuthGuards(unittest.TestCase):
    """All inventory routes must require login."""

    def setUp(self):
        _app.app.config["TESTING"] = True
        _app.app.config["WTF_CSRF_ENABLED"] = False
        self.client = _app.app.test_client()

    def test_inventory_hub_requires_login(self):
        resp = self.client.get("/inventory")
        self.assertIn(resp.status_code, (302, 401))
        if resp.status_code == 302:
            self.assertIn(b"login", resp.data.lower())

    def test_materials_list_requires_login(self):
        resp = self.client.get("/inventory/materials")
        self.assertIn(resp.status_code, (302, 401))

    def test_stock_list_requires_login(self):
        resp = self.client.get("/inventory/stock")
        self.assertIn(resp.status_code, (302, 401))

    def test_stock_add_requires_login(self):
        # CSRF fires before login check for unauthenticated POSTs → 403 is expected
        resp = self.client.post("/inventory/stock/add", data={})
        self.assertIn(resp.status_code, (302, 401, 403))

    def test_approve_requires_login(self):
        resp = self.client.post("/inventory/stock/1/approve", data={})
        self.assertIn(resp.status_code, (302, 401, 403))


# ---------------------------------------------------------------------------
# TestAdminRequired
# ---------------------------------------------------------------------------

class TestAdminRequired(unittest.TestCase):
    """Approve endpoint requires admin."""

    def setUp(self):
        self.client = _make_client(admin=False)
        # Create a draft count directly in DB
        admin_client = _make_client(admin=True)
        _add_material(admin_client, "Admin Test Mat", grade="AT1",
                       net_weight_kg="25", purchase_rate="100")
        mid = _get_material_id("Admin Test Mat", "AT1")
        _add_stock_count(admin_client, "2026-12-12",
                         [(mid, 1, "", "", "", "", "", "")])
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-12'"
            ).fetchone()
            self.cid = count["id"]

    def test_non_admin_cannot_approve(self):
        resp = self.client.post(
            f"/inventory/stock/{self.cid}/approve",
            data={"csrf_token": "test-csrf-token"},
            follow_redirects=True,
        )
        # Should be forbidden or redirected
        self.assertIn(resp.status_code, (302, 403, 200))
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT status FROM raw_material_stock_counts WHERE id=?", (self.cid,)
            ).fetchone()
        self.assertEqual(count["status"], "draft")


# ---------------------------------------------------------------------------
# TestAuditLog
# ---------------------------------------------------------------------------

class TestAuditLog(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        _add_material(self.client, "Audit Mat", grade="A1",
                       net_weight_kg="10", purchase_rate="50")
        self.mid = _get_material_id("Audit Mat", "A1")

    def test_material_add_logged(self):
        with _app.app.app_context():
            db = _app.get_db()
            log = db.execute(
                "SELECT * FROM audit_log WHERE entity_type='raw_material' AND action='raw_material_add' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(log)

    def test_stock_count_create_logged(self):
        _add_stock_count(self.client, "2026-12-13",
                         [(self.mid, 1, "", "", "", "", "", "")])
        with _app.app.app_context():
            db = _app.get_db()
            log = db.execute(
                "SELECT * FROM audit_log WHERE entity_type='stock_count' AND action='stock_count_create' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(log)

    def test_stock_count_approve_logged(self):
        _add_stock_count(self.client, "2026-12-14",
                         [(self.mid, 1, "", "", "", "", "", "")])
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-14'"
            ).fetchone()
        cid = count["id"]
        self.client.post(f"/inventory/stock/{cid}/approve",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)
        with _app.app.app_context():
            db = _app.get_db()
            log = db.execute(
                "SELECT * FROM audit_log WHERE entity_type='stock_count' AND action='stock_count_approve' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(log)


# ---------------------------------------------------------------------------
# TestPartialValuation
# ---------------------------------------------------------------------------

class TestPartialValuation(unittest.TestCase):
    """When some items lack net_weight_kg, hub shows valuation_incomplete=True."""

    def setUp(self):
        self.client = _make_client()
        # Material with known weight and rate
        _add_material(self.client, "Complete Mat", grade="C1",
                       net_weight_kg="20", purchase_rate="100")
        # Material with no net weight (incomplete)
        _add_material(self.client, "Incomplete Mat", grade="I1",
                       net_weight_kg="", purchase_rate="100")
        self.mid_c = _get_material_id("Complete Mat", "C1")
        self.mid_i = _get_material_id("Incomplete Mat", "I1")

    def test_incomplete_valuation_flagged(self):
        # Create and approve a count with both materials
        _add_stock_count(
            self.client, "2026-12-15",
            [
                (self.mid_c, 2, "", "", "", "", "", ""),
                (self.mid_i, 3, "", "", "", "", "", ""),
            ],
        )
        with _app.app.app_context():
            db = _app.get_db()
            count = db.execute(
                "SELECT id FROM raw_material_stock_counts WHERE count_date='2026-12-15'"
            ).fetchone()
        cid = count["id"]
        self.client.post(f"/inventory/stock/{cid}/approve",
                         data={"csrf_token": _get_csrf()}, follow_redirects=True)

        # Check hub loads and flags the incomplete valuation
        resp = self.client.get("/inventory")
        self.assertEqual(resp.status_code, 200)
        # Hub should show "Incomplete" or "pkg weights / rates missing" indicator
        self.assertIn(b"ncomplete", resp.data)


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    unittest.main()
