"""
Staging-only demo data seeder.

Usage (run via Railway CLI after create_admin.py):
    railway run --service <staging-service-id> python seed_demo.py

Safety guards:
  - Requires STAGING=1 env var — exits non-zero without it.
  - Checks settings table for 'demo_seed_version' sentinel — idempotent on restart.
  - Uses only synthetic names; no real customer names, financial figures or records.

Do NOT run against production. The STAGING guard makes this impossible without
deliberately setting STAGING=1 on a production server.
"""

import os
import sys
import sqlite3
import hashlib
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

# ── Safety guard ─────────────────────────────────────────────────────────────
if not os.environ.get("STAGING"):
    print("ERROR: STAGING env var not set. Refusing to seed non-staging database.")
    sys.exit(1)

DEMO_SEED_VERSION = "1"

IST = ZoneInfo("Asia/Kolkata")

def now_str():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")

DB_PATH = os.environ.get(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "vardhaman.db"),
)
FEEDBACK_UPLOAD_DIR = os.environ.get(
    "FEEDBACK_UPLOAD_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "feedback_uploads"),
)

conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row
conn.execute("PRAGMA foreign_keys = ON")

# ── Idempotency check ─────────────────────────────────────────────────────────
existing = conn.execute(
    "SELECT value FROM settings WHERE key='demo_seed_version'"
).fetchone()
if existing and existing["value"] == DEMO_SEED_VERSION:
    print(f"Demo data already seeded (version {DEMO_SEED_VERSION}). Nothing to do.")
    conn.close()
    sys.exit(0)

print(f"Seeding demo data (version {DEMO_SEED_VERSION})...")

ts = now_str()
today = date.today()

# ── Helper to get first user (admin) id ───────────────────────────────────────
admin_row = conn.execute("SELECT id FROM users WHERE is_admin=1 LIMIT 1").fetchone()
if not admin_row:
    print("ERROR: No admin user found. Run create_admin.py first.")
    conn.close()
    sys.exit(1)
admin_id = admin_row["id"]


# ── 1. Salespeople ────────────────────────────────────────────────────────────
sp_names = [
    ("Priya Sharma",  20000.0, 500000.0, 5.0),
    ("Rahul Mehta",   18000.0, 400000.0, 4.5),
]
sp_ids = {}
for name, salary, qtarget, comm_pct in sp_names:
    row = conn.execute("SELECT id FROM salespersons WHERE name=?", (name,)).fetchone()
    if row:
        sp_ids[name] = row["id"]
    else:
        cur = conn.execute(
            "INSERT INTO salespersons (name, is_active, monthly_salary, quarterly_target, default_commission_pct, created_at, updated_at) VALUES (?,1,?,?,?,?,?)",
            (name, salary, qtarget, comm_pct, ts, ts),
        )
        sp_ids[name] = cur.lastrowid
conn.commit()
print(f"  Salespeople: {list(sp_ids.keys())}")


# ── 2. Customers ──────────────────────────────────────────────────────────────
customer_data = [
    ("Acme Polymers Pvt Ltd",      "Polymer Solutions", "Amit Verma",   "9800001111", "amit@acmepolymers.example"),
    ("Bharat Rubber Works",        "Rubber Products",   "Sunita Nair",  "9800002222", "sunita@bharatrubber.example"),
    ("Chandra Fabricators Ltd",    "Metal Fabrication", "Kiran Chandra","9800003333", "kiran@chandrafab.example"),
    ("Delta Seals & Gaskets",      "Sealing Solutions", "Meena Patel",  "9800004444", "meena@deltaseals.example"),
]
cust_ids = {}
industry_row = conn.execute("SELECT id FROM industries WHERE name='Engineering & OEM' LIMIT 1").fetchone()
industry_id = industry_row["id"] if industry_row else None

for company, _sector, contact, phone, email in customer_data:
    row = conn.execute("SELECT id FROM customers WHERE company_name=?", (company,)).fetchone()
    if row:
        cust_ids[company] = row["id"]
    else:
        cur = conn.execute(
            "INSERT INTO customers (company_name, industry_id, contact_person, phone, email, is_active, created_at, updated_at) VALUES (?,?,?,?,?,1,?,?)",
            (company, industry_id, contact, phone, email, ts, ts),
        )
        cust_ids[company] = cur.lastrowid
