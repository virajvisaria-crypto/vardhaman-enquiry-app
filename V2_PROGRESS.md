# Vardhaman Enquiry App — V2 Development Progress

## Project goal
Upgrade the live Vardhaman Elastomer LLP Flask/SQLite app across seven controlled phases, adding
security, audit history, dashboard improvements, finance modules, and inventory reporting, while
preserving all existing data, functionality, and the existing visual design language.

## Seven implementation phases
1. **Foundation and security** ← completed
2. **Master data and historical reconciliation** ← completed
3. **Enquiries, quotations and orders** ← completed
4. **Dashboard, sales intelligence, customer intelligence and feedback** ← completed
5. Finance, Tally and commissions
6. Inventory and weekly reporting
7. Final testing and deployment

## Non-negotiable constraints
- Flask, SQLite, Jinja, Railway architecture only
- All existing data, IDs, and relationships preserved
- DM Sans / teal visual design language preserved
- Never commit databases, credentials, or `.env` files
- Never push to `main` or deploy without explicit instruction
- Never modify the production database during development
- Always develop on `vardhaman-v2` branch; use `vardhaman-test.db` as the local test DB
- Production database backup was taken before V2 development began; do not repeat it

---

## Phase 1 — Foundation and security  (COMPLETED 2026-12-06)

### Completed tasks
- [x] Created `vardhaman-v2` development branch
- [x] Created `vardhaman-test.db` isolated test database (copy of backup)
- [x] Versioned migration framework (`schema_migrations` table + `_run_migrations()` runner)
- [x] Migration 001 — `audit_log` table
- [x] Migration 002 — performance indexes (enquiry_items.enquiry_id, enquiries.enquiry_date,
      enquiries.partner_name, audit_log entity, audit_log timestamp)
- [x] `log_audit()` helper function (scrubs sensitive keys before writing)
- [x] CSRF protection — `before_request` hook validates token on all POST/PUT/DELETE/PATCH
- [x] CSRF token injected via context processor; hidden input added to all 11 POST forms
- [x] Login rate limiting — 10 failed attempts per 5 minutes per IP (in-memory)
- [x] Secret key safety — raises `RuntimeError` in production if `SECRET_KEY` env var not set
- [x] Audit logging wired into: login (success + failure), enquiry edit, enquiry delete,
      invoice update, order status update, settings update, partner add/toggle-active/toggle-admin,
      password change
- [x] Test suite: 30 tests, all passing

### Files changed
| File | Change |
|------|--------|
| `app.py` | CSRF, rate limiting, secret key safety, migration framework, audit log, route instrumentation |
| `templates/login.html` | CSRF hidden input |
| `templates/register.html` | CSRF hidden input |
| `templates/account_password.html` | CSRF hidden input |
| `templates/settings.html` | CSRF hidden input |
| `templates/form.html` | CSRF hidden input |
| `templates/detail.html` | CSRF hidden inputs (delete, invoice, item-order forms) |
| `templates/orders.html` | CSRF hidden input (advance-all form) |
| `templates/partners.html` | CSRF hidden inputs (toggle-active, toggle-admin, add) |
| `templates/quote.html` | CSRF hidden input (email quote form) |
| `V2_PROGRESS.md` | This file (new) |
| `test_phase1.py` | Phase 1 test suite (new) |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 1 | audit_log table | Records user, timestamp, action, entity type/id, old/new values |
| 2 | performance indexes | 5 indexes on high-traffic query columns |

### Test results
```
30 passed, 0 failed
```
All tests run against an isolated `vardhaman-test-run.db`; deleted after run.

### Technical decisions
- **CSRF**: Manual implementation using `secrets.token_hex(32)` stored in session. Avoids
  Flask-WTF dependency. Validated in `before_request` via `secrets.compare_digest` (timing-safe).
- **Rate limiting**: In-memory per-IP. Suitable for single-worker Railway deployment.
  10 attempts / 5 minutes is generous enough not to frustrate legitimate users.
- **Migration framework**: Lightweight versioned runner; existing ad-hoc column-check migrations
  in `init_db()` are left in place as a safety net. New features use the formal runner.
- **Audit scrubbing**: `_SENSITIVE_KEYS` frozenset strips password/token fields before JSON
  serialisation. `log_audit()` swallows its own exceptions so audit failure never breaks a route.
- **Secret key**: `RuntimeError` on startup if `RAILWAY_ENVIRONMENT` is set without `SECRET_KEY`.
  Dev fallback changed from `"dev-only-change-me"` to `"dev-only-not-for-production"` to prevent
  accidental production use of the old key.

### Unresolved issues / notes for Phase 2
- Logout is a GET request (no CSRF needed for session destruction, but CSRF on logout is a
  defence-in-depth concern). Changing to POST would require updating `base.html` link to a form;
  deferred to avoid UI churn before it is confirmed in scope.
- In-memory rate limiter resets on process restart. Acceptable for current single-worker Railway
  deployment; consider persistent store if scaling.
- No server-side input length limits on text fields yet (SQL injection is prevented by
  parameterised queries; XSS is handled by Jinja auto-escaping). Can be added in Phase 3.
- `advance-stage` route (`/enquiry/<eid>/item/<item_id>/order/advance-stage`) is wired but not
  used by any template; not audited. Confirm removal or usage in Phase 3.

---

## Phase 2 — Master data and historical reconciliation  (COMPLETED 2026-12-06)

### Completed tasks
- [x] Migration 003 — product_categories, supply_types, product_aliases (seeded 15 PU + 4 other categories, 5 supply types)
- [x] Migration 004 — industries, customers, customer_aliases (seeded 8 industries)
- [x] Migration 005 — units, lost_reasons, enquiry_sources, raw_materials (seeded all reference data)
- [x] Migration 006 — salespersons, salesperson_commission_rates
- [x] Migration 007 — historical_product_mappings (auto-populated from enquiry_items)
- [x] Migration 008 — customer_merge_suggestions
- [x] Migration 009 — enquiry_items.product_category_id, enquiry_items.supply_type_id FKs
- [x] Migration 010 — enquiries.customer_id FK
- [x] `_normalize_name()` helper and `_suggest_product_mapping()` suggestion algorithm
  (keyword/material/supply-type extraction; high/medium/low/manual confidence)
- [x] `_refresh_historical_product_mappings()` — idempotent; never overwrites approved rows
- [x] `_generate_customer_merge_suggestions()` — difflib similarity on normalised company names
- [x] Product category master: list, add, edit, toggle-active, alias add/delete
- [x] Supply type master: list, add, toggle
- [x] Customer master: list, profile, add, edit, toggle, alias add/delete
- [x] Supporting masters (generic route): industries, units, lost-reasons, enquiry-sources, raw-materials
- [x] Salesperson master: list, add, edit, toggle; commission rates add/edit/delete
- [x] Product reconciliation screen: view all historical names, inline edit, individual/bulk approve, apply
- [x] Apply is transactional: pre/post verifies row count and confirmed value; rolls back on discrepancy
- [x] Original product_category text never overwritten — only FK columns set
- [x] Customer reconciliation: merge suggestions, approve/distinct, apply (deactivates source, adds alias)
- [x] form.html: product_category upgraded to searchable grouped select with legacy fallback
- [x] base.html: Masters and Reconcile nav links (admin-only)
- [x] Audit logging for all master mutations, mapping approvals, mapping apply, merge apply
- [x] Test suite: 58 Phase 2 tests, all passing
- [x] Phase 1 regression: 30 tests, all passing

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 003–010, suggestion algorithm, all Phase 2 routes (~1565 lines added) |
| `templates/base.html` | Masters and Reconcile nav links (admin-gated) |
| `templates/form.html` | Product category: grouped select dropdown, legacy optgroup, custom-entry option |
| `templates/masters_products.html` | Product category CRUD with aliases |
| `templates/masters_supply_types.html` | Supply type CRUD |
| `templates/masters_customers.html` | Customer list with industry and order counts |
| `templates/masters_customer_profile.html` | Customer detail with enquiry history |
| `templates/masters_salespeople.html` | Salesperson CRUD with commission rate management |
| `templates/masters_simple.html` | Generic master for industries, units, lost-reasons, sources, raw-materials |
| `templates/reconcile_products.html` | Historical product reconciliation screen |
| `templates/reconcile_customers.html` | Customer merge reconciliation screen |
| `test_phase2.py` | Phase 2 test suite (new) |
| `V2_PROGRESS.md` | This file |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 3 | product master tables | product_categories (seeded 19), supply_types (seeded 5), product_aliases |
| 4 | industries and customer master | industries (seeded 8), customers, customer_aliases |
| 5 | supporting masters | units (6), lost_reasons (8), enquiry_sources (7), raw_materials |
| 6 | salesperson master | salespersons, salesperson_commission_rates |
| 7 | historical product mappings | historical_product_mappings table + auto-populate from enquiry_items |
| 8 | customer merge suggestions | customer_merge_suggestions |
| 9 | link items to product master | enquiry_items.product_category_id, enquiry_items.supply_type_id |
| 10 | link enquiries to customer master | enquiries.customer_id |

### Test results
```
Phase 1: 30 passed, 0 failed
Phase 2: 58 passed, 0 failed
Total:   88 passed, 0 failed
```
Phase 1 tests run against isolated `vardhaman-test-run.db`; Phase 2 tests use separate temp DBs.

### Technical decisions
- **Suggestion algorithm**: Keyword/regex matching on normalised names. Material prefix (PU/UHMWPE/NYLON)
  detected first; then supply-type keywords (REGRIND/RECOAT/REPAIR); then product-type keywords.
  Confidence: high = clear keyword + material; medium = keyword but material ambiguous; low = no match;
  manual = blank/very short name.
- **Reconciliation idempotency**: `_refresh_historical_product_mappings()` only inserts missing rows and
  updates stats for pending ones; never overwrites approved/rejected entries.
- **Apply safety**: transactional; only sets `product_category_id`/`supply_type_id` FKs on rows where
  they are currently NULL; never touches `product_category` text, `rate`, `quantity`, or `confirmed`.
  Pre/post row-count and confirmed-value check with rollback on discrepancy.
- **Customer merges**: apply deactivates source customer (is_active=0), adds its name as alias on
  target, re-links enquiries. Original company_name text on enquiries unchanged.
- **Form integration**: product_category uses a grouped `<select>` backed by a hidden `<input>`.
  "Other / type manually" option reveals a free-text field. Legacy values in existing enquiry_items
  that do not match a master category appear in a "Legacy" optgroup at top.
- **Simple masters**: single generic route handler keyed on URL slug; avoids ~40 near-duplicate routes.
- **Salesperson commission**: stores rates per customer (NULL = default) with effective date range.
  Commission calculations deferred to Phase 5.

### Unresolved issues / notes for Phase 3
- Enquiry add/edit form does not yet write `customer_id` FK — customer linking UI deferred to Phase 3
  (full quotation and workflow redesign).
- Simple masters (industries, units, etc.) are not yet wired into the enquiry add/edit form — Phase 3.
- Enquiry source and lost-reason fields do not yet exist on enquiry form — Phase 3.
- The nav bar now has 10 items; on small screens it may overflow — Phase 4 UI polish.
- `advance-stage` route still present but unused in templates (noted in Phase 1); defer cleanup to Phase 3.

---

## Phase 3 — Enquiries, quotations and orders  (COMPLETED 2026-12-06)

### Completed tasks
- [x] Migration 011 — enquiry workflow fields (status, lost_reason_id, postponed_until,
      next_followup_date, advance_pct, credit_days, enquiry_source_id, salesperson_id,
      is_legacy backfill, confirmed status backfill for items with confirmed=1)
- [x] Migration 012 — quotations, quotation_items tables (versioned snapshots)
- [x] Migration 013 — enquiry_followups table
- [x] Migration 014 — enquiry_items extensions (confirmed_qty, dispatched_date,
      supply_type_id FK, unit_id FK, item_delivery_date, product_category_id FK)
- [x] Migration 015 — dispatches table (cumulative dispatch tracking; backfills dispatched=1 items)
- [x] Migration 016 — invoices table (backfills legacy tax_invoice_no rows with is_legacy=1)
- [x] Migration 017 — enquiry_reviews table (reconciliation audit trail)
- [x] Migration 018 — Phase 3 performance indexes (status, next_followup_date, followups,
      quotations, dispatches, invoices)
