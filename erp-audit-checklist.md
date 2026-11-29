# ERP & Billing Audit Checklist

Written for a cattle-feed manufacturing and trading operation. The order of sections is deliberate: data-accuracy defects are found before security ones, because an ERP that computes the wrong quantity is already losing money before anyone breaks in.

## 1. Data accuracy — the checks that find real money

These are the defects that survive for months because nothing crashes.

**Unit-of-measure drift.** Feed is bought in tonnes, sold in 50 kg bags, formulated in kg. Every conversion point is a place where a rounding error compounds. Check: does the same physical quantity round identically in purchase, stock, and invoice paths? Pull one real transaction and trace the number end to end.

**Rounding on line items vs. on totals.** If the invoice rounds each line then sums, it will disagree with sum-then-round by a few paise per invoice — which becomes a visible reconciliation gap at month end. Find which one the code does, and whether the accounting export assumes the other.

**Bag/loose split.** Physical stock rarely matches system stock when part-bags exist. Is there a field for loose quantity, or does the system force integers and lose the remainder?

**Batch and expiry.** Feed has a shelf life. Does the system track batch on inward and consume it FIFO/FEFO on outward, or does it just decrement a total? If the latter, expired stock is invisible and shrinkage is unexplained.

**GST / tax computation.** Rate changes, inclusive vs. exclusive, and rounding at the invoice level. Test with a rate change mid-period — the classic failure is applying the current rate to historical documents.

**Negative stock.** Deliberately oversell one item. If the system allows negative stock silently, stock valuation is wrong and nobody notices until physical count.

**Reversal / credit note.** Cancel an invoice. Does stock return, does the ledger reverse, and does the original document stay auditable? Half-reversals are common and corrupt margin reports.

## 2. Functional correctness

- Every list view: does pagination change the total shown?
- Every form: what happens on double-submit (slow network, double click)?
- Every delete: soft or hard, and does it cascade to dependent records?
- Reports: pick one date range, compute the total by hand from raw rows, compare against the report.
- Permissions: log in as each role and attempt the action that role should not have.

## 3. Security — ordered by what actually gets exploited

**Authorization, not authentication.** The most common ERP hole is not a weak password, it is an endpoint that checks *logged in* but not *allowed*. Test: with a low-privilege session, call the edit/delete endpoint of a high-privilege record directly.

**IDOR on document IDs.** Increment an invoice ID in the URL. If another customer's invoice renders, that is a data breach, not a bug.

**SQL injection on search fields.** ERP search boxes are the usual entry point because they are built with string concatenation.

**File upload.** Product images and import CSVs. Check extension handling, storage location, and whether an uploaded file can be served back with an executable content type.

**Session handling.** Logout invalidates server-side or only clears the cookie? Token expiry?

**Backup exposure.** Is there a `/backup` or `/dump` path, and is it authenticated?

## 4. Reliability

- What happens when the DB is briefly unavailable — does the UI show a stack trace?
- Are long reports blocking the request thread?
- Is there any logging of who changed what? (Without it, every future dispute is unanswerable.)

## 5. What I would deliver

1. **Findings table** — one row per defect: severity, where, reproduction steps, business impact, suggested fix.
2. **Data-integrity queries** — SQL you can run yourself to find rows already corrupted (mismatched totals, orphaned lines, negative stock).
3. **Fixes** — the critical and high items implemented, each with a before/after test.
4. **A short regression list** — the ten things to re-check after any future change.

Severity is assigned by business impact, not by how clever the bug is. A rounding error on 200 invoices a day outranks an XSS on an admin-only page.