conn.commit()
print(f"  Customers: {list(cust_ids.keys())}")

# Customer aliases (for Tally matching demo)
alias_map = {
    "Acme Polymers Pvt Ltd": "ACME POLYMERS PVT LTD",
    "Bharat Rubber Works": "BHARAT RUBBER WORKS",
}
for company, alias in alias_map.items():
    cid = cust_ids.get(company)
    if cid:
        exists = conn.execute("SELECT id FROM customer_aliases WHERE alias=?", (alias,)).fetchone()
        if not exists:
            conn.execute("INSERT INTO customer_aliases (customer_id, alias) VALUES (?,?)", (cid, alias))
conn.commit()


# ── 3. Product categories (use existing seeded ones) ─────────────────────────
pc_rows = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM product_categories")}
st_rows = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM supply_types")}
unit_rows = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM units")}
source_rows = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM enquiry_sources")}

rollers_id    = pc_rows.get("Rollers & Cylinders") or list(pc_rows.values())[0]
orings_id     = pc_rows.get("O-Rings")             or list(pc_rows.values())[0]
sheets_id     = pc_rows.get("Sheets")              or list(pc_rows.values())[0]
new_product_st = st_rows.get("New Product")        or list(st_rows.values())[0]
recoat_st     = st_rows.get("Recoating")           or list(st_rows.values())[0]
nos_unit_id   = unit_rows.get("Nos.")              or list(unit_rows.values())[0]
indiamartid   = source_rows.get("IndiaMART")       or list(source_rows.values())[0]
existingcid   = source_rows.get("Existing customer") or list(source_rows.values())[0]

sp1 = sp_ids["Priya Sharma"]
sp2 = sp_ids["Rahul Mehta"]
c1 = cust_ids["Acme Polymers Pvt Ltd"]
c2 = cust_ids["Bharat Rubber Works"]
c3 = cust_ids["Chandra Fabricators Ltd"]
c4 = cust_ids["Delta Seals & Gaskets"]