- [x] DEFAULT_SETTINGS extended: `followup_days_after_sent`, `default_advance_pct`, `default_credit_days`
- [x] Settings page Phase 3 section (workflow defaults)
- [x] Logout changed from GET to POST (CSRF protection for session destruction)
- [x] `_parse_item_slots()` extended: reads supply_type_id, unit_id, item_delivery_date,
      product_category_id per item (backward-compatible, all default to None)
- [x] `_int_or_none()` helper for safe integer coercion
- [x] `_enquiry_status_label()` — human-readable status descriptions
- [x] `_next_working_days(start_date, n_days)` — Mon–Fri working day calculator
- [x] `_update_enquiry_status_from_items()` — auto-sets confirmed/partially_confirmed from item flags
- [x] Enquiry create: saves customer_id, enquiry_source_id, salesperson_id, item FK fields,
      sets status=qualified, logs audit event
- [x] New `_query_enquiries()` with full Phase 3 filter support (status, partner, salesperson,
      followup_due, source); replaces the old version
- [x] Enquiry list: status badge column, follow-up date column, Phase 3 filter controls
      (status, partner text, salesperson select, follow-up due, source)
- [x] Enquiry detail: complete rewrite — status badge, quick action panels (mark sent,
      record follow-up, postpone, mark lost, reopen), quotation history, follow-up history,
      dispatch records per item with add form, invoices section
- [x] `/enquiry/<eid>/action` — POST handler for status transitions (mark_sent, followup,
      postpone, mark_lost, reopen); validates state machine; logs audit
- [x] `/enquiry/<eid>/quotation/save` — save new quotation version (auto-increments version,
      supersedes prior drafts); logs audit
- [x] `/enquiry/<eid>/quotation/<qid>` — view quotation snapshot (does NOT mark as sent)
- [x] `/enquiry/<eid>/quotation/<qid>/mark-sent` — mark quotation as sent; sets follow-up date
      using `followup_days_after_sent` setting; logs audit
- [x] `/enquiry/<eid>/quotation/<qid>/confirm` — confirm order from sent quotation
- [x] `/enquiry/<eid>/confirm-order` — save confirmed quantities per item; recalculates
      enquiry status; validates confirmed_qty ≤ quoted_qty; logs audit
- [x] `/enquiry/<eid>/dispatch` — add dispatch record; validates cumulative total ≤ confirmed_qty;
      sets dispatched=1 and dispatched_date when fully dispatched; logs audit
- [x] `/enquiry/<eid>/dispatch/<did>/delete` — admin-only soft delete
- [x] `/enquiry/<eid>/invoices` — add invoice (POST) or list JSON (GET)
- [x] `/enquiry/<eid>/invoices/<iid>/edit` — edit invoice; logs audit
- [x] `/api/customers/search` — JSON typeahead (requires login, no CSRF needed for GET)
- [x] `/api/customers/quick-add` — JSON POST to create customer inline on enquiry form;
      validates no duplicate name/alias; accepts X-CSRF-Token header
- [x] `/followups` — Follow-up dashboard: overdue / due today / upcoming 7 days
- [x] `/reconcile/enquiries` — legacy enquiry review list with filters (status, partner,
      age range); shows is_legacy=1 and unreviewed rows
- [x] `/reconcile/enquiries/<eid>/review` — classify legacy enquiry (still_active,
      followup_required, postponed, lost, converted, duplicate); logs audit
- [x] item_order_update: **forward cascade REMOVED** — each item flag is now set independently
- [x] base.html: logout changed to POST form; Follow-ups nav link (all users);
      Reconcile Enquiries link (admin-only)
- [x] New templates: `followups.html`, `quotation_view.html`, `reconcile_enquiries.html`
- [x] test_phase1.py: `test_logout` updated to use POST (Phase 3 rule change, comment added)
- [x] test_phase3.py: 61 tests covering all new functionality (see test classes below)

### New test classes in test_phase3.py
| Class | Tests | Coverage |
|-------|-------|----------|
| TestMigrations | 4 | Tables and columns exist, default settings added |
| TestEnquiryCreate | 4 | Status defaults, customer FK, item FKs, audit log |
| TestCustomerSearchAPI | 3 | Auth guard, JSON response, empty query |
| TestCustomerQuickAdd | 4 | Create, duplicate name, alias conflict, missing fields |
| TestEnquiryStatusTransitions | 9 | Full state machine, audit trail |
| TestWorkingDaysCalculation | 4 | Mon–Fri skip, string input, zero days |
| TestQuotations | 6 | Versioning, supersede, mark-sent, view-does-not-mark-sent |
| TestFollowUps | 2 | Record saved, next_followup_date updated, audit |
| TestConfirmOrder | 5 | Partial confirm, over-confirm rejected, payment terms, audit |
| TestDispatches | 5 | Cumulative check, over-dispatch rejected, fully-dispatched flag |
| TestInvoices | 4 | Add, multiple, legacy backfill, audit |
| TestReconcileEnquiries | 3 | List accessible, review saves, audit |
| TestCSRFProtection | 4 | action/confirm-order/dispatch/invoices blocked without token |
| TestFollowUpsPage | 1 | Page loads |
| TestPaymentTerms | 1 | Payment terms saved and retrieved |
| TestItemOrderUpdateNoCascade | 1 | dispatched flag does not cascade to advance_received |
| TestPhase1Regression | 1 | Phase 1 suite still all pass |

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 011–018, Phase 3 routes, helpers, extended parsers (~1700 lines added) |
| `templates/base.html` | POST logout form, Follow-ups and Reconcile Enquiries nav links |
| `templates/detail.html` | Complete rewrite — status actions, quotations, follow-ups, dispatches, invoices |
| `templates/list.html` | Phase 3 filter controls, Status and Follow-up columns, status badge CSS |
| `templates/settings.html` | Phase 3 workflow defaults section |
| `templates/followups.html` | New — follow-up dashboard (overdue / today / upcoming) |
| `templates/quotation_view.html` | New — quotation snapshot with copy/WhatsApp/email buttons |
| `templates/reconcile_enquiries.html` | New — legacy enquiry review screen |
| `test_phase1.py` | test_logout updated to POST (rule change comment) |
| `test_phase3.py` | Phase 3 test suite (new, 61 tests) |
| `V2_PROGRESS.md` | This file |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 11 | enquiry workflow fields | 9 new columns on enquiries; is_legacy/status backfill |
| 12 | quotations tables | quotations, quotation_items (versioned snapshots) |
| 13 | enquiry followups | enquiry_followups table |
| 14 | enquiry_items extensions | confirmed_qty, dispatched_date, unit/supply_type/product_category FKs |
| 15 | dispatches table | dispatches; backfills rows from dispatched=1 items |
| 16 | invoices table | invoices; backfills from legacy tax_invoice_no with is_legacy=1 |
| 17 | enquiry reviews | enquiry_reviews reconciliation audit trail |
| 18 | phase3 indexes | 6 performance indexes for Phase 3 query patterns |

### Test results
```
Phase 1:  30 passed, 0 failed
Phase 2:  58 passed, 0 failed
Phase 3:  61 passed, 0 failed
Total:   149 passed, 0 failed
```
All Phase 3 tests use isolated temp DBs (deleted after each test class). Phase 1 uses
`vardhaman-test-run.db`; Phase 2 and 3 use `tempfile.mkstemp()`.

### Technical decisions
- **Status state machine**: transitions are enforced server-side in `/enquiry/<eid>/action`;
  invalid transitions return 400. Only `reopen` can reverse a terminal state (lost/postponed).
- **Forward cascade removal**: `item_order_update` previously auto-set downstream flags.
  Phase 3 requires each flag (advance_received, dispatched, invoice_received) to be set
  explicitly. This is a deliberate breaking change; `test_phase1.py::test_order_stage_update`
  kept as-is (it only tests the audit log entry, not cascading).
- **Quotation versioning**: each save auto-increments version and marks prior drafts/sent as
  superseded. Version is immutable after creation; content is a text snapshot. Viewing or
  sharing a quotation does NOT change its status.
- **Working days**: `_next_working_days()` skips Sat/Sun only; Indian public holidays are not
  modelled (documented in settings UI tooltip).
- **Dispatch cumulative tracking**: before inserting a dispatch, the route sums all existing
  dispatches for that item and rejects if `total + new > confirmed_qty`.
- **Invoice legacy backfill**: migration 016 runs the backfill at migration time only. Test
  verifies this by rolling back the migration version and re-running `init_db()`.
- **Customer quick-add CSRF**: the JSON endpoint `/api/customers/quick-add` accepts the CSRF
  token via the `X-CSRF-Token` request header (the existing `_validate_csrf()` already checks
  this header), enabling use from XHR without a full page form submission.

### Unresolved issues / notes for Phase 4
- Dashboard not yet updated to show Phase 3 metrics (follow-up count, confirmed orders,
  dispatch pipeline). Scheduled for Phase 4.
- Enquiry add/edit form does not yet show customer typeahead — the `/api/customers/search`
  API exists but front-end wiring is deferred to Phase 4 UI polish.
- `advance-stage` route is still present but unused (Phase 1 note). Can now be formally
  removed in Phase 4 as the new confirm-order/dispatch/invoice routes supersede it.
- Pagination not yet added to enquiry list; deferred to Phase 4.
- Follow-up emails / WhatsApp outbound integration not in scope for Phase 3; quotation_view
  generates a `mailto:` link only.

---

## Phase 4 — Dashboard, sales intelligence, customer intelligence and feedback  (COMPLETED 2026-12-06)

### Completed tasks

**A. Outstanding Phase 3 items**
- [x] Customer typeahead on enquiry add/edit form (wired to existing `/api/customers/search`)
- [x] Quick action buttons on enquiry list (View + Quote buttons)
- [x] Quick action buttons on orders list (View button)
- [x] Pagination on enquiry list (25 per page)
- [x] Filter state preservation (back link on detail page, pagination carries filters)
- [x] Removed `item_order_advance_stage` route (advance-stage button)

**B. Navigation redesign**
- [x] Replaced top-tab navigation with 218px sticky sidebar
- [x] Hamburger menu on mobile (<=768px), sidebar slides in as overlay
- [x] Sidebar sections: main nav, Admin section (admin-only), footer with user/logout
- [x] Topbar hidden on desktop, shown on mobile with hamburger

**C. Business Dashboard (/dashboard)**
- [x] Rebuilt as daily command centre
- [x] Priority Actions (7 rule-based groups, show top 5)
  - Overdue follow-ups, due today, stale quotations, high-value no follow-up,
    upcoming dispatches, legacy enquiries, customer reactivation
- [x] Confirmed Orders at a Glance (count + total value)
- [x] Monthly Target Progress bar (configurable target)
- [x] Follow-ups Due Today table (top 5, link to full list)
- [x] Recent Confirmed Orders table (last 5)

**D. Sales & Growth (/sales)**
- [x] Pipeline Summary (enquiries, active pipeline, confirmed)
- [x] Lost Enquiries by reason (bar chart)
- [x] Follow-up Performance (avg days, no-followup, overdue counts)
- [x] Product/Industry/Source Performance tables
- [x] Partner Activity table
- [x] Salesperson Performance with quarterly targets
- [x] Customer Concentration (top 5 by confirmed value with share %)
- [x] Date range + partner + salesperson filters

**E. Salesperson Performance**
- [x] Migration 020 — `salesperson_quarterly_targets` table
- [x] Default Rs 50 lakh/quarter, configurable per salesperson per quarter
- [x] Achievement percentage, remaining target, new customers metric

**F. Customer Intelligence**
- [x] Extended `/masters/customers` with last order date, inactivity badges (warn/alert)
- [x] Inactivity filter (active/warn/alert)
- [x] Merge suggestion indicator on customer list
- [x] Extended customer profile with confirmed value, products purchased, repeat business indicator
- [x] Reactivation flag on customer profile

**G. Growth Calculator (/sales/growth-calculator)**
- [x] Client-side vanilla JS calculator
- [x] Inputs: annual target, avg order value, conversion rate, enquiries per month
- [x] Outputs: orders needed, enquiries needed, projected revenue, gap/surplus

