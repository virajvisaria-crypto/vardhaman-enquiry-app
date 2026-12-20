"""
Staging-only first-admin bootstrap script.

Usage (run via Railway CLI):
    railway run --service <staging-service-id> python create_admin.py

Required env vars (set temporarily in Railway dashboard, delete after use):
    STAGING            must be "1"
    ADMIN_EMAIL        e.g. admin@example.com
    ADMIN_SETUP_PASSWORD   the password to set

The script exits non-zero if:
  - STAGING is not set (prevents accidental run against production)
  - ADMIN_EMAIL or ADMIN_SETUP_PASSWORD are missing
  - A user already exists (idempotent — will not overwrite)

After the admin is created, delete ADMIN_SETUP_PASSWORD from Railway env vars.
Never commit passwords or tokens.
"""

import os
import sys
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
from werkzeug.security import generate_password_hash

# --- Safety guard: refuse to run outside staging ---
if not os.environ.get("STAGING"):
    print("ERROR: STAGING env var is not set. This script must only run on the staging server.")
    sys.exit(1)

admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
admin_password = os.environ.get("ADMIN_SETUP_PASSWORD", "")
admin_name = os.environ.get("ADMIN_NAME", "Staging Admin").strip()

if not admin_email or not admin_password:
    print("ERROR: ADMIN_EMAIL and ADMIN_SETUP_PASSWORD env vars are required.")
    sys.exit(1)

db_path = os.environ.get(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "vardhaman.db"),
)

# Extra guard: refuse if db_path looks like it might be production (no STAGING set already caught above)
if "vardhaman.db" in db_path and not os.environ.get("STAGING"):
    print("ERROR: Refusing to create admin on what looks like a production database without STAGING=1.")
    sys.exit(1)

conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row

existing = conn.execute("SELECT id FROM users LIMIT 1").fetchone()
if existing:
    print("A user already exists. Skipping — no changes made.")
    conn.close()
    sys.exit(0)

ist = ZoneInfo("Asia/Kolkata")
now = datetime.now(ist).strftime("%Y-%m-%d %H:%M:%S")

conn.execute(
    "INSERT INTO users (email, password, name, is_admin, is_active, created_at) VALUES (?, ?, ?, 1, 1, ?)",
    (admin_email, generate_password_hash(admin_password), admin_name, now),
)
conn.commit()
conn.close()

print(f"Admin user '{admin_name}' <{admin_email}> created successfully.")
print("IMPORTANT: Remove ADMIN_SETUP_PASSWORD from Railway env vars now.")