# ── 4. Enquiries + items ──────────────────────────────────────────────────────
def _make_enq(customer_name, company_name, customer_id, salesperson_id,
              status, product_category, specs, rate, quantity,
              enquiry_date, source_id, next_followup=None, lost_reason_text=None,
              pc_id=None, st_id=None):
    row = conn.execute(
        "SELECT id FROM enquiries WHERE customer_name=? AND company_name=? AND enquiry_date=?",
        (customer_name, company_name, enquiry_date),
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        """INSERT INTO enquiries (customer_name, company_name, phone, product_category, specs,
           rate, rate_unit, partner_name, user_id, created_at, updated_at,
           enquiry_date, status, enquiry_source_id, salesperson_id, customer_id,
           next_followup_date, lost_reason_text, quantity, is_legacy)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
        (customer_name, company_name, "9800000000", product_category, specs,
         rate, "per piece", "Demo Partner", admin_id, ts, ts,
         enquiry_date, status, source_id, salesperson_id, customer_id,
         next_followup, lost_reason_text, quantity),
    )
    enq_id = cur.lastrowid
    conn.execute(
        """INSERT INTO enquiry_items (enquiry_id, product_category, specs, rate, rate_unit,
           quantity, confirmed, dispatched, created_at, updated_at,
           product_category_id, supply_type_id)
           VALUES (?,?,?,?,?,?,0,0,?,?,?,?)""",
        (enq_id, product_category, specs, rate, "per piece", quantity, ts, ts, pc_id, st_id),
    )
    return enq_id

enq_data = [
    # (label, cust_name, company, cust_id, sp_id, status, pc, specs, rate, qty, date, src_id, followup, lost_text, pc_id, st_id)
    ("open1",
     "Amit Verma", "Acme Polymers Pvt Ltd", c1, sp1,
     "qualified", "Rollers & Cylinders", "PU roller 200mm dia, Shore 60A", 4500.0, 10,
     str(today - timedelta(days=5)), indiamartid,
     str(today + timedelta(days=2)), None, rollers_id, new_product_st),

    ("followup_overdue",
     "Sunita Nair", "Bharat Rubber Works", c2, sp1,
     "qualified", "O-Rings", "NBR O-ring 50x3mm, qty 500", 12.0, 500,
     str(today - timedelta(days=20)), indiamartid,
     str(today - timedelta(days=5)), None, orings_id, new_product_st),  # overdue follow-up

    ("quoted",
     "Kiran Chandra", "Chandra Fabricators Ltd", c3, sp2,
     "qualified", "Sheets", "PU sheet 1000x500x20mm", 8500.0, 5,
     str(today - timedelta(days=30)), existingcid,
     str(today + timedelta(days=7)), None, sheets_id, new_product_st),

    ("confirmed",
     "Meena Patel", "Delta Seals & Gaskets", c4, sp2,
     "confirmed", "Rollers & Cylinders", "PU coated roller 300mm L, recoating", 6200.0, 4,
     str(today - timedelta(days=45)), existingcid,
     None, None, rollers_id, recoat_st),

    ("lost",
     "Amit Verma", "Acme Polymers Pvt Ltd", c1, sp1,
     "lost", "O-Rings", "Silicone O-ring 30x2.5mm", 8.0, 1000,
     str(today - timedelta(days=60)), indiamartid,
     None, "Customer went with a cheaper alternative", orings_id, new_product_st),
]

enq_ids = {}
for label, *args in enq_data:
    row = conn.execute(
        "SELECT id FROM enquiries WHERE customer_name=? AND company_name=? AND enquiry_date=?",
        (args[0], args[1], args[7]),
    ).fetchone()
    if row:
        enq_ids[label] = row["id"]
    else:
        enq_ids[label] = _make_enq(*args)
conn.commit()
print(f"  Enquiries: {list(enq_ids.keys())}")


# ── 5. Follow-up log entries ──────────────────────────────────────────────────
def _add_followup(enq_id, fdate, outcome, notes, next_date):
    exists = conn.execute(
        "SELECT id FROM enquiry_followups WHERE enquiry_id=? AND followup_date=?",
        (enq_id, fdate),
    ).fetchone()
    if not exists:
        conn.execute(
            "INSERT INTO enquiry_followups (enquiry_id, followup_date, outcome, notes, next_followup_date, user_id, user_name, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (enq_id, fdate, outcome, notes, next_date, admin_id, "Demo Admin", ts),
        )

_add_followup(enq_ids["followup_overdue"],
              str(today - timedelta(days=15)), "No response",
              "Called twice, no answer. Will try again next week.",
              str(today - timedelta(days=5)))
_add_followup(enq_ids["quoted"],
              str(today - timedelta(days=20)), "Positive",
              "Customer reviewed quotation. Requested minor spec change.",
              str(today + timedelta(days=7)))
conn.commit()


# ── 6. Quotations ─────────────────────────────────────────────────────────────
def _make_quotation(enq_id, version, status, sent_date, pc, specs, qty, rate, notes=""):
    exists = conn.execute(
        "SELECT id FROM quotations WHERE enquiry_id=? AND version=?", (enq_id, version)
    ).fetchone()
    if exists:
        return exists["id"]
    cur = conn.execute(
        """INSERT INTO quotations (enquiry_id, version, status, sent_date, created_by_user_id,
           created_by_name, payment_terms, advance_pct, balance_days, total_value, notes, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (enq_id, version, status, sent_date, admin_id, "Demo Admin",
         "50% advance, 50% on delivery", 50.0, 30, rate * qty, notes, ts, ts),
    )
    qid = cur.lastrowid
    conn.execute(
        """INSERT INTO quotation_items (quotation_id, product_category, specs, quantity, unit, rate, rate_unit, line_value, sort_order)
           VALUES (?,?,?,?,?,?,?,?,0)""",
        (qid, pc, specs, qty, "Nos.", rate, "per piece", rate * qty),
    )
    return qid

# Quotation v1 for quoted enquiry (sent)
q_v1 = _make_quotation(
    enq_ids["quoted"], 1, "sent",
    str(today - timedelta(days=25)),
    "Sheets", "PU sheet 1000x500x20mm — grade PU70", 5, 8000.0,
    "Price valid 30 days."
)
# Quotation v2 for quoted enquiry (revised, draft)
q_v2 = _make_quotation(
    enq_ids["quoted"], 2, "draft",
    None,
    "Sheets", "PU sheet 1000x500x20mm — grade PU80 (revised)", 5, 8500.0,
    "Revised grade per customer request."
)
conn.commit()
print("  Quotations: v1 (sent) + v2 (draft revision)")


# ── 7. Confirmed order + partial dispatch ─────────────────────────────────────
# Get the enquiry_item id for the confirmed enquiry
conf_item = conn.execute(
    "SELECT id FROM enquiry_items WHERE enquiry_id=? LIMIT 1", (enq_ids["confirmed"],)
).fetchone()
if conf_item:
    conf_item_id = conf_item["id"]
    # Mark item confirmed
    conn.execute(
        "UPDATE enquiry_items SET confirmed=1, confirmed_qty=4, confirmed_date=?, confirmed_rate=6200.0 WHERE id=?",
        (str(today - timedelta(days=40)), conf_item_id),
    )
    conn.commit()
    # Create order
    order_row = conn.execute(
        "SELECT id FROM orders WHERE enquiry_id=?", (enq_ids["confirmed"],)
    ).fetchone()
    if not order_row:
        conn.execute(
            "INSERT INTO orders (enquiry_id, status, advance_received, advance_received_date, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (enq_ids["confirmed"], "open", 1, str(today - timedelta(days=38)), ts, ts),
        )
        conn.commit()
        order_row = conn.execute(
            "SELECT id FROM orders WHERE enquiry_id=?", (enq_ids["confirmed"],)
        ).fetchone()
    # Partial dispatch (2 of 4)
    dispatch_exists = conn.execute(
        "SELECT id FROM dispatches WHERE enquiry_item_id=?", (conf_item_id,)
    ).fetchone()
    if not dispatch_exists:
        conn.execute(
            "INSERT INTO dispatches (enquiry_id, enquiry_item_id, dispatch_date, quantity, dispatch_ref, user_id, user_name, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (enq_ids["confirmed"], conf_item_id, str(today - timedelta(days=20)),
             2, "DSP-001", admin_id, "Demo Admin", "Partial dispatch — 2 of 4 rollers", ts),
        )
        conn.commit()
    print("  Order + partial dispatch (2 of 4)")