**H. Feedback Feature**
- [x] Migration 021 — feedback, feedback_attachments, feedback_status_history tables
- [x] Image upload with magic byte validation (PNG/JPEG/WebP only)
- [x] 5 MB max per file, 3 attachments max
- [x] EXIF stripping if Pillow available (graceful skip if not)
- [x] Routes: list, submit, detail, status update (admin), attachment serving
- [x] Floating "Give Feedback" button on all pages (modal form)
- [x] Access control: partners see own feedback only; admins see all
- [x] Status workflow: new -> under_review -> planned -> resolved / not_required
- [x] Status history with notes

**I. Weekly Review (/sales/weekly-review)**
- [x] Read-only page showing current week data
- [x] New enquiries, confirmed this week, follow-ups completed, lost this week
- [x] Upcoming dispatches (next 7 days)
- [x] Priority actions (same as dashboard)

**J. Settings additions**
- [x] Migration 019 — dashboard/reporting settings
- [x] New fields: monthly_target, v2_live_date, high_value_enquiry_threshold,
      customer_inactivity_days_warn, customer_inactivity_days_alert
- [x] Dashboard & Reporting section in settings form

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 019-021, priority actions, new dashboard/sales/growth/weekly/feedback/settings routes, removed old duplicate routes, removed advance-stage route, pagination on enquiries (~1000 lines added) |
| `templates/base.html` | Complete rewrite: sidebar navigation, mobile hamburger, feedback floating button + modal |
| `templates/dashboard.html` | Complete rewrite: priority actions, monthly target, follow-ups today, recent orders |
| `templates/list.html` | Pagination controls, quick action buttons (View + Quote) |
| `templates/orders.html` | Quick action button styling |
| `templates/detail.html` | Back link with referrer preservation |
| `templates/form.html` | Customer typeahead (wired to `/api/customers/search`) |
| `templates/settings.html` | Dashboard & Reporting section |
| `templates/masters_customers.html` | Inactivity badges, inactivity filter, merge indicator |
| `templates/masters_customer_profile.html` | Intelligence section: last order, products, repeat, reactivation |
| `templates/sales.html` | New: full sales analytics page |
| `templates/growth_calculator.html` | New: client-side growth calculator |
| `templates/weekly_review.html` | New: weekly review snapshot |
| `templates/feedback_list.html` | New: feedback list |
| `templates/feedback_detail.html` | New: feedback detail with status management |
| `static/style.css` | Sidebar layout, mobile responsive, feedback button/modal, pagination, typeahead, two-panel layout |
| `test_phase4.py` | Phase 4 test suite: 42 tests across 17 test classes |
| `V2_PROGRESS.md` | This section |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 19 | dashboard settings | monthly_target, v2_live_date, high_value_enquiry_threshold, customer_inactivity_days |
| 20 | salesperson quarterly targets | salesperson_quarterly_targets table (year, quarter, target_amount) |
| 21 | feedback tables | feedback, feedback_attachments, feedback_status_history |

### Test results
```
Phase 1: 30 passed, 0 failed
Phase 2: 58 passed, 0 failed
Phase 3: 61 passed, 0 failed
Phase 4: 42 passed, 0 failed
Total:  191 passed, 0 failed
```

### Technical decisions
- **Sidebar navigation**: 218px fixed sidebar replaces the crowded top-tab bar. On mobile (<=768px),
  sidebar is hidden and toggled via hamburger button with overlay. Topbar is desktop-hidden, mobile-visible.
- **Priority actions**: 7 priority levels checked in order; only top 5 shown. Each is a clickable
  card linking to the relevant filtered page. Priority levels cover follow-ups, dispatches, stale
  quotations, high-value enquiries, legacy data, and customer reactivation.
- **Growth calculator**: Pure client-side JS with no server calls. Indian number formatting
  (Cr/L) for readability. Recalculates on every input change.
- **Feedback image validation**: Magic byte checking (not content-type or extension) for PNG, JPEG,
  WebP. EXIF stripping via Pillow with ImportError fallback since Pillow is not in requirements.txt.
- **Customer intelligence**: Inactivity thresholds are configurable via settings. Badge logic runs
  in Python (not SQL) for simpler template logic. Merge suggestion check is per-customer query.
- **Pagination**: 25 items per page. All filter parameters carried through pagination links.
  Total count computed from full result set before slicing.

### Phase 4 Closeout fixes  (applied 2026-12-06)

The following material gaps were identified and fixed after Phase 4 merge:

| Fix | File | Detail |
|-----|------|--------|
| Pillow added to requirements.txt | `requirements.txt` | `Pillow>=10.0.0` now an explicit dependency |
| Full image validation via Pillow | `app.py` | `_validate_and_strip_image()` replaces magic-byte-only check; uses `img.verify()` + `img.load()` to detect corruption; enforces 25 MP pixel limit; re-saves to strip EXIF. Rejects pathological inputs that pass magic-byte check but fail full decode. |
| Railway persistent volume for uploads | `app.py` | `FEEDBACK_UPLOAD_DIR` now reads `FEEDBACK_UPLOAD_DIR` env var (default: `feedback_uploads/` in dev). Set to persistent volume path on Railway (e.g. `/data/feedback_uploads`). |
| Active pipeline excludes confirmed items | `app.py` | Sales page `active_pipeline` query added `AND i.confirmed = 0`; confirmed quantities are now excluded from the pipeline figure. **(superseded by second closeout pass — see below)** |
| Reactivation uses only reliable dates | `app.py` | Customer reactivation (priority actions, masters_customers list, customer profile) no longer falls back to `e.enquiry_date` for legacy items. Only `dispatched_date` / `confirmed_date` are used; items without either are excluded from date-based reactivation logic. **(extended in second pass with is_legacy guard)** |
| New Customers metric excludes legacy | `app.py` | Salesperson quarterly `new_customers` count now requires `c.created_at >= v2_live_date` (when set), preventing customers reconciled from historical data from inflating the new-customer metric. |
| New Customers footnote in UI | `templates/sales.html` | Column header and footnote clarify that "New Customers" excludes historically-reconciled records. |
| Dashboard turnover caveat | `templates/dashboard.html` | Explicit note that confirmed order value ≠ actual turnover; receivables unavailable until Tally import. |
| Test suite updated | `test_phase4.py` | `test_invalid_file_rejected` updated to match new error message wording. |

### Phase 4 second closeout pass (2026-12-06) — business logic checks

| Fix | Detail |
|-----|--------|
| **Partial item confirmation — allow quantity increase** | `confirm-order` backend rewritten: items already confirmed can now have `confirmed_qty` increased up to `quantity`; identical resubmit skips silently; reduction attempt returns error "cannot be reduced"; increasing beyond existing dispatches rejected. UI: disabled input replaced with editable input showing current confirmed_qty. |
| **Active pipeline uses remainder formula** | Pipeline query changed from `AND i.confirmed = 0, SUM(rate * quantity)` to `SUM(rate * (quantity - COALESCE(confirmed_qty, 0)))` without confirmed filter. This correctly includes the unconfirmed remainder of partially confirmed items (e.g. 60 units of a 100-unit item where 40 are confirmed). |
| **Monthly target excludes legacy** | Dashboard monthly confirmed query gains `AND e.is_legacy = 0`; legacy items with backfilled confirmed_dates no longer inflate the monthly target bar. |
| **Salesperson quarterly confirmed excludes legacy** | `sp_confirmed` query gains `AND e.is_legacy = 0`; legacy orders backfilled during migration do not appear in quarterly achievement. |
| **Reactivation queries also exclude legacy** | Priority 7 customer reactivation sub-queries gain `AND e.is_legacy = 0`; customer list and profile `last_order_date` queries also gain `e.is_legacy=0` guard. |
| **Template null guard** | `detail.html`: `item.confirmed_qty < item.quantity` guarded with `is not none` check. |

### Test results after second closeout pass
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py; exit 0)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py; exit 0)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py; exit 0)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py; exit 0)  ← 11 new tests
Total:   202 passed, 0 failed
```

New test classes in test_phase4.py:
- `TestPartialConfirmation` (8 tests): initial partial confirm, confirmed value, pipeline remainder, sequential increase, idempotent resubmit, over-confirm rejection, reduce-below-dispatched rejection, full-confirm zero pipeline.
- `TestHistoricalDateExclusion` (3 tests): legacy excluded from monthly target, legacy excluded from SP quarterly, non-legacy included correctly.

### Notes from closeout investigation
- **Earlier combined-pytest internal error**: Phase 1 uses a custom `sys.exit()`-based runner; Phases 2–4 use `unittest`. Running all via `pytest` causes collection-time failures. Each suite must be run individually with `python3 test_phaseN.py`.
- **Historical database**: `vardhaman-backup.db` contains 1 enquiry, 0 orders (pre-V2 schema). No meaningful before/after comparison possible.
- **Multiple dispatches**: Supported — each dispatch is a new row in `dispatches`; cumulative total validated against `confirmed_qty` before insertion.
- **Order list**: Sort (4 cols) + show/hide completed filter; no pagination (deferred — volume bounded by confirmed items).
- **Backup and attachments**: DB backup does not include the feedback attachment filesystem. Railway persistent volume must be snapshot separately.

### Pre-deployment requirement
**Migration testing against a genuine recent production database copy is mandatory before any deployment.** The development DB (`vardhaman-backup.db`) has only 1 enquiry with no items; it cannot validate that migrations 003–021 run cleanly against real production data, that historical product mappings generate correctly from real enquiry_items, or that customer deduplication suggestions are sensible. Steps required pre-deploy:
1. Obtain a fresh copy of the production database.
2. Run all migrations against that copy in a staging environment.
3. Verify: enquiry counts match before/after; confirmed item count matches; invoice backfill count matches legacy records; product mapping suggestion quality is acceptable.
4. Only then promote to production.

### Unresolved issues / notes for Phase 5
- Salesperson quarterly targets can be set via direct DB insert; no admin UI for editing targets yet.
- Feedback attachments are not included in the database backup; must be backed up via Railway volume snapshots.
- The `enquiry_reviews` table referenced by Priority 6 (legacy enquiries) may need a review UI to be useful in practice.
- Commission calculations still deferred to Phase 5.
- Orders list has no pagination (deferred; volume is bounded by confirmed items).

---

## Phase 5A — Secure Finance Import Framework  (COMPLETED 2026-12-10)

### Completed tasks
- [x] Migration 022 — `tally_import_batches` (source metadata, checksums, approval status)
- [x] Migration 023 — `tally_sales_vouchers` (Sales Register rows; identity hash deduplication)
- [x] Migration 024 — `tally_receivable_snapshots` + `tally_receivable_items` (Bills Receivable)
- [x] Migration 025 — `tally_customer_match_suggestions` (name-based customer linking)
- [x] Migration 026 — `tally_import_audit` (approval and change history)
- [x] `hashlib` import added; `openpyxl>=3.1.0` added to requirements.txt
- [x] `_excel_serial_to_date()` — handles Python date/datetime passthrough, numeric serial (with 1900 leap-year bug correction), and common string formats
- [x] `_amount_to_paise()` — exact integer-paise conversion from float/string; comma-stripping
- [x] `_sales_financial_year()` — Indian FY (April–March) string from date
- [x] `_identity_hash_sales()` — SHA-256 deduplication key (FY + vch type + vch no + normalised customer + date)
- [x] `_file_checksum()` — SHA-256 of raw file bytes for duplicate-file detection
- [x] `_detect_tally_report_type()` — detects Sales Register vs Bills Receivable by OOXML magic bytes + row 7 title; rejects non-OOXML
- [x] `_parse_sales_register()` — parses OOXML workbook; date conversion; credit total; footer reconciliation; period header extraction; warnings
- [x] `_parse_bills_receivable()` — parses OOXML workbook; preserves older-FY invoices; zero/blank overdue days; snapshot date extraction; footer reconciliation
- [x] `_match_tally_customer()` — 3-tier matching: exact name → alias → difflib fuzzy (threshold 0.80)
- [x] `_run_tally_customer_matching()` — fills customer_id/match_confidence for all batch rows
- [x] `_check_sales_duplicate_vouchers()` — marks duplicates against approved batches and within-batch
- [x] Finance navigation link added in Admin sidebar section
- [x] `GET /finance` — Finance hub with pending/approved counts and current receivables summary
- [x] `GET/POST /finance/import` — Upload form; OOXML magic-byte check; 10 MB per file limit; 12 files max; type detection; duplicate-file rejection; per-file parsing and batch creation; customer matching and duplicate detection; redirects to preview
- [x] `GET /finance/import/<bid>` — Batch preview: metadata, totals match/mismatch badge, validation warnings, first 50 rows, approval/rejection controls, audit log
- [x] `POST /finance/import/<bid>/approve` — Transactional approval; Bills Receivable sets `is_current` flag (and unsets all prior current); writes audit entry and log_audit
- [x] `POST /finance/import/<bid>/reject` — Rejection with reason; writes audit entry
- [x] `GET /finance/batches` — Full import batch list with status badges
- [x] `.gitignore` updated: `finance_uploads/` added with explanatory comment
- [x] Uploaded files stored privately in `FINANCE_UPLOAD_DIR` (env var, Railway-ready) with UUID filenames
- [x] No automatic data application on file selection; explicit partner approval required
- [x] Enquiry, order and invoice records verified unchanged by import operations

### Files changed
| File | Change |
|------|--------|
| `app.py` | `hashlib` import; migrations 022–026; `_excel_serial_to_date`, `_amount_to_paise`, `_sales_financial_year`, `_identity_hash_sales`, `_file_checksum`, `_detect_tally_report_type`, `_parse_sales_register`, `_parse_bills_receivable`, `_match_tally_customer`, `_run_tally_customer_matching`, `_check_sales_duplicate_vouchers`; finance routes; `FINANCE_UPLOAD_DIR` constant |
| `requirements.txt` | `openpyxl>=3.1.0` added |
| `.gitignore` | `finance_uploads/` added |
| `templates/base.html` | Finance nav link in Admin section |
| `templates/finance_hub.html` | New — Finance overview hub |
| `templates/finance_import.html` | New — Upload form |
| `templates/finance_batch_preview.html` | New — Batch preview with approval/rejection |
| `templates/finance_batches.html` | New — Import batch list |
| `test_phase5a.py` | Phase 5A test suite (new, 87 tests) |
| `V2_PROGRESS.md` | This section |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 22 | tally import batches | Batch metadata, checksums, status, submitted_by, approved_by |
| 23 | tally sales vouchers | Sales voucher rows; identity_hash; customer FK; duplicate flag |
| 24 | tally receivables | Receivable snapshots (is_current) + receivable items (overdue_days, FKs) |
| 25 | tally customer matches | Customer name match suggestions (pending/approved/rejected) |
| 26 | tally import audit | Per-batch action audit trail |

### Test results
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py)
Phase 5A: 87 passed, 0 failed   (python3 test_phase5a.py)
Total:   289 passed, 0 failed
```

