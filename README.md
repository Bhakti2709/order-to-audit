<div align="center">

<img src="docs/screenshots/dashboard.png" width="100%" alt="Order-to-Audit owner dashboard: orders today, awaiting approval, outstanding dues, cost per packet, variance alerts and stock levels">

<img src="https://img.shields.io/badge/Python-stdlib_only-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python"> <img src="https://img.shields.io/badge/SQLite-transactions-003B57?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite"> <img src="https://img.shields.io/badge/money-Decimal,_never_float-0f766e?style=for-the-badge" alt="Decimal"> <a href="https://order-to-audit-72dc.onrender.com/"><img src="https://img.shields.io/badge/Live_demo-Render-46E3B7?style=for-the-badge&logo=render&logoColor=white" alt="Live demo"></a>

**[Live demo](https://order-to-audit-72dc.onrender.com/)** · **[Run it locally](#run-it-locally)** · **[Design](#design-note)** · **[Benchmark](#benchmark-results-all-pass-in-test)** · **[Known gaps](#known-gaps--assumptions)**

</div>

# Order-to-Audit: small food factory prototype

A snack factory takes an order, makes the murukku, ships it and sends a GST invoice. At the end of the month the owner asks three questions: *what did one packet really cost, why did we use more oil than planned, and who still owes us money?* Order-to-Audit answers them from one ledger, with every step written to an audit log.

```mermaid
flowchart LR
    O["Salesman<br/>order"] --> A{"Admin<br/>stock check"}
    A -- short --> E["Edit / reject"]
    A -- ok --> I["GST invoice<br/>INV/FY/seq"] --> D["Dispatch<br/>stock OUT"]
    P["Purchase<br/>stock IN"] --> L[("Ledger<br/>signed qty")]
    R["Production run<br/>BOM vs actual"] --> L
    D --> L
    L --> C["Cost per packet<br/>weighted average"]
    R --> V["Variance > 3%<br/>flag"]
    I --> Pay["Payments<br/>outstanding"]
```

| Orders by status | Cost per packet report |
| --- | --- |
| <img src="docs/screenshots/orders.png" alt="Orders page showing submitted, invoiced and dispatched orders with invoice PDFs"> | <img src="docs/screenshots/cost-per-packet.png" alt="Cost per packet report: material 4055, labour 1200, power 600, 188 good packets, Rs 31.14 per packet"> |

<sub>Screenshots from a local run with the seeded demo data and the benchmark scenario below (one production run, three orders, two invoices, one payment).</sub>

## Run it locally

```bash
python app.py            # opens http://localhost:8000
python test_benchmark.py # replays the benchmark and checks every number
```

**Live demo:** https://order-to-audit-72dc.onrender.com/ (the free host sleeps when idle, so the first load can take about a minute).
Test logins (password `pass123`): `sales_a`, `sales_b` (salesman), `admin`, `prod` (production), `acct` (accountant), `owner`.

## Stack and why
Python stdlib + SQLite + one HTML file (mobile-first PWA-style page). One command, zero dependencies, reviewable in one sitting. SQLite gives a real relational DB with transactions.

## Design note
- **Stock** is never overwritten: `ledger(item, signed qty, rate, ref, note)` is the only source; balance = SUM(qty). Every row's `ref` is its source (OPENING, PURCHASE, RUN-n, invoice no, credit note no).
- **BOM**: `bom(product, item, qty per batch)`, `items.yield` = packets per batch. A run (batches n) plans n x BOM, records actual issues, and posts raw/pack OUT and finished goods IN in one transaction. Pouches consumed = good + damaged.
- **Variance**: (actual - planned)/planned, flagged when |var| > 3% (`TOL`), for yield and each material.
- **Costing**: raw/pack valued at **weighted-average** rate (recomputed on each purchase; smooth, simple to audit). Run cost = materials + labour + power (overheads charged fully to that run's product; with one product per run, no apportioning is needed). Cost/packet = total / good packets.
- **Money/qty**: `Decimal`, stored as text; never floats. GST: CGST+SGST if customer state = Tamil Nadu, else IGST. Invoice numbers `INV/<FY>/<seq>`.
- **Audit**: `audit` table logs user, time, action, payload. Posted invoices are never deleted; "Credit note" marks cancelled, issues `CN/..`, and returns stock if dispatched.
- Roles enforced server-side per route.

## Benchmark results (all pass in test)
Flour 120 kg; oil 19.5 L; pouches 306; cartons 21; FG 238 then 88; yield -6.00% FLAG; oil +5.00% FLAG; invoice 7500 + 187.50 + 187.50 = 7875.00; outstanding 3875.00; B shortage 32 (approve blocked, admin edits/rejects; IGST shown when invoiced).
**Cost per packet**: material 1725 (flour at WAC 43.125 x 40) + 1470 + 240 + 485 + 135 = 4055, + 1800 overhead = 5855 / 188 = **Rs 31.14**, margin Rs 18.86. (Flour is valued at WAC 43.125, not 45 or 42, by design.) Cartons show -10% variance (9 used vs 10 standard), also flagged.

## Built vs tiers
Must-haves: done. Should: purchases, payments/outstanding, cost/packet, GST summary, variance flags, owner dashboard: done. Stretch: offline order queue (localStorage, auto-sync on reconnect).

## Known gaps / assumptions
No supplier master (purchases are ledger rows); no ageing buckets; no stock reservation for approved-not-dispatched orders; invoice PDF is a plain-text layout; reports export CSV (opens in Excel), PDF reports via browser print; no batch/expiry, partial dispatch, returns, or Tally export; sessions in memory; demo-grade auth (SHA-256, no salt); offline queue has no de-duplication; HSN 2106 and GSTIN values are dummies.