# ── 8. Invoices ───────────────────────────────────────────────────────────────
def _make_invoice(enq_id, item_id, inv_no, inv_date, amount):
    exists = conn.execute(
        "SELECT id FROM invoices WHERE invoice_number=?", (inv_no,)
    ).fetchone()
    if not exists:
        conn.execute(
            "INSERT INTO invoices (enquiry_id, enquiry_item_id, invoice_number, invoice_date, amount, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (enq_id, item_id, inv_no, inv_date, amount, ts, ts),
        )
    conn.commit()

conf_enq_item = conn.execute(
    "SELECT id FROM enquiry_items WHERE enquiry_id=? LIMIT 1", (enq_ids["confirmed"],)
).fetchone()
if conf_enq_item:
    _make_invoice(enq_ids["confirmed"], conf_enq_item["id"],
                  "INV-DEMO-001", str(today - timedelta(days=18)), 2 * 6200.0 * 1.18)
    _make_invoice(enq_ids["confirmed"], conf_enq_item["id"],
                  "INV-DEMO-002", str(today - timedelta(days=5)),  2 * 6200.0 * 1.18)
print("  Invoices: INV-DEMO-001, INV-DEMO-002")


# ── 9. Salesperson quarterly targets ─────────────────────────────────────────
# FY 2026-27 targets
target_data = [
    (sp1, 2026, 1, 500000.0),
    (sp1, 2026, 2, 550000.0),
    (sp1, 2026, 3, 600000.0),
    (sp2, 2026, 1, 400000.0),
    (sp2, 2026, 2, 420000.0),
    (sp2, 2026, 3, 450000.0),
]
for sp_id, year, q, target in target_data:
    exists = conn.execute(
        "SELECT id FROM salesperson_quarterly_targets WHERE salesperson_id=? AND year=? AND quarter=?",
        (sp_id, year, q),
    ).fetchone()
    if not exists:
        conn.execute(
            "INSERT INTO salesperson_quarterly_targets (salesperson_id, year, quarter, target_amount) VALUES (?,?,?,?)",
            (sp_id, year, q, target),
        )
