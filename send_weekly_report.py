#!/usr/bin/env python3
"""Standalone weekly-report emailer.

Usage (manual):
    python3 send_weekly_report.py

Usage (Railway cron):
    Set CRON_SCHEDULE in Railway and point it at this script.

Environment variables read (same as app):
    DATABASE_URL or DATABASE_PATH — path to the SQLite file
    SMTP_HOST, SMTP_PORT (default 587), SMTP_USER, SMTP_PASS, SMTP_FROM

The script:
1. Opens the same SQLite database the Flask app uses.
2. Reads the 'settings' table for weekly_email_enabled / recipients.
3. Builds the same plain-text body as _compose_weekly_email_body().
4. Sends via SMTP (TLS).
5. Records result in weekly_email_log (UNIQUE on week_start — won't double-send).

Exit codes:
    0 — success (or email disabled / no-op)
    1 — hard error (SMTP failure, DB error, etc.)
"""

import os
import sys
import sqlite3
import smtplib
from datetime import date, timedelta
from email.mime.text import MIMEText


# ---------------------------------------------------------------------------
# DB helpers (mirrors app.py get_db / get_settings)
# ---------------------------------------------------------------------------

def _get_db_path():
    """Return the filesystem path to the SQLite database.

    Resolution order (matches app.py DATABASE logic):
      1. DATABASE_URL=sqlite:///... (Railway-style)
      2. DATABASE_PATH
      3. DB_PATH  (used by test suite)
      4. <script dir>/vardhaman.db
    """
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
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _get_settings(db):
    rows = db.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


# ---------------------------------------------------------------------------
# Body composer (mirrors app.py _compose_weekly_email_body)
# ---------------------------------------------------------------------------

def _compose_body(db, settings, monday, sunday):
    mon_s = monday.isoformat()
    sun_s = sunday.isoformat()

    new_enq = db.execute(
        "SELECT COUNT(*) c FROM enquiries WHERE enquiry_date >= ? AND enquiry_date <= ?",
        (mon_s, sun_s),
    ).fetchone()["c"]

    confirmed_val = db.execute(
        """SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) val
           FROM enquiry_items i
           WHERE i.confirmed=1 AND i.confirmed_date >= ? AND i.confirmed_date <= ?""",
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
        "SELECT count_date FROM raw_material_stock_counts WHERE status='approved' "
        "ORDER BY count_date DESC LIMIT 1"
    ).fetchone()

    company = settings.get("company_name", "Vardhaman Elastomer LLP")
    lines = [
        f"{company} — Weekly Business Summary",
        f"Week: {monday.strftime('%d %b %Y')} to {sunday.strftime('%d %b %Y')}",
        "",
        f"New Enquiries This Week:      {new_enq}",
        f"Confirmed Orders Value:       \u20b9{confirmed_val:,.0f}",
        f"Active Pipeline:              {pipeline} enquiries",
        f"Commissions Pending Approval: {pending_comm}",
        "",
    ]
    if latest_snap:
        lines += [
            f"Outstanding Receivables:  \u20b9{outstanding_paise // 100:,}"
            f" (as of {latest_snap['snapshot_date']})",
            f"Overdue:                  \u20b9{overdue_paise // 100:,}",
            "",
        ]
    else:
        lines.append("Outstanding Receivables:  No snapshot imported yet")
        lines.append("")

    if latest_stock:
        lines.append(f"Last Stock Count:         {latest_stock['count_date']}")
    else:
        lines.append("Last Stock Count:         No counts yet")

    lines += [
        "",
        "This is an automated summary from the Vardhaman business application.",
        "Log in to view detailed records.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Send helper
# ---------------------------------------------------------------------------

def _send(recipients, subject, body):
    smtp_host = os.environ.get("SMTP_HOST", "")
    if not smtp_host:
        raise RuntimeError("SMTP_HOST not set")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER", "")
    smtp_pass = os.environ.get("SMTP_PASS", "")
    smtp_from = os.environ.get("SMTP_FROM", smtp_user)

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = ", ".join(recipients)

    with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as s:
        s.starttls()
        if smtp_user and smtp_pass:
            s.login(smtp_user, smtp_pass)
        s.sendmail(smtp_from, recipients, msg.as_string())


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    db_path = _get_db_path()
    if not os.path.exists(db_path):
        print(f"ERROR: database not found at {db_path}", file=sys.stderr)
        return 1

    db = _open_db(db_path)
    try:
        settings = _get_settings(db)
    except Exception as e:
        print(f"ERROR: could not read settings: {e}", file=sys.stderr)
        db.close()
        return 1

    if settings.get("weekly_email_enabled") != "1":
        print("Weekly email is disabled (weekly_email_enabled != '1'). No-op.")
        db.close()
        return 0

    recipients_raw = settings.get("weekly_email_recipients", "")
    recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
    if not recipients:
        print("No recipients configured (weekly_email_recipients is empty). No-op.")
        db.close()
        return 0

    today = date.today()
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)

    # Guard: don't double-send for the same week_start
    existing = db.execute(
        "SELECT id, status FROM weekly_email_log WHERE week_start=?",
        (monday.isoformat(),),
    ).fetchone()
    if existing and existing["status"] == "sent":
        print(f"Already sent for week {monday.isoformat()}. Skipping.")
        db.close()
        return 0

    body = _compose_body(db, settings, monday, sunday)
    subject = f"Weekly Business Summary — {monday.strftime('%d %b %Y')}"

    try:
        _send(recipients, subject, body)
        db.execute(
            """INSERT OR REPLACE INTO weekly_email_log
               (week_start, sent_at, recipients, status, triggered_by)
               VALUES (?, datetime('now'), ?, 'sent', 'cron')""",
            (monday.isoformat(), ",".join(recipients)),
        )
        db.commit()
        print(f"Weekly report sent to {', '.join(recipients)} for week {monday.isoformat()}.")
        db.close()
        return 0
    except Exception as e:
        error_msg = str(e)
        try:
            db.execute(
                """INSERT OR REPLACE INTO weekly_email_log
                   (week_start, sent_at, recipients, status, error_message, triggered_by)
                   VALUES (?, datetime('now'), ?, 'failed', ?, 'cron')""",
                (monday.isoformat(), ",".join(recipients), error_msg),
            )
            db.commit()
        except Exception:
            pass
        print(f"ERROR: {error_msg}", file=sys.stderr)
        db.close()
        return 1


if __name__ == "__main__":
    sys.exit(main())