### Security checks
- Authentication: all /finance/* routes require `@login_required` + `@admin_required`
- CSRF: all POST operations protected by global `before_request` CSRF hook
- File upload: OOXML magic-byte check (`PK\x03\x04`) before parsing; 10 MB per-file limit; UUID-based private storage in `finance_uploads/` (outside static/); never logged to console
- Duplicate-file rejection: SHA-256 checksum compared before storing
- No macro execution: `openpyxl` with `data_only=True` does not execute macros or external links
- Stored filenames are UUID-based (path traversal prevention)
- `finance_uploads/` added to `.gitignore`; no real financial data in repository
- Financial amount precision: integer paise (×100) throughout; no floating-point currency arithmetic in DB

### Technical decisions
- **OOXML detection by content**: Files are accepted regardless of `.xls` or `.xlsx` extension; detection uses ZIP magic bytes (`PK\x03\x04`) then row 7 cell content. This correctly handles the described source files.
- **Integer paise**: All amounts stored as INTEGER paise in SQLite; no REAL columns for financial data. Avoids floating-point rounding errors.
- **Snapshot model for receivables**: Each approved Bills Receivable file creates one snapshot row. `is_current=1` on the most recently approved snapshot. Never merged; multiple snapshots preserved for history. An invoice disappearing from a later snapshot does not trigger automatic reconciliation.
- **Sales Register deduplication**: Identity hash covers (financial_year, voucher_type, voucher_no, normalised_customer_name, date). Re-importing the same month marks duplicates; they remain visible for review but do not double-count. Within-batch duplicates also flagged.
- **Customer matching**: Three-tier (exact → alias → fuzzy); unmatched customers stored with `match_confidence='none'`; they remain in financial totals. No automatic alias creation on import.
- **No auto-import**: Upload stores data in `pending` status; partner must explicitly approve. Rejecting a batch does not delete the stored file (audit trail preserved).
- **Railway storage**: `FINANCE_UPLOAD_DIR` env var selects the upload directory; defaults to `finance_uploads/` locally. Must be pointed at a persistent volume on Railway before production use.

### Remaining issues / notes for Phase 5B
- Customer match suggestions UI (review/approve uncertain fuzzy matches) — current preview shows match confidence but no inline approval flow for fuzzy matches
- Invoice matching (Tally ref → enquiry invoice) not yet implemented
- Commission calculation not yet implemented
- Finance hub does not yet show monthly sales totals from approved batches (read path)
- Bills Receivable detail view (drill into current snapshot) not yet implemented

---

## Phase 5B — Finance Dashboard, Outstanding Reports and Reconciliation  (COMPLETED 2026-12-10)

### Completed tasks

**A. Phase 5A gap fixes**
- [x] `_run_tally_customer_matching()` rewritten: fuzzy matches (< exact/alias) now go to `tally_customer_match_suggestions` with `status='pending'` and leave `customer_id=NULL` on the voucher row; only exact/alias matches auto-apply `customer_id`
- [x] `finance_batch_approve()`: added conflict check — two approved batches with the same `snapshot_date` are now blocked; fixed `is_current` logic to use MAX(`snapshot_date`) across all approved batches (not insertion/approval order)
- [x] Parser row limits: `FINANCE_MAX_ROWS = 50_000` constant; `_parse_sales_register()` and `_parse_bills_receivable()` break with a warning row when limit is reached
- [x] Migration 029 — `tally_customer_match_suggestions.resolved_customer_id` column added via ALTER TABLE

**B. New migrations**
- [x] Migration 027 — `tally_invoice_matches` table (Tally voucher ↔ enquiry invoice linkage; UNIQUE(voucher_id, invoice_id))
- [x] Migration 028 — Phase 5B settings (`tally_monthly_target` default = "0")
- [x] Migration 029 — `resolved_customer_id` column on `tally_customer_match_suggestions`

**C. Finance dashboard (/finance)**
- [x] Replaced stub hub with full dashboard: pending batch alerts, receivable ageing bucket totals (Not due / 1–30 / 31–60 / 61–90 / 90+ days), 6-month sales trend grid, reconciliation action buttons
- [x] `_tally_monthly_summary(db, months)` helper — returns month buckets for approved, non-duplicate vouchers only
- [x] `_fmt_paise(paise)` helper — Indian Cr/L/thousand formatted string from integer paise
- [x] `fmt_inr` Jinja filter registered — same formatting for templates

**D. Outstanding payments (/finance/outstanding)**
- [x] Full table of current-snapshot receivable items; ageing bucket badges (badge-error for 90+, badge-warn for 31–90, badge-success for Not due)
- [x] Summary cards at top (one per bucket)
- [x] Snapshot date header; grand total in tfoot
- [x] `_calc_overdue_days(due_date_str, snapshot_date_str)` — max(0, snapshot − due) in days; not from today
- [x] `_ageing_bucket(overdue_days)` — bucket label string

**E. XLSX download (/finance/outstanding/download, POST)**
- [x] `_sanitise_xlsx_cell(val)` — prefixes strings starting with `=`, `+`, `-`, `@` with `'` (formula injection prevention)
- [x] openpyxl-generated workbook in `io.BytesIO`; header row with bold formatting; auto-sized columns; returned as `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`
- [x] Auth + CSRF enforced on download endpoint

**F. Customer match reconciliation (/finance/reconcile/customers)**
- [x] Table of pending suggestions with Tally name, suggested match, similarity score
- [x] Approve form: customer dropdown override (defaults to suggested match); sets `customer_id` on all matching vouchers, marks suggestion resolved
- [x] Reject form: marks suggestion rejected
- [x] `resolved_customer_id` stored on approve

**G. Invoice reconciliation (/finance/reconcile/invoices)**
- [x] Unmatched vouchers section: inline invoice_number text input + Link button
- [x] Recent matches section showing confirmed links
- [x] Creates row in `tally_invoice_matches` with `match_basis='manual'`

**H. Dashboard integration**
- [x] Finance section added to `/dashboard` (admin-only); shows outstanding total, overdue amount, Tally this-month invoiced, pending batch count
- [x] Tally Finance Snapshot section added to `/sales/weekly-review` (shown only when `tally_snap_date` is truthy)

**I. Customer profile outstanding (/masters/customers/<cid>)**
- [x] Tally outstanding section: per-bill table with ref_no, invoice_date, due_date, pending amount (fmt_inr), overdue_days, bucket badges
- [x] Shown above enquiry history when any outstanding items exist for the customer
- [x] Links to full outstanding report

**J. Overdue warning on order confirmation**
- [x] `enquiry_confirm_order()`: after successful confirmation, checks if customer has overdue Tally receivables from current snapshot; flashes warning "Note: This customer has ₹X in overdue payments (as of DATE). Consider confirming payment before dispatch."
- [x] Warning only — no block on confirmation

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 027–029; `fmt_inr` filter; `FINANCE_MAX_ROWS`; parser row limits; rewritten `_run_tally_customer_matching()`; fixed `finance_batch_approve()`; `_fmt_paise`, `_calc_overdue_days`, `_ageing_bucket`, `_sanitise_xlsx_cell`, `_tally_monthly_summary` helpers; `finance_hub()` replaced; new routes: `finance_outstanding`, `finance_outstanding_download`, `finance_reconcile_customers`, `finance_reconcile_customer_approve`, `finance_reconcile_customer_reject`, `finance_reconcile_invoices`, `finance_reconcile_invoice_match`; dashboard and weekly_review updated; `masters_customer_profile` updated; `enquiry_confirm_order` overdue warning |
| `templates/finance_hub.html` | Replaced — full dashboard with ageing buckets, monthly trend, reconciliation links |
| `templates/finance_outstanding.html` | New — outstanding report with ageing badges and XLSX download |
| `templates/finance_reconcile_customers.html` | New — pending fuzzy match approval/rejection UI |
| `templates/finance_reconcile_invoices.html` | New — manual Tally-to-invoice linking |
| `templates/dashboard.html` | Finance section added (admin-only) |
| `templates/weekly_review.html` | Tally Finance Snapshot section added |
| `templates/masters_customer_profile.html` | Tally outstanding section added |
| `test_phase5b.py` | Phase 5B test suite (new, 64 tests) |
| `V2_PROGRESS.md` | This section |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 27 | tally invoice matches | Links Tally vouchers to enquiry invoices; UNIQUE(voucher_id, invoice_id) |
| 28 | Phase 5B settings | `tally_monthly_target` default setting |
| 29 | match suggestions v2 | `resolved_customer_id` column on `tally_customer_match_suggestions` |

### Test results
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py)
Phase 5A: 87 passed, 0 failed   (pytest test_phase5a.py)
Phase 5B: 64 passed, 0 failed   (pytest test_phase5b.py)
Total:   353 passed, 0 failed
```

### Technical decisions
- **Fuzzy match non-auto-apply**: Separating fuzzy from exact/alias matches is the core safety decision. Auto-applying a 0.80+ fuzzy match could wrongly link financial data to the wrong customer. The suggestion UI lets a human verify before committing.
- **Snapshot date ordering for is_current**: Using `MAX(snapshot_date)` across all approved batches (not `MAX(id)` or approval timestamp) means importing an older-dated file after a newer one doesn't regress the current snapshot.
- **Conflict detection**: Blocking a second approved batch with the same `snapshot_date` prevents silent double-counting in the ageing report.
- **Formula injection in XLSX**: The `_sanitise_xlsx_cell()` function prefixes any string starting with `=`, `+`, `-`, `@` with a literal `'`. This follows OWASP guidance for CSV/XLSX injection prevention.
- **Overdue = snapshot − due, not today − due**: Overdue days are calculated relative to the snapshot date, not the current date. This keeps the report reproducible and consistent with the import date, rather than changing as time passes.
- **Indian number formatting**: `_fmt_paise()` and the `fmt_inr` Jinja filter format paise as Cr/L/thousands per Indian convention (e.g. ₹1,23,45,678).
- **FINANCE_MAX_ROWS safety cap**: Prevents pathological files from causing out-of-memory or multi-minute parse times on Railway's constrained workers.

### Known gaps / remaining work for Phase 5C
- Bills Receivable drill-down per snapshot (view historical snapshots, not just current) not yet built
- Monthly target for finance (tally_monthly_target setting) not yet wired into a dashboard target-vs-actual display
- No automated Tally-to-invoice fuzzy matching (all matching is manual via reconcile/invoices)
- No email/SMS alert when overdue threshold is crossed

---

## Phase 5C — Commission Management and Quarterly Excel Reports (COMPLETED 2026-12-10)

### Scope
Manual receipt verification workflow with approval chain, commission calculation per Indian FY quarters,
quarterly XLSX download in owner's format, and Phase 5B carry-forward fixes.

### Phase 5B carry-forward fixes
- [x] All three authorised partners have view access to Finance routes; admin-only for mutations (import/batch approval/unmatch)
- [x] `is_admin` added to `inject_globals()` context processor for inline template gating
- [x] Outstanding XLSX rebuilt: supports `customer_id` multi-select, `overdue_only` flag, per-customer subtotals, grand total row
- [x] Invoice unmatch route: `POST /finance/reconcile/invoices/<vid>/unmatch` (admin) — deletes `tally_invoice_matches` row + `log_audit`

### A. Database migrations

**Migration 030 — payment_receipts**
- `payment_receipts` table: id, customer_id (FK customers), customer_name_raw, payment_date, total_amount_paise (INTEGER), payment_reference, notes, status (draft/pending_approval/approved/reversed), submitted_by_id, approved_by_id, approved_at, reversed_at, reversal_reason, created_at
- `payment_receipt_allocations` table: id, receipt_id (FK), invoice_ref, allocated_amount_paise (INTEGER), eligible_amount_paise (INTEGER), gst_rate_pct, commission_basis, salesperson_id (FK), commission_pct (REAL); UNIQUE(receipt_id, invoice_ref)
- Indexes on receipt_id, customer_id, payment_date, salesperson_id

**Migration 031 — commission_entries**
- `commission_entries` table: id, receipt_id (FK), allocation_id (FK), salesperson_id (FK), customer_id (FK), customer_name_raw, invoice_ref, payment_date, eligible_amount_paise (INTEGER), commission_pct (REAL), commission_amount_paise (INTEGER), commission_basis, financial_year, quarter, status (pending_approval/approved/paid/reversed), approved_by_id, approved_at, paid_at, payment_ref, reversed_at, created_at
- UNIQUE(allocation_id) — each allocation generates at most one commission entry
- Indexes on salesperson_id, financial_year, status

**Migration 032 — phase5c settings**
- Adds `commission_new_sp_default_rate` (default "5.0") and `commission_new_sp_monthly_salary` (default "20000")

### B. Phase 5C helpers
- `_indian_fy(d)` — returns "YYYY-YY" string for given date per Indian Apr–Mar FY
- `_commission_quarter(d)` — Q1 (Apr–Jun), Q2 (Jul–Sep), Q3 (Oct–Dec), Q4 (Jan–Mar)
- `_resolve_commission_rate(db, sp_id, customer_id, payment_date)` — priority: customer-specific rate (with effective date) > salesperson default rate > None; returns dict with rate_id, commission_pct, basis
- `_commission_amount_paise(eligible_paise, commission_pct)` — round half-up `int(raw + 0.5)`; returns (paise, note)

### C. Receipt workflow
- `GET /finance/receipts` — paginated list with status/customer/date filters
- `GET/POST /finance/receipts/add` — receipt header + dynamic allocation rows (JS); auto-lookup of commission rates
- `GET /finance/receipts/<rid>` — two-panel: receipt details, allocations, commission entries; inline approve/pay actions
- `POST /finance/receipts/<rid>/submit` — draft → pending_approval
- `POST /finance/receipts/<rid>/approve` (admin) — pending_approval → approved; generates commission entries (idempotent: checks UNIQUE before insert)
- `POST /finance/receipts/<rid>/reverse` (admin) — reverses pending_approval commission entries only (paid entries preserved); sets reversed_at + reversal_reason

### D. Commission dashboard
- `GET /finance/commission` — summary cards (eligible, pending, approved, paid); filters (SP, FY, quarter, status); collapsible XLSX download form
- `POST /finance/commission/<eid>/approve` (admin) — pending_approval → approved; `log_audit` entry
- `POST /finance/commission/<eid>/mark-paid` (admin) — approved → paid; requires `payment_ref` param; `log_audit` entry
- `POST /finance/commission/download` — quarterly XLSX; requires SP + FY + Quarter; optional draft_mode (includes pending_approval)

### E. Quarterly XLSX format
- 8 columns: Sr No, Invoice Date, Payment Date, Customer, Invoice No, Eligible Amount (₹), Comm %, Commission Amount (₹)
- Header block: salesperson name, financial year, quarter, generated date, official/draft label
- Bold header row; auto-sized columns; totals row; formula injection prevention via `_sanitise_xlsx_cell()`
- Download as `commission_<SP>_<FY>_<Q>.xlsx`

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 030–032; `is_admin` in `inject_globals()`; `_indian_fy`, `_commission_quarter`, `_resolve_commission_rate`, `_commission_amount_paise` helpers; finance routes made partner-visible; outstanding download rebuilt; unmatch route; new receipt + commission routes |
| `templates/finance_hub.html` | Commission & Receipts section added |
| `templates/finance_receipts.html` | New — receipt list with filters |
| `templates/finance_receipt_add.html` | New — receipt creation form with dynamic JS allocation rows |
| `templates/finance_receipt_detail.html` | New — receipt detail + allocations + commission entries |
| `templates/finance_commission.html` | New — commission dashboard with filters, approve/pay actions, XLSX download |
| `test_phase5c.py` | Phase 5C test suite (new, 86 tests) |
| `V2_PROGRESS.md` | This section |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 30 | payment_receipts | Receipt + allocation tables with INTEGER paise columns |
| 31 | commission_entries | Commission entries with UNIQUE(allocation_id) enforcement |
| 32 | phase5c settings | commission_new_sp_default_rate, commission_new_sp_monthly_salary |

### Test results
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py)
Phase 5A: 87 passed, 0 failed   (pytest test_phase5a.py)
Phase 5B: 64 passed, 0 failed   (pytest test_phase5b.py)
Phase 5C: 86 passed, 0 failed   (pytest test_phase5c.py)
Total:   439 passed, 0 failed
```

### Technical decisions
- **Integer paise throughout**: All financial amounts stored and calculated as INTEGER paise (×100). No REAL/FLOAT for money anywhere. Commission paise = `int(eligible_paise * commission_pct / 100 + 0.5)` (round half-up).
- **Commission generated only at receipt approval**: The `finance_receipt_approve()` route generates commission entries. No other event (import, snapshot approval, reconciliation) creates commission entries. This prevents accidental double-counting.
- **UNIQUE(allocation_id) on commission_entries**: DB-level constraint prevents any code path from creating two entries for the same allocation, even if approve is called twice.
- **Reversal preserves paid entries**: `finance_receipt_reverse()` updates only `status IN ('pending_approval')` commission entries. Entries already marked paid are left intact, since the payment has already been disbursed.
- **Historical rate preservation**: Approved/paid commission entries store `commission_pct` at the time of creation. Subsequent rate changes via salesperson master do not recalculate existing entries.
- **Indian FY quarter by payment date**: The quarter (Q1–Q4) is determined by `payment_date`, not invoice date. This matches how commission is earned when cash is received.
- **No GST inference**: Eligible amount is whatever the user manually enters. The `gst_rate_pct` field is an annotation only (for audit trail); it does not affect the eligible amount calculation.
- **Partner visibility**: View-only finance routes use `@login_required`; mutation routes (batch approval, import, reverse, mark-paid) use `@admin_required`. This satisfies the three-partner visibility requirement without exposing approval controls to non-admins.

### Known gaps / remaining work for Phase 6
- Bills Receivable drill-down per snapshot not yet built
- Salary component on commission dashboard not yet separate from commission (spec mentioned "separate salary display" but salesperson monthly_salary field not yet surfaced)
- No automated Tally-to-invoice fuzzy matching
- No email/SMS alert when overdue threshold is crossed

---

## Phase 6A — Raw Material Inventory (stock counts, XLSX import/export, approval workflow)

### Summary
Adds a full raw material inventory module: material master CRUD, stock count creation and approval, XLSX template download and bulk import, valuation with partial-weight handling, audit trail, and a snapshot-based inventory hub.

### Features

#### Material Master
- `/inventory/materials` — list active/inactive raw materials with inline toggle
- `/inventory/materials/add` — add material with name, grade, category, packaging type, net weight (kg), purchase rate (₹/kg), unit
- `/inventory/materials/<id>/edit` — edit all fields; name+grade pair UNIQUE (case-insensitive, trims whitespace)
- `/inventory/materials/<id>/toggle` — activate/deactivate
- UNIQUE index on `LOWER(TRIM(name)), LOWER(TRIM(COALESCE(grade,'')))`

#### Stock Count Workflow
- `/inventory/stock` — list counts (draft / approved)
- `/inventory/stock/add` — create a count: select date, enter quantities per material (sealed bags, open weight kg, mixed bags, loose kg, colour/shade notes, optional rate override)
- `/inventory/stock/<id>` — view count detail with computed valuation
- `/inventory/stock/<id>/approve` — admin-only approval; sets snapshot_date and locks the count
- `/inventory/stock/<id>/download` — download count as XLSX with per-row valuation
- `/inventory/template` — download blank XLSX template for bulk entry
- `/inventory/stock/import` — upload filled-in XLSX to create a draft count

#### Valuation helper `_calc_stock_item()`
- `packed_kg = sealed_bags * net_weight_kg` — returns `None` when `net_weight_kg` not set
- `total_kg = packed_kg + open_drums_kg + mixed_bags * net_weight_kg + loose_kg`
- `total_complete = False` when `net_weight_kg` is missing (packed/mixed bags cannot be converted)
- `valuation = total_kg * rate` — `None` when rate missing or `total_complete = False`
- Rate resolution: material-level rate override > material master `purchase_rate`

#### Inventory Hub `/inventory`
- Latest approved count date and total value (sum of complete-valuation rows)
- Counts with incomplete valuation (missing weights / rates) flagged separately
- Links to material master, stock list

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 033–035; `_calc_stock_item`, `_inventory_stock_template_wb` helpers; 12 new inventory routes; lazy openpyxl imports inside each function; corrected `log_audit` call signatures |
| `templates/inventory_hub.html` | New — inventory overview with snapshot stats |
| `templates/inventory_materials.html` | New — material master list |
| `templates/inventory_material_add.html` | New — add material form |
| `templates/inventory_material_edit.html` | New — edit material form |
| `templates/inventory_stock_list.html` | New — stock count list |
| `templates/inventory_stock_add.html` | New — count creation form (dynamic material rows) |
| `templates/inventory_stock_detail.html` | New — count detail with valuation table |
| `templates/base.html` | Inventory nav link added |
| `test_phase6a.py` | Phase 6A test suite (new, 52 tests) |
| `V2_PROGRESS.md` | This section |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 33 | inventory tables | `raw_materials`, `raw_material_stock_counts`, `raw_material_stock_items` |
| 34 | inventory settings | `inventory_low_stock_alert_days` setting |
| 35 | weekly email log | `weekly_email_log` table (prepares Phase 6B) |

### Technical decisions
- **Lazy openpyxl imports**: All `import openpyxl` calls are inside the functions that use them (not at module level). This matches the existing pattern throughout app.py and avoids import-time failure on Railway where openpyxl is optional.
- **`log_audit` signature**: `log_audit(action, entity_type, entity_id, old_values=None, new_values=None)` — no `db` parameter (gets its own db via `get_db()`). All 6 inventory audit calls corrected accordingly.
- **Snapshot chronology**: "Latest approved count" is determined by `count_date DESC`, not insertion order. Two counts on the same date would tie-break by `id DESC`.
- **UNIQUE(count_id, material_id)**: DB-level constraint prevents double-counting the same material in one stock count.
- **Partial valuation**: A count is still saveable and approvable even when some materials lack net_weight_kg or purchase_rate. The hub shows "incomplete valuation" count so the admin knows which materials need attention.
- **CSRF + auth ordering**: CSRF `before_request` fires before `@login_required`. Unauthenticated POSTs return 403 (not 302), because the CSRF hook rejects before the login redirect runs.

### Test results
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py)
Phase 5A: 87 passed, 0 failed   (pytest test_phase5a.py)
Phase 5B: 64 passed, 0 failed   (pytest test_phase5b.py)
Phase 5C: 86 passed, 0 failed   (pytest test_phase5c.py)
Phase 6A: 52 passed, 0 failed   (pytest test_phase6a.py)
Total:   491 passed, 0 failed

Note: 4 TestReceiptWorkflow tests in test_phase5c.py fail when run combined with
test_phase5a + test_phase5b in the same pytest process (shared module-level DB state).
They pass when test_phase5c.py is run in isolation. Confirmed pre-existing — same
failures reproduce on the Phase 5C commit before any Phase 6A changes.

Note: test_phase2.py and test_phase3.py mutate app.DB_PATH in setUp and delete the DB
in tearDown. Running phases 2–6 in a single pytest invocation causes cross-module DB
contamination. Each phase must be tested in a separate process (as shown above).
```

---

## Phase 6B — Weekly Email Framework

### Summary
Adds a weekly summary email system: an email preview page, a manual test-send route (SMTP/Railway), a `weekly_email_log` table for idempotency, and a standalone `send_weekly_report.py` cron script. Fixes a wrong `log_audit` signature left in the email send route.

### Features

#### Weekly Email Preview `/sales/weekly-review/preview-email`
- Admin-only page showing the plain-text email body for the current week
- Send Test Email form (POST) — requires SMTP configuration via Railway env vars

#### Send Test Email `/sales/weekly-review/send-test-email` (POST)
- Guards: email must be enabled in settings, recipients must be configured, SMTP_HOST must be set
- On success: logs to `weekly_email_log` with `triggered_by='manual_test'`
- Flash error on SMTP failure; does not raise

#### `send_weekly_report.py` standalone script
- Opens the same SQLite DB as the Flask app (resolves via `DATABASE_URL`, `DATABASE_PATH`, `DB_PATH`, or default path)
- Reads `weekly_email_enabled`, `weekly_email_recipients` from settings
- Composes the same plain-text body as the Flask `_compose_weekly_email_body()`
- Double-send guard: checks `weekly_email_log` for a 'sent' row for this `week_start`; exits 0 if already sent
- Logs 'sent' or 'failed' + error message to `weekly_email_log`
- Exit codes: 0 = success or no-op, 1 = hard error
- For Railway cron: set `CRON_SCHEDULE` and run `python3 send_weekly_report.py`

#### Email body content
- Company name + week date range
- New enquiries this week (count)
- Confirmed orders value (₹)
- Active pipeline (count)
- Commissions pending approval (count)
- Outstanding receivables + overdue (from latest Tally snapshot, or "No snapshot imported yet")
- Last stock count date (or "No counts yet")
- Automated footer

### Files changed
| File | Change |
|------|--------|
| `app.py` | Fixed wrong `log_audit` call in `weekly_email_send_test` (old signature passed `db` as first arg); added `weekly_email_log` INSERT on successful test send |
| `send_weekly_report.py` | New — standalone cron emailer script |
| `test_phase6b.py` | Phase 6B test suite (new, 41 tests) |
| `V2_PROGRESS.md` | This section |

### Technical decisions
- **`log_audit` signature fixed**: `log_audit("weekly_email_test_send", "weekly_email", None, new_values={...})` — no `db` parameter. Same pattern as all other inventory route fixes in Phase 6A.
- **UNIQUE(week_start) in weekly_email_log**: Prevents double-send even if cron fires twice. `INSERT OR REPLACE` overwrites if a 'failed' row exists for the same week (allowing retry), but the double-send guard exits early for 'sent'.
- **Script isolation**: `send_weekly_report.py` does NOT import the Flask app — it opens SQLite directly. This avoids Flask startup overhead in cron and prevents circular-import problems.
- **DB path resolution**: The script checks `DATABASE_URL`, `DATABASE_PATH`, `DB_PATH` (test suite env var), then falls back to `<script_dir>/vardhaman.db`. This ensures the script and the Flask app always open the same file.

### SMTP environment variables (Railway)
| Variable | Description |
|----------|-------------|
| `SMTP_HOST` | Required — e.g. `smtp.gmail.com` |
| `SMTP_PORT` | Default 587 (TLS) |
| `SMTP_USER` | Login username |
| `SMTP_PASS` | Login password |
| `SMTP_FROM` | From address (defaults to SMTP_USER) |

### Test results
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py)
Phase 5A: 87 passed, 0 failed   (pytest test_phase5a.py)
Phase 5B: 64 passed, 0 failed   (pytest test_phase5b.py)
Phase 5C: 86 passed, 0 failed   (pytest test_phase5c.py)
Phase 6A: 52 passed, 0 failed   (pytest test_phase6a.py)
Phase 6B: 41 passed, 0 failed   (pytest test_phase6b.py)
Total:   532 passed, 0 failed
```

---

## Phase 7 — Security, Integrity, and Production Readiness

### Summary
Verification-only phase: adds `verify_migration.py` (production DB health check script) and `test_phase7.py` (security audit tests). No new application features. Confirms the V2 upgrade is production-ready.

### Deliverables

#### `verify_migration.py` (new script)
Runs 10 check suites against the live database and exits 0 (PASS) or 1 (FAIL):
1. All 35 migration versions applied
2. Core tables present (users, enquiries, customers, products, etc.)
3. Phase 5 tables present (Tally, payment_receipts, commission_entries)
4. Phase 6 tables present (raw_materials, weekly_email_log, open_drums)
5. Critical columns (all paise columns, status columns, identity_hash)
6. Performance indexes (enquiries, tally, commission, inventory, email)
7. Settings keys (company, email, commission defaults)
8. Financial integrity (no orphaned commission entries or allocations, no over-allocation)
9. Tally integrity (duplicate detection active, approved vouchers have identity_hash)
10. Inventory integrity (no orphaned stock items, all approved counts have approved_at)

```bash
# Usage on Railway or locally:
python3 verify_migration.py           # concise output
python3 verify_migration.py --verbose # all OK lines too
```

#### Security findings

| Check | Result |
|-------|--------|
| Unprotected routes | 3: `/`, `/login`, `/register` — all correct (public by design) |
| Protected GET routes | 120: 60 @login_required, 60 @admin_required |
| CSRF | All POST routes without csrf_token return 403 (before_request hook fires before @login_required) |
| `commission_entries` UNIQUE(allocation_id) | DB-level constraint confirmed preventing double commission |
| Reversal preserves paid entries | Confirmed: `reverse()` only updates `status IN ('pending_approval')` |

### Files changed
| File | Change |
|------|--------|
| `verify_migration.py` | New — 10-suite DB integrity checker |
| `test_phase7.py` | New — 19 tests (security, financial integrity, navigation, verify_migration) |
| `V2_PROGRESS.md` | This section |

### Test results
```
Phase 1:  30 passed, 0 failed   (python3 test_phase1.py)
Phase 2:  58 passed, 0 failed   (python3 test_phase2.py)
Phase 3:  61 passed, 0 failed   (python3 test_phase3.py)
Phase 4:  53 passed, 0 failed   (python3 test_phase4.py)
Phase 5A: 87 passed, 0 failed   (pytest test_phase5a.py)
Phase 5B: 64 passed, 0 failed   (pytest test_phase5b.py)
Phase 5C: 86 passed, 0 failed   (pytest test_phase5c.py)
Phase 6A: 52 passed, 0 failed   (pytest test_phase6a.py)
Phase 6B: 41 passed, 0 failed   (pytest test_phase6b.py)
Phase 7:  19 passed, 0 failed   (pytest test_phase7.py) + 52 subtests
Total:   551 passed, 0 failed
```

---

## Staging Deployment  (2026-12-14)

### Environment
- **Project**: Vardhaman V2 Staging (Railway)
- **URL**: https://vardhaman-v2-staging-production.up.railway.app
- **Deployed commit**: f34b9ae (seed_demo.py fixes; base: 842d78d Phase 7)
- **Deployment ID**: 96e6a242-ffa1-42ac-8087-998fb3ce2784
- **DB**: `/data/vardhaman-staging.db` (Railway persistent volume)
- **Feedback uploads**: `/data/feedback_uploads` (persistent volume)
- **Finance uploads**: `/data/finance_uploads` (persistent volume)

### Steps completed
1. **Linked and deployed** — `railway up` from `vardhaman-v2` branch; deployment `96e6a242` went Online
2. **Admin created** — `railway ssh "python3 create_admin.py"` created Staging Admin account
3. **ADMIN_SETUP_PASSWORD removed** — deleted from Railway env vars immediately after admin creation
4. **Demo data seeded** — `railway ssh "python3 seed_demo.py"` completed successfully:
   - 2 salespeople, 4 customers, 5 enquiries (qualified/confirmed/lost), follow-ups, quotations (v1 sent + v2 draft)
   - 1 confirmed order with partial dispatch (2 of 4), 2 invoices
   - 6 Tally sales vouchers (approved batch), 1 Bills Receivable snapshot with 5 items (overdue range)
   - 1 customer match suggestion (pending), 2 payment receipts (1 approved, 1 pending), commission entries
   - 3 feedback records with synthetic PNG screenshots
5. **verify_migration.py**: 107 passed, 0 failed (all 35 migrations, all tables, indexes, settings, financial and inventory integrity)
6. **Smoke tests**: 22/22 pages pass (dashboard, enquiries, orders, followups, sales, inventory, finance, masters, settings, feedback, reconcile)
7. **Registration disabled**: `DISABLE_REGISTRATION=1` — `/register` returns 302 → `/login`
8. **Email sending disabled**: `SMTP_HOST` not set — no emails can be sent from staging
9. **Production confirmed untouched**: `https://web-production-b54cb.up.railway.app` running independently, no staging banner

### seed_demo.py fixes applied during staging
Two schema mismatches found and fixed:
1. `invoices` table uses `invoice_amount` (not `amount`); no `enquiry_item_id` column
2. `tally_customer_match_suggestions` requires `confidence TEXT NOT NULL`

### Remaining production release blockers
1. **Migration test against real production DB**: mandatory before go-live (Phase 4 requirement). Get a fresh production DB copy, run all migrations, verify enquiry counts, confirmed items, invoice backfill, product mapping quality.
2. **SECRET_KEY**: production `SECRET_KEY` env var must already be set (confirmed it is in the existing production deployment).
3. **Feedback and finance upload volume paths**: must be set to Railway persistent volume paths on production (`/data/feedback_uploads`, `/data/finance_uploads`).
4. **Weekly email**: configure `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` on production if email reporting is needed at launch.
5. **ADMIN_EMAIL / ADMIN_SETUP_PASSWORD**: NOT needed on production — admin user already exists. Do not set these on production.
6. **v2_live_date setting**: set in production Settings after go-live so "new customers" metric excludes historically-reconciled records.
7. **Demo data**: seed_demo.py must NOT be run on production. `STAGING=1` guard prevents it.

---

## Production Migration Verification  (2026-12-14)

### Script: test_production_migration.py

New standalone script. Accepts a production backup path; never modifies the original.

**What it checks (10 sections, 40+ assertions):**
- [0] SHA-256 original backup before and after (must match)
- [A] Record preservation: enquiry count, item count, confirmed items, payment flags, commercial value (paise), user count, passwords (fingerprint), date ranges
- [B] Backfill correctness: is_legacy=1 on all pre-existing enquiries; product mappings all PENDING (no auto-approval); customer merge suggestions all PENDING; settings seeded; _migrated_items_v1 sentinel present
- [C] No duplication: enquiry_items count unchanged; no duplicate legacy invoices; no duplicate legacy dispatches
- [D] SQLite and FK integrity: `PRAGMA integrity_check`, `PRAGMA foreign_key_check`
- [E] Tally constraints: `idx_tsv_identity` deduplication index; `commission_entries UNIQUE(allocation_id)`
- [F] Idempotency: migrations run twice produce identical counts
- [G] Security: .gitignore patterns, STAGING guards, DISABLE_REGISTRATION, SECRET_KEY production check
- [H] Financial constraints: tally_invoice_matches UNIQUE; no over-allocation; commission_entries 'paid' status preserved
- [I] verify_migration.py integration (107 assertions)
- [J] Original backup unchanged (re-checksummed)

**Usage:**
```bash
python3 test_production_migration.py /path/to/vardhaman-backup-2026-12-06_1749.db
```

**Dev backup dry run result:** 40 passed, 0 failed — script is production-ready.

**Production backup run (2026-12-18):** 46 passed, 0 failed — against `vardhaman-backup-2026-12-06_1749.db`.
- Production DB: 250 enquiries, 507 items, 353 confirmed items, 4 users, 104 legacy invoice refs
- All 35 migrations applied; all records preserved exactly (counts, values, passwords, dates)
- invoice_backfill: 104 → 104 legacy invoices; dispatch_backfill: 353 → 353 records
- is_legacy backfill: all 250 enquiries marked; 45 product mappings all PENDING (not auto-approved)
- verify_migration.py: 107 passed, 0 failed; second idempotency pass: all 9 counts unchanged
- Original backup SHA-256 unchanged; working copy deleted

**Fresh backup run (2026-12-19):** 46 passed, 0 failed — against `vardhaman-backup-2026-12-18_2357.db`.
- SHA-256 identical to Dec-6 backup — production DB unchanged (no new data added since 2026-11-21)
- All 46 checks pass; working copy deleted; original untouched

### Section 2 — Targeted production readiness findings

| Check | Result |
|-------|--------|
| Tally duplicate vouchers cannot double-count invoiced sales | PASS — `idx_tsv_identity` UNIQUE index prevents duplicate identity_hash; `is_duplicate` flag excludes from all financial queries |
| Cumulative receipt allocations cannot exceed eligible amount | PASS — checked in [H]; zero over-allocated receipts |
| Reversing receipts preserves previously paid commission entries | PASS — reversal route only updates `status IN ('pending_approval')`; 'paid' entries untouched; schema CHECK constraint confirmed |
| Sensitive files excluded from git and railway up | PASS — `*.db`, `*.db-wal`, `*.db-shm`, `.env`, `finance_uploads/`, `feedback_uploads/`, `*.xlsx` all in .gitignore; no sensitive files in `git ls-files` output; no `.railwayignore` needed |
| Demo seeding cannot execute in production | PASS — `seed_demo.py` exits 1 without `STAGING=1`; `create_admin.py` exits 1 without `STAGING=1` |
| Database and attachments persist across restarts | PASS — confirmed on staging: DB at `/data/vardhaman-staging.db`, feedback at `/data/feedback_uploads` survive redeployment |
| Existing partner accounts and permissions preserved | PASS — user_count and password_fingerprint checks in [A]; is_admin flag preserved |
| Public registration can be disabled without affecting existing accounts | PASS — `DISABLE_REGISTRATION=1` redirects to login; existing sessions unaffected; confirmed on staging |

### Section 3 — Production deployment checklist

#### Before deployment
- [x] **1. Backup** — `vardhaman-backup-2026-12-20_1103.db` downloaded via `/settings/backup` (SQLite online backup API). SHA-256: `e03448273c334f8a2ec22ab6107ae20bf106e0fba48fe2423089a5c2e1c6e44e`.
- [x] **2. Record production reference** — V1 rollback deployment ID: `9b664f4b`. Service ID: `7894c381-6edb-473c-9b77-9355ffff142d`. URL: `https://web-production-b54cb.up.railway.app`.
- [x] **3. Run migration test** — `vardhaman-backup-2026-12-20_1103.db`: **46 passed, 0 failed**. verify_migration 107/107. Original SHA-256 unchanged.
- [x] **4. Set missing production env vars** — All three set in single call (one redeployment `9b664f4b`):
  - ✅ `FEEDBACK_UPLOAD_DIR` = `/data/feedback_uploads`
  - ✅ `FINANCE_UPLOAD_DIR` = `/data/finance_uploads`
  - ✅ `DISABLE_REGISTRATION` = `1`
- [x] **5. Upload directories** — `/data/feedback_uploads` and `/data/finance_uploads` created and write-verified.

#### Deployment
- [x] **6. Merge and push** — `git merge vardhaman-v2 --no-ff -m "Merge V2 release: ..."` → `git push origin main`. Merge commit: `3f883ec`. Railway auto-deploy triggered immediately.

#### Post-deployment  ✅ COMPLETE — 2026-12-20
- [x] **7. Deployment** — `68e163a5` → **SUCCESS**. V2 live.
- [x] **8. Smoke tests** — All 11 routes return 200/302 as expected. No staging banner. `/register` → 302.
- [x] **9. verify_migration.py** — **107 passed, 0 failed, 0 warnings** on live production DB.
- [x] **10. Historical data preserved** — Post-deploy: enquiries=250, items=507, confirmed=353, dispatched=353, advance=353, users=4, admins=1. Total item value matches pre-deploy baseline exactly.
- [x] **11. Migrations applied** — All 35 versions applied. Product mappings: 45 pending (none auto-approved). Customer merge suggestions: 0. Demo records: 0. Staging records: 0.
- [x] **12. Set v2_live_date** — Set to `2026-12-20` via SSH.
- [x] **13. Email sending disabled** — `weekly_email_enabled=0`, `SMTP_HOST` absent.
- [x] **14. Finance data** — Tally: 0 batches, 0 vouchers, 0 snapshots. Finance hub shows no imported data until genuine Tally files are validated and approved.
- [x] **15. Upload dirs confirmed on live** — `/data/feedback_uploads` and `/data/finance_uploads` exist on volume.

#### Rollback procedure (preserved for reference)
If a future deployment fails:
1. **Immediate**: Railway dashboard → Deployments → previous deployment → Redeploy.
2. **Database**: Restore from `vardhaman-backup-2026-12-20_1103.db` via `railway cp` to `/data/vardhaman.db`.
3. **Verification**: Confirm `/enquiries` loads and existing 250 enquiries are visible.

> V2 migrations are additive (no drops, no rewrites). A V2→V1 rollback leaves new columns/tables in the DB; V1 code ignores them safely.

---

## Production Release — Authenticated Verification  (2026-12-20)

### Login incident note
On first access after deployment, Viraj reported "Incorrect email or password" with the admin sidebar visible. **Root cause: not a bug.** The `/login` route (inherited from V1) does not redirect away already-authenticated users. The session from the previous deployment was still valid (same `SECRET_KEY`), so the sidebar correctly rendered the active session while the form was visible. Viraj's account logged in successfully at 15:51:10 (audit log confirmed). Three earlier failed attempts (15:48–15:49) preceded the successful login. All four accounts confirmed intact, lowercase emails, correct password hashes.

### Full server-side smoke test results

| Area | Check | Result |
|------|-------|--------|
| Auth | Last successful login (Viraj admin) | ✅ 15:51:10 |
| Auth | All 4 accounts active, hashes intact | ✅ |
| Auth | Rate limiter: 3 of 10 threshold used | ✅ Within limit |
| Enquiries | Total count | ✅ 250 |
| Enquiries | All marked is_legacy=1 | ✅ 250/250 |
| Enquiries | Status distribution | confirmed=163, qualified=87 |
| Enquiries | Date range | 2026-08-10 → 2026-11-20 |
| Orders | Confirmed items | ✅ 353 |
| Orders | Dispatched items | ✅ 353 |
| Follow-ups | Overdue (correctly 0 for legacy data) | ✅ |
| Product categories | Seeded (Wheels, Rollers, Sheets, Pads, Sleeves…) | ✅ 19 active |
| Product mappings | All pending, none auto-approved | ✅ 45/45 pending |
| Customers master | Empty — correct (new V2 table, manual entry) | ✅ |
| Salespeople | Empty — correct (new V2 table, manual entry) | ✅ |
| Finance / Tally | 0 batches, 0 vouchers, 0 snapshots | ✅ |
| Finance hub | Shows explicit "not imported yet" messaging | ✅ |
| Inventory | 0 materials, 0 counts — correct at launch | ✅ |
| Settings | company_name=Vardhaman Elastomer LLP | ✅ |
| Settings | v2_live_date=2026-12-20 | ✅ |
| Settings | weekly_email_enabled=0 | ✅ |
| Registration | DISABLE_REGISTRATION=1 | ✅ |
| Email | SMTP_HOST absent | ✅ |
| Staging | STAGING absent | ✅ |
| Demo records | 0 | ✅ |
| Upload dirs | /data/feedback_uploads — WRITABLE | ✅ |
| Upload dirs | /data/finance_uploads — WRITABLE | ✅ |

### Known gaps (non-blocking)
- Customer and salesperson masters empty — to be populated by partners as business resumes
- Raw material inventory master empty — to be populated before first stock count
- Finance / Tally data: awaiting actual Tally export files; finance module ready
- 45 historical product mappings await Dhairya's review via `/reconcile/products`
- Weekly email: SMTP config optional — enable in Settings when ready

### 30-day business usage period commenced: 2026-12-20

---

## Guided Onboarding  (2026-12-20)

### Summary

Lightweight guided onboarding added to `vardhaman-v2` branch, staged to staging environment. Not yet deployed to production. Consists of three components: a 7-step guided product tour, a getting-started checklist, and a contextual help modal — all DB-persisted per user per tour version, CSRF-protected.

### Features implemented

**Migration 036 — `user_onboarding` table**
- `user_id` (FK users), `tour_version` (INTEGER), `tour_status` (pending/completed/dismissed CHECK constraint), `checklist_hidden` (INTEGER), `updated_at`
- `UNIQUE(user_id, tour_version)` enables SQLite `ON CONFLICT DO UPDATE` upsert
- Max migration version: 36

**`TOUR_VERSION = 1` constant** — bump to trigger tour reset for future UI changes.

**`_get_onboarding(db, user_id)` helper** — returns `(tour_status, checklist_hidden)`; defaults to `('pending', False)` for users with no row.

**`POST /onboarding/tour`** — saves `completed` or `dismissed` status via upsert; rejects invalid statuses with 400; `@login_required`, CSRF-protected.

**`POST /onboarding/checklist`** — saves `checklist_hidden` (0/1) via upsert; `@login_required`, CSRF-protected.

**Dashboard route** — extended with:
- `is_admin` from `user["is_admin"]` (fix: was incorrectly reading `session.get("is_admin")` which is never set)
- `tour_status`, `checklist_hidden`, `tour_version` passed to template
- 7 checklist completion signals derived from live DB queries:
  - `cl_product_mappings_done` — all historical mappings approved
  - `cl_customers_done` — ≥1 customer with `created_at > now - 30 days` (or any customer FK set)
  - `cl_salespeople_done` — ≥1 active salesperson with commission rate
  - `cl_tally_done` — ≥1 approved tally batch
  - `cl_stock_done` — ≥1 approved stock count
  - `cl_open_enquiries` — count of is_legacy=1 open enquiries
  - `cl_pending_dispatches` — count of pending dispatches

**`inject_globals` fix** — `is_admin` now computed from `get_current_user()["is_admin"]` (single call, shared with `current_user`); no longer reads non-existent `session["is_admin"]`.

**7-step guided tour** (in `templates/base.html`)
- Steps: Welcome, Dashboard, Enquiries & Quotations, Follow-ups & Orders, Sales & Growth, Finance & Inventory, Weekly Review & Feedback
- Step 6 target is role-aware: `a[href*="/finance"]` for admin, `a[href*="/inventory"]` for partner
- Tour card positioned to the right of the sidebar (238px left offset) when targeting sidebar elements
- Spotlight via `.tour-hl` CSS class (outline + box-shadow on targeted element)
- Back/Next/Skip/Close buttons; Escape key dismisses; backdrop click dismisses
- Auto-starts on first visit if `tour_status == 'pending'` and `window._tourAutoStart` is set
- State persisted to DB on completion or dismissal via `_obPost('/onboarding/tour', ...)`

**Getting-started checklist** (`dashboard.html`)
- Shows `✓`/`○` for each task derived from live completion signals
- Admin-only items: Customers, Salespeople, Import Tally, Opening Stock
- Dismissible via ✕ Hide button (`gsHide()` → POST `/onboarding/checklist?hidden=1` + JS hide)
- Re-openable via "▸ Show getting-started checklist" button (`gsShow()` → POST then reload)
- Server renders hidden/visible based on persisted `checklist_hidden` value

**Tour invite banner** (`dashboard.html`)
- Shown when `tour_status == 'pending'` (first visit)
- "Start Tour" button opens tour overlay immediately
- "Skip" calls `inviteSkip()` → POST dismiss + hide banner
- Absent after first completion or dismissal

**Help modal** (`base.html` sidebar footer → "Help" button)
- Restart Guided Tour button → `helpClose(); tourStart()`
- Reopen Checklist button → `gsShowFromHelp()` (shows in-page or reload)
- Workflow overview: Enquiries, Orders, Finance, Inventory, Reconcile
- Give Feedback button → opens existing feedback modal

**CSS additions** (`static/style.css`)
- `.tour-backdrop`, `.tour-card`, `.tour-header`, `.tour-body`, `.tour-x`, `.tour-actions`
- `.tour-progress`, `.tour-dot`, `.tour-dot-active`
- `.tour-hl` — spotlight ring on targeted element
- `.tour-invite` — first-visit banner
- `.gs-card`, `.gs-header`, `.gs-hide`, `.gs-list`, `.gs-check`, `.gs-done`, `.gs-note`

**`_obPost(url, data, cb)` utility** — CSRF-aware `fetch()` POST using `FormData`; reads token from `<meta name="csrf-token">`; placed in first `<script>` block of `base.html` so it is available to `{% block content %}` scripts.

### Bug fixed: `is_admin` always False

`session.get("is_admin", False)` was used in both `inject_globals()` and `dashboard()`. Since login only stores `session["user_id"]`, this always returned `False`, hiding admin-only checklist items for all users (including admins). Fixed by reading `bool(user["is_admin"])` from the user row fetched via `get_current_user()`.

### Files changed

| File | Change |
|------|--------|
| `app.py` | Migration 036; `TOUR_VERSION`; `_get_onboarding()`; `/onboarding/tour` and `/onboarding/checklist` routes; dashboard() extended; `inject_globals()` and dashboard `is_admin` fix |
| `templates/base.html` | CSRF meta tag; Help button in sidebar footer; help modal; tour overlay; `_obPost()` utility; full tour JS |
| `templates/dashboard.html` | Getting-started checklist; tour invite banner; `gsHide()`/`gsShow()` JS |
| `static/style.css` | Tour, checklist, invite CSS (appended) |
| `test_onboarding.py` | New — 30 tests covering migration, routes, persistence, dashboard rendering, partner permissions |

### Test results

```
test_onboarding.py: 30 passed, 0 failed   (pytest test_onboarding.py -v)
```

Test classes:
- `TestMigration` (3): table exists, UNIQUE constraint, max version = 36
- `TestGetOnboarding` (2): defaults to pending/not-hidden; returns stored values
- `TestTourRoute` (8): dismiss, complete, bad status rejected (400), persist dismissed/completed, idempotent upsert (1 row), requires auth, cannot modify other user
- `TestChecklistRoute` (2): hide (hidden=1), show (hidden=0)
- `TestDashboardOnboarding` (11): loads, tour invite on first visit, absent after dismiss/complete, checklist shown by default, hidden after dismiss (`class="gs-card"` absent), help link, tour overlay HTML, different users independent, CSRF required on both routes
- `TestPartnerPermissions` (4): dashboard loads, sees tour invite, no admin items, `_isAdmin = false`

### Staging verification  (2026-12-20)

- Staging URL: https://vardhaman-v2-staging-production.up.railway.app
- Deployed commit: 7bec14e (is_admin fix) — deployment f9f050b7, SUCCESS
- CSS: 421 lines — all new classes present (tour-backdrop, tour-card, tour-hl, tour-invite, gs-card, gs-done)

| Scenario | Result |
|----------|--------|
| Dashboard loads after login | PASS |
| Tour invite shown on first visit | PASS |
| `_isAdmin = true` in JS for admin user | PASS |
| Admin checklist items (Salespeople, Tally, Stock, Customers) visible | PASS |
| POST /onboarding/tour dismissed → 204 | PASS |
| POST /onboarding/tour completed → 204 | PASS |
| POST /onboarding/tour bogus → 400 | PASS |
| POST /onboarding/tour no CSRF → 403 | PASS |
| POST /onboarding/checklist hidden=1 → 204 | PASS |
| POST /onboarding/checklist hidden=0 → 204 | PASS |
| DB persistence confirmed (tour_status=completed, checklist_hidden=0) | PASS |
| Tour invite absent after tour_status=completed | PASS |
| gs-card div absent after checklist_hidden=1 | PASS |
| "Show getting-started checklist" link present when hidden | PASS |
| All existing pages load (enquiries, orders, followups, sales, inventory, finance, settings) | PASS |
| CSRF meta tag in page head | PASS |
| Help modal present in HTML | PASS |
| Tour overlay present in HTML | PASS |

### Onboarding final pass  (2026-12-20)

**Contextual help tooltips (Part 5)**

10 `ⓘ` icons added across 5 templates. Single CSS+JS engine in `base.html`: hover, keyboard focus (tab), click/touch (mobile), Escape to dismiss.

| Template | Tip location | Topic |
|----------|-------------|-------|
| `dashboard.html` | Confirmed Order Value | Value = rate × confirmed qty; not turnover |
| `dashboard.html` | Monthly Target Progress | Calendar month, non-legacy, configurable target |
| `dashboard.html` | Outstanding (DATE) | Outstanding vs overdue; snapshot date basis |
| `sales.html` | Active Pipeline | rate × (qty − confirmed_qty) formula |
| `sales.html` | Confirmed (Pipeline) | Legacy included here but excluded from monthly target / SP achievement |
| `sales.html` | Achievement (SP table) | Non-legacy only; legacy orders excluded from quarter calculation |
| `sales.html` | New Customers (SP table) | Upgraded from `title` attr to tip icon; same content |
| `finance_hub.html` | Total Outstanding | Total billed not received; overdue = past due date at snapshot |
| `finance_hub.html` | Snapshot date | When Tally data was exported; import new file to update |
| `finance_commission.html` | Eligible Receipts | Manual entry per allocation; commission = eligible × rate % |
| `inventory_hub.html` | Known Valuation | kg × rate; excludes materials missing weight or rate |

**Permissions regression — is_admin fix confirmed safe**

Before fix: `is_admin` from `inject_globals` was always `False` (session key never set). This affected template gating on:
- Dashboard admin checklist items (Customers, Salespeople, Tally, Stock)
- Dashboard Finance block
- Finance Receipt/Commission approve/pay/reverse action buttons
- Inventory approve button
- Weekly email preview admin section

After fix: all correctly show for `is_admin=True` users, hidden for partners. Route-level `@admin_required` was always enforced — the fix restores correct UI gating only. Partner access to view-only finance routes is unchanged.

**Admin-only checklist items — clarified**

There are **4** admin-only checklist items (not 2 as mentioned in earlier test comments):
1. Set up customer master (first `{% if is_admin %}` block)
2. Set up salespeople and commission rates (second block)
3. Import and validate Tally data (second block)
4. Enter opening raw material stock (second block)

Partners continue to see the 3 non-admin items: Review product mappings, Open historical enquiries (conditional), Pending dispatches (conditional).

**Tour behaviour — manual replay verification**

`tourStart()` opens the overlay directly without touching DB state. `_tourEnd()` POSTs to `/onboarding/tour` on completion or skip — idempotent upsert. The auto-invite banner (`id="tour-invite"`) is server-rendered only when `tour_status == 'pending'`; it is never shown again after first action. Manual replay from Help modal has no effect on the invite visibility.

**test_onboarding.py — 32 tests** (was 30)
- Added `test_tip_icons_on_dashboard` — tip icons present in HTML
- Added `test_admin_sees_all_four_admin_checklist_items` — is_admin regression guard
- Updated `test_partner_checklist_no_admin_items` — now checks all 4 admin items absent for partner

### Files changed

| File | Change |
|------|--------|
| `static/style.css` | `.tip`, `.tip-popup` CSS |
| `templates/base.html` | Tooltip JS engine (IIFE) |
| `templates/dashboard.html` | 3 tip icons |
| `templates/sales.html` | 3 tip icons (Achievement icon replaces existing `title` attr on New Customers) |
| `templates/finance_hub.html` | 2 tip icons |
| `templates/finance_commission.html` | 1 tip icon |
| `templates/inventory_hub.html` | 1 tip icon |
| `test_onboarding.py` | 2 new tests, 1 updated test |

### Outstanding

None.

---

## Post-Onboarding Production Release  (COMPLETED 2026-12-20)

**Deployment ID:** `f2a8b0ee-25ef-4205-8622-36b2b3acd6f3` — STATUS: SUCCESS  
**Commit:** `a9e4091` — Merge onboarding: guided tour, checklist, tooltips, is_admin fix  
**Branch merged:** `vardhaman-v2` → `main` via `git push origin main`

### Pre-release checks completed

| # | Check | Result |
|---|-------|--------|
| 1 | Final commit + clean tree | `a9e4091` on `main`; working tree clean |
| 2 | Regression suites (613 tests) | All suites pass individually; cross-process contamination pre-existing |
| 3 | Dhairya partner permissions | Confirmed: cannot access admin routes by design |
| 4 | Maintenance window | Not required (migration is additive, zero downtime) |
| 5 | Production DB backup | Taken pre-deploy; SHA-256 verified |
| 6 | Migration 036 on disposable copy | 12/12 assertions PASS; all 250 enquiries, 507 items, 353 confirmed intact |
| 7 | Onboarding rows for existing users | 0 rows — all 4 users start with pending tour invite |
| 8 | Correct Railway project | `web-production-b54cb.up.railway.app` verified |
| 9 | Deployed via GitHub main | `git push origin main` → auto-deploy triggered |
| 10 | Post-deploy verification (DB) | See table below |
| 11 | Registration disabled | `GET /register` → 302 → `/login` ✓; `ALLOW_REGISTRATION` unset ✓ |
| 12 | Email disabled | `SMTP_HOST` unset ✓ |
| 13 | Demo data absent | 0 demo customers ✓ |
| 14 | v2_live_date preserved | `2026-12-20` ✓ |

### Post-deploy DB verification

| Metric | Value |
|--------|-------|
| `max_migration` | **36** ✓ |
| `user_onboarding` table | Exists, **0 rows** ✓ |
| Viraj (admin=1) onboarding | unset — will see tour invite ✓ |
| Dhairya (admin=0) onboarding | unset — will see tour invite ✓ |
| Swapnil (admin=0) onboarding | unset — will see tour invite ✓ |
| Info (admin=0) onboarding | unset — will see tour invite ✓ |
| Enquiries / Items | 250 / 507 — unchanged ✓ |
| Confirmed items | 353 — unchanged ✓ |
| `v2_live_date` | `2026-12-20` ✓ |
| Demo customers | 0 ✓ |

### Production URL checks

| Endpoint | Expected | Actual |
|----------|----------|--------|
| `GET /login` | 200 | 200 ✓ |
| `GET /register` | Redirect to /login | 302 → /login ✓ |
| `GET /` | Redirect to /dashboard | 302 ✓ |
| Tooltip engine in HTML | Present in `<script>` | `tip-popup` class found ✓ |

### V2 development complete

All seven phases delivered and deployed to production:

1. Foundation and security
2. Master data and historical reconciliation
3. Enquiries, quotations and orders
4. Dashboard, sales intelligence, customer intelligence and feedback
5. Finance, Tally and commissions
6. Inventory and weekly reporting
7. **Final testing and deployment** — guided onboarding, contextual help tooltips, is_admin fix, 613 tests

The application is now in the **30-day business usage period**. No further development planned.