conn.commit()
print("  Salesperson quarterly targets: 2026 Q1-Q3")


# ── 10. Customer-specific commission rate (Chandra Fabricators) ───────────────
exists = conn.execute(
    "SELECT id FROM salesperson_commission_rates WHERE salesperson_id=? AND customer_id=?",
    (sp2, c3),
).fetchone()
if not exists:
    conn.execute(
        "INSERT INTO salesperson_commission_rates (salesperson_id, customer_id, commission_pct, effective_from, notes, created_at) VALUES (?,?,?,?,?,?)",
        (sp2, c3, 6.0, str(today - timedelta(days=90)), "Special rate for Chandra Fabricators", ts),
    )
conn.commit()
print("  Commission rate: Rahul Mehta / Chandra Fabricators Ltd = 6%")


# ── 11. Tally import batch — Sales Register ───────────────────────────────────
batch_sr_row = conn.execute(
    "SELECT id FROM tally_import_batches WHERE source_filename='demo_sales_register_2026.xlsx'",
).fetchone()
if not batch_sr_row:
    cur = conn.execute(
        """INSERT INTO tally_import_batches
           (report_type, source_filename, stored_filename, file_checksum,
            report_period_start, report_period_end, financial_year,
            source_total_paise, calc_total_paise, row_count, status,
            submitted_by, approved_by, submitted_at, approved_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("sales_register", "demo_sales_register_2026.xlsx",
         "demo_sales_register_2026_stored.xlsx",
         hashlib.sha256(b"demo_sales_register").hexdigest(),
         str(today.replace(month=4, day=1) if today.month >= 4 else today.replace(year=today.year-1, month=4, day=1)),
         str(today - timedelta(days=1)),
         "2026-27" if today.month >= 4 else "2025-26",
         3_55_00_000, 3_55_00_000, 6, "approved",
         admin_id, admin_id, ts, ts),
    )
    batch_sr_id = cur.lastrowid
    conn.commit()

    # Seed 6 vouchers (synthetic customer names matching our demo customers)
    vouchers = [
        # (date, customer_raw, vch_no, debit_paise, cust_id, match)
        (str(today - timedelta(days=55)), "ACME POLYMERS PVT LTD",    "VCH-001", 59000_00, c1, "exact"),
        (str(today - timedelta(days=50)), "BHARAT RUBBER WORKS",       "VCH-002", 63540_00, c2, "exact"),
        (str(today - timedelta(days=42)), "CHANDRA FABRICATORS LTD",   "VCH-003", 100300_00, c3, "exact"),
        (str(today - timedelta(days=35)), "DELTA SEALS GASKETS",        "VCH-004", 72900_00, None, "fuzzy"),
        (str(today - timedelta(days=28)), "ACME POLYMERS PVT LTD",    "VCH-005", 48200_00, c1, "exact"),
        (str(today - timedelta(days=10)), "BHARAT RUBBER WORKS",       "VCH-006", 11060_00, c2, "exact"),
    ]
    fy = "2026-27" if today.month >= 4 else "2025-26"
    for vdate, cname_raw, vno, debit, cid, conf in vouchers:
        h = hashlib.sha256(f"|{fy}|Sales|{vno}|{cname_raw.lower()}|{vdate}|".encode()).hexdigest()
        conn.execute(
            """INSERT INTO tally_sales_vouchers
               (batch_id, voucher_date, customer_name_raw, voucher_type, voucher_no,
                debit_paise, credit_paise, financial_year, identity_hash,
                customer_id, match_confidence, is_duplicate, created_at)
               VALUES (?,?,?,?,?,?,0,?,?,?,?,0,?)""",
            (batch_sr_id, vdate, cname_raw, "Sales", vno, debit, fy, h, cid, conf, ts),
        )
    conn.commit()
    print("  Tally Sales Register: 6 vouchers (approved batch)")
else:
    batch_sr_id = batch_sr_row["id"]
    print("  Tally Sales Register: already seeded")


# ── 12. Tally Bills Receivable snapshot ───────────────────────────────────────
batch_br_row = conn.execute(
    "SELECT id FROM tally_import_batches WHERE source_filename='demo_bills_receivable.xlsx'",
).fetchone()
if not batch_br_row:
    snap_date = str(today - timedelta(days=1))
    cur = conn.execute(
        """INSERT INTO tally_import_batches
           (report_type, source_filename, stored_filename, file_checksum,
            snapshot_date, financial_year,
            source_total_paise, calc_total_paise, row_count, status,
            submitted_by, approved_by, submitted_at, approved_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("bills_receivable", "demo_bills_receivable.xlsx",
         "demo_bills_receivable_stored.xlsx",
         hashlib.sha256(b"demo_bills_receivable").hexdigest(),
         snap_date, "2026-27" if today.month >= 4 else "2025-26",
         2_85_00_000, 2_85_00_000, 5, "approved",
         admin_id, admin_id, ts, ts),
    )
    batch_br_id = cur.lastrowid
    conn.commit()

    cur2 = conn.execute(
        """INSERT INTO tally_receivable_snapshots
           (batch_id, snapshot_date, source_total_paise, calc_total_paise, is_current, created_at)
           VALUES (?,?,?,?,1,?)""",
        (batch_br_id, snap_date, 2_85_00_000, 2_85_00_000, ts),
    )
    snap_id = cur2.lastrowid

    fy = "2026-27" if today.month >= 4 else "2025-26"
    receivable_items = [
        # (inv_date, ref_no, cust_name_raw, paise, due_date, cust_id)
        (str(today - timedelta(days=95)), "INV-2026-001", "ACME POLYMERS PVT LTD",    118000_00,
         str(today - timedelta(days=65)), c1),   # 90+ days overdue
        (str(today - timedelta(days=70)), "INV-2026-002", "BHARAT RUBBER WORKS",       75000_00,
         str(today - timedelta(days=40)), c2),   # 31–60 days
        (str(today - timedelta(days=50)), "INV-2026-003", "CHANDRA FABRICATORS LTD",  100300_00,
         str(today - timedelta(days=20)), c3),   # 1–30 days
        (str(today - timedelta(days=20)), "INV-2026-004", "DELTA SEALS GASKETS",       62400_00,
         str(today + timedelta(days=10)), None), # Not due
        (str(today - timedelta(days=10)), "INV-2026-005", "BHARAT RUBBER WORKS",       29300_00,
         str(today + timedelta(days=20)), c2),   # Not due
    ]
    for inv_date, ref_no, cname_raw, paise, due_date, cid in receivable_items:
        conn.execute(
            """INSERT INTO tally_receivable_items
               (snapshot_id, invoice_date, ref_no, customer_name_raw, pending_paise,
                due_date, financial_year, customer_id, match_confidence, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (snap_id, inv_date, ref_no, cname_raw, paise, due_date, fy, cid,
             "exact" if cid else "fuzzy", ts),
        )
    conn.commit()
    print(f"  Bills Receivable snapshot: {snap_date}, 5 items (some overdue)")
else:
    print("  Bills Receivable: already seeded")


# ── 13. Tally customer match suggestion (pending) ─────────────────────────────
exists = conn.execute(
    "SELECT id FROM tally_customer_match_suggestions WHERE tally_name_raw='DELTA SEALS GASKETS'",
).fetchone()
if not exists:
    conn.execute(
        """INSERT INTO tally_customer_match_suggestions
           (tally_name_raw, tally_name_normalized, suggested_customer_id, similarity_score, status, created_at)
           VALUES (?,?,?,?,?,?)""",
        ("DELTA SEALS GASKETS", "delta seals gaskets", c4, 0.82, "pending", ts),
    )
    conn.commit()
    print("  Customer match suggestion: DELTA SEALS GASKETS → Delta Seals & Gaskets (pending)")


# ── 14. Payment receipts + allocations ───────────────────────────────────────
# Receipt 1: approved (Acme Polymers, payment against INV-2026-001)
rcpt1 = conn.execute(
    "SELECT id FROM payment_receipts WHERE payment_reference='NEFT-DEMO-001'",
).fetchone()
if not rcpt1:
    # Find or use sales voucher for Acme
    voucher_row = conn.execute(
        "SELECT id FROM tally_sales_vouchers WHERE voucher_no='VCH-001' LIMIT 1",
    ).fetchone()
    voucher_id = voucher_row["id"] if voucher_row else None

    pay_date = str(today - timedelta(days=15))
    cur = conn.execute(
        """INSERT INTO payment_receipts
           (customer_id, customer_name_raw, payment_date, total_amount_paise,
            payment_reference, notes, status, submitted_by, approved_by, approved_at,
            created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (c1, "Acme Polymers Pvt Ltd", pay_date, 100000_00,
         "NEFT-DEMO-001", "Part payment against INV-2026-001",
         "approved", admin_id, admin_id, ts, ts, ts),
    )
    rcpt1_id = cur.lastrowid
    # Allocation
    cur2 = conn.execute(
        """INSERT INTO payment_receipt_allocations
           (receipt_id, voucher_id, invoice_ref, allocated_amount_paise, eligible_amount_paise,
            gst_rate_pct, gst_basis, salesperson_id, commission_pct, commission_basis,
            notes, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (rcpt1_id, voucher_id, "INV-2026-001", 100000_00,
         84745_00,  # ~100000 / 1.18 (GST 18%)
         18.0, "rate_applied",
         sp1, 5.0, "rate_lookup",
         "Partial payment", ts, ts),
    )
    alloc1_id = cur2.lastrowid
    conn.commit()

    # Commission entry for this allocation (approved)
    ce_exists = conn.execute(
        "SELECT id FROM commission_entries WHERE allocation_id=?", (alloc1_id,)
    ).fetchone()
    if not ce_exists:
        comm_paise = int(84745_00 * 5.0 / 100 + 0.5)
        conn.execute(
            """INSERT INTO commission_entries
               (allocation_id, salesperson_id, financial_year, quarter,
                commission_pct, eligible_amount_paise, commission_amount_paise,
                rounding_note, status, approved_by, approved_at, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (alloc1_id, sp1, "2026-27", "Q3",
             5.0, 84745_00, comm_paise,
             "round half-up", "approved", admin_id, ts, ts, ts),
        )
        conn.commit()
    print("  Receipt 1 (approved): Acme Polymers, ₹1,00,000 → commission approved")


# Receipt 2: pending_approval (Bharat Rubber Works)
rcpt2 = conn.execute(
    "SELECT id FROM payment_receipts WHERE payment_reference='NEFT-DEMO-002'",
).fetchone()
if not rcpt2:
    pay_date2 = str(today - timedelta(days=5))
    cur = conn.execute(
        """INSERT INTO payment_receipts
           (customer_id, customer_name_raw, payment_date, total_amount_paise,
            payment_reference, notes, status, submitted_by,
            created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (c2, "Bharat Rubber Works", pay_date2, 75000_00,
         "NEFT-DEMO-002", "Full payment against INV-2026-002",
         "pending_approval", admin_id, ts, ts),
    )
    rcpt2_id = cur.lastrowid
    cur2 = conn.execute(
        """INSERT INTO payment_receipt_allocations
           (receipt_id, invoice_ref, allocated_amount_paise, eligible_amount_paise,
            gst_rate_pct, gst_basis, salesperson_id, commission_pct, commission_basis,
            notes, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (rcpt2_id, "INV-2026-002", 75000_00,
         63559_00,  # ~75000 / 1.18
         18.0, "rate_applied",
         sp1, 5.0, "rate_lookup",
         "Full payment", ts, ts),
    )
    conn.commit()
    print("  Receipt 2 (pending_approval): Bharat Rubber Works, ₹75,000")


# ── 15. Additional commission entry: paid ─────────────────────────────────────
# Find an allocation without a commission entry to create a 'paid' one
alloc_for_paid = conn.execute(
    """SELECT pra.id FROM payment_receipt_allocations pra
       LEFT JOIN commission_entries ce ON ce.allocation_id = pra.id
       WHERE ce.id IS NULL AND pra.salesperson_id IS NOT NULL AND pra.commission_pct IS NOT NULL
       LIMIT 1"""
).fetchone()
if alloc_for_paid:
    alloc_id = alloc_for_paid["id"]
    alloc_det = conn.execute(
        "SELECT * FROM payment_receipt_allocations WHERE id=?", (alloc_id,)
    ).fetchone()
    comm_paise2 = int(alloc_det["eligible_amount_paise"] * alloc_det["commission_pct"] / 100 + 0.5)
    rcpt_det = conn.execute(
        "SELECT payment_date, customer_id FROM payment_receipts WHERE id=?",
        (alloc_det["receipt_id"],),
    ).fetchone()
    pay_dt = date.fromisoformat(rcpt_det["payment_date"])
    if pay_dt.month >= 4:
        fy2 = f"{pay_dt.year}-{str(pay_dt.year+1)[2:]}"
        q_map = {4:1,5:1,6:1,7:2,8:2,9:2,10:3,11:3,12:3,1:4,2:4,3:4}
        qtr2 = f"Q{q_map[pay_dt.month]}"
    else:
        fy2 = f"{pay_dt.year-1}-{str(pay_dt.year)[2:]}"
        qtr2 = "Q4"
    conn.execute(
        """INSERT INTO commission_entries
           (allocation_id, salesperson_id, financial_year, quarter,
            commission_pct, eligible_amount_paise, commission_amount_paise,
            rounding_note, status, approved_by, approved_at, paid_by, paid_at, payment_ref,
            created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (alloc_id, alloc_det["salesperson_id"], fy2, qtr2,
         alloc_det["commission_pct"], alloc_det["eligible_amount_paise"], comm_paise2,
         "round half-up", "paid", admin_id, ts, admin_id, ts, "CHQ-DEMO-001",
         ts, ts),
    )
    conn.commit()
    print("  Commission entry: 1 paid (CHQ-DEMO-001)")


# ── 16. Feedback records with synthetic screenshots ───────────────────────────
os.makedirs(FEEDBACK_UPLOAD_DIR, exist_ok=True)

def _make_demo_png(filepath, width, height, r, g, b, label):
    """Generate a minimal valid PNG via Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (width, height), color=(r, g, b))
        draw = ImageDraw.Draw(img)
        draw.text((10, height // 2 - 10), label, fill=(255, 255, 255))
        img.save(filepath, "PNG")
        return os.path.getsize(filepath)
    except Exception:
        return 0

feedback_data = [
    ("not_working",      "Dashboard doesn't load after login — blank screen on mobile",
     "/dashboard",       "new",      "demo_fb_001.png", "Dashboard blank",    200, 150, 30, 60, 90),
    ("feature_suggestion","Add a bulk dispatch entry form for recording multiple items at once",
     "/orders",          "planned",  None, None, 0, 0, 0, 0, 0),
    ("confusing",        "The quotation version numbering is unclear — which is the latest?",
     "/enquiries",       "resolved", "demo_fb_003.png", "Quotation version",  200, 150, 60, 90, 60),
]

fb_ids = []
for fb_type, desc, page_url, status, att_name, att_label, att_w, att_h, att_r, att_g, att_b in feedback_data:
    exists = conn.execute(
        "SELECT id FROM feedback WHERE description=? LIMIT 1", (desc,)
    ).fetchone()
    if exists:
        fb_ids.append(exists["id"])
        continue
    cur = conn.execute(
        """INSERT INTO feedback (submitted_by, feedback_type, description, page_url, status, created_at)
           VALUES (?,?,?,?,?,?)""",
        (admin_id, fb_type, desc, page_url, status, ts),
    )
    fid = cur.lastrowid
    fb_ids.append(fid)

    if att_name:
        att_path = os.path.join(FEEDBACK_UPLOAD_DIR, att_name)
        if not os.path.exists(att_path):
            fsize = _make_demo_png(att_path, att_w, att_h, att_r, att_g, att_b, att_label)
        else:
            fsize = os.path.getsize(att_path)
        if fsize > 0:
            conn.execute(
                """INSERT INTO feedback_attachments (feedback_id, filename, original_filename, file_size, created_at)
                   VALUES (?,?,?,?,?)""",
                (fid, att_name, att_name, fsize, ts),
            )
conn.commit()
print(f"  Feedback: {len(fb_ids)} records (with synthetic screenshots)")


# ── 17. Mark seeding complete ─────────────────────────────────────────────────
conn.execute(
    "INSERT OR REPLACE INTO settings (key, value) VALUES ('demo_seed_version', ?)",
    (DEMO_SEED_VERSION,),
)
conn.commit()
conn.close()

print(f"\nDemo seeding complete (version {DEMO_SEED_VERSION}).")
print("Synthetic data only — no real customer names or financial records.")
