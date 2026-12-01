# India Telecom Subscriber & Market Share Tracker

An automated pipeline and Power BI report that turns TRAI's monthly telecom subscription press releases into a decision-ready view of who is winning India's wireless-broadband market, how fast, and how concentrated the market is.

**Stack:** Python (extraction, validation, automation) · SQL (star schema, window-function analytics, data-quality checks) · Power BI (DAX model, report)

> Status: the pipeline has been run on 30 real TRAI monthly releases (May 2024 to Sep 2026), passes its data-quality checks, and feeds a five-page Power BI report (executive overview, share trends, operator battleground, market structure, methodology). Remaining placeholders are your own timing figures (see "Before you publish this").

---

## Report preview

Full report: [`docs/report.pdf`](docs/report.pdf). The Power BI file is in `powerbi/`.

| | |
|---|---|
| ![Executive overview](docs/page1_overview.png) | ![Share trends](docs/page2_share_trends.png) |
| ![Operator battleground](docs/page3_battleground.png) | ![Market structure](docs/page4_structure.png) |
| ![Methodology and data quality](docs/page5_methodology.png) | |

---

## 1. The business problem

Telecom and enterprise-connectivity vendors, investors and consultants need to know **which operators are gaining or losing ground and whether the market is consolidating**. TRAI publishes this every month, but only as PDF press releases: a research team re-keys the numbers by hand, versions get re-issued with corrections, and definitions change quietly. That is slow, error-prone and hard to audit.

**Stakeholder (hypothetical):** a consulting analyst or principal consultant maintaining a quarterly India telecom market tracker.

**Decisions this supports:** which operator to benchmark or partner with, where competitive pressure is rising, and when a market-share story is strong enough to put in front of a client.

## 2. Questions the tracker answers

1. Who added the most subscribers last month, and who is growing fastest in percentage terms?
2. Whose share is rising or falling, in percentage points, month on month and year on year?
3. Is the market concentrating (HHI) or fragmenting?
4. How much of the market do public-sector operators hold, and is it moving?
5. How trustworthy is each number, and what changed in how TRAI measures it?

**Strategic framing:** `sql/04_swot_evidence.sql` supplies evidence for the internal half (Strengths/Weaknesses) of a SWOT for any operator, and `docs/swot_template.md` shows how to turn it into evidence-backed bullets. Opportunities and Threats need outside sources. PESTLE is deliberately left for a later version.

## 3. KPIs and definitions

| KPI | Definition |
|---|---|
| Subscribers (Mn) | Operator subscriber base as printed by TRAI for the segment and month |
| Net adds MoM | This month minus previous month, joined by explicit month key (not by row position) |
| Share % | Operator's subscribers divided by the sum of operators TRAI reports in that table (TRAI prints a top-five table, so this is *share of reported operators*, not of the whole market) |
| Share change (pp) | Share this month minus share last month |
| HHI | Sum of squared shares (0-10,000); higher = more concentrated |

## 4. Architecture

```
sources.csv ─► fetch (requests) ─► data/raw/*.pdf
                                      │
                         parse (pdfplumber + regex rules)
                                      │
              ┌───────────────────────┴──────────────────────┐
      raw_pr_documents (audit)                      dq_log / dq_annotation
              │
   fact_operator_subscribers ── dim_date / dim_operator / dim_segment      (sql/01_schema.sql)
              │
   v_latest_facts ► v_operator_monthly ► v_market_concentration            (sql/02_views.sql)
              │
        dq checks (sql/03_dq_checks.sql)  ── fail ► stop, keep last good month
              │
      Power BI model + report  (powerbi/measures.dax, powerbi/report_spec.md)
```

Design choices worth defending:
- **History is never overwritten.** TRAI re-issues releases (Press Release 118/2025 was withdrawn and replaced by 120/2025 for typographical errors). Every release is stored; `v_latest_facts` keeps the newest per month/segment/operator.
- **Unknown tables are never guessed.** A table heading the rules can't classify is loaded as `UNMAPPED_n` and fails the DQ check instead of silently polluting a segment.
- **Reconciliation.** Operator rows are compared with TRAI's own segment total (within 1%).
- **Prior-period joins use explicit keys**, because the source list has gaps and month-end dates have uneven lengths.

## 5. Data source

TRAI "Telecom Subscription Data" monthly press releases: https://www.trai.gov.in/notifications/press-release (also under Release & Publication > Reports > Telecom Subscriptions). Published about four weeks after month-end, based on data submitted by the telecom service providers. `sources.csv` lists the release PDFs found while building this; add new ones each month (`discover` helps).

Known source quirks (documented in `sql/01_schema.sql` as `dq_annotation`, shown on the report's Methodology page):
- Releases can be withdrawn and re-issued (118/2025 -> 120/2025).
- The May 2025 broadband report used Nov-2024 internet data for Reliance Jio and Bharti Airtel because they had not submitted the prescribed format for Dec-2024 to Apr-2025 (Press Release 51/2025).
- From the Nov-2025 release TRAI computes tele-density on a different population projection base, so tele-density isn't comparable with earlier months.
- Later 2026 releases label broadband figures "including M2M"; **earlier months do not use the same definition.** Airtel's wireless broadband series jumps by about 44.7 Mn between Nov 2025 and Jan 2026 (Dec 2025 repeats Nov), and the Jan 2026 release lists 40.03 Mn of Broadband M2M for Airtel, so the series very probably now includes M2M connections. It is recorded as a `definition_break` in `dq_annotation`, and year-on-year growth for that series is blanked until it is comparable again (Jan 2027). The raw Airtel YoY (about +25%) should not be quoted as organic growth.
- Some PDFs carry an OCR'd text layer with misreads. In the Oct-2025 release the text layer shows Reliance Jio broadband (wired + wireless) as 908.34, but wireless 494.93 + wired 13.41 = 508.34 - a misread digit, confirmed against the PDF. The `total_equals_wired_plus_wireless` check catches this, and `corrections.csv` records any manual fix with a reason, applied and logged at ingest.
- PDFs with no text layer are marked `needs_ocr` rather than loading nothing silently.

## 6. How to run

```bash
pip install pdfplumber requests pandas reportlab        # reportlab only for the tests
python pipeline/trai_pipeline.py init-db
python pipeline/trai_pipeline.py fetch                  # downloads PDFs listed in sources.csv
python pipeline/trai_pipeline.py parse data/raw/<one file>.pdf   # FIRST: eyeball what the parser sees
python pipeline/trai_pipeline.py ingest
python pipeline/trai_pipeline.py dq                     # exit code 1 if any check fails
python pipeline/trai_pipeline.py export-csv             # Power BI: Get Data > Folder/CSV, or load the DB
python tests/test_pipeline.py                           # synthetic end-to-end test
```

For a cloud database (Azure SQL / PostgreSQL) run the files in `sql/` there and load with pandas `to_sql`; the DDL is deliberately portable.

## 7. What is and isn't verified

| Item | State |
|---|---|
| Schema, views, DQ checks, loader, tests | Run and passing on SQLite with synthetic PDFs (figures taken from TRAI PR 125/2026 and 140/2026) |
| Parser on **real** TRAI PDFs | Run on 30 months (May 2024 to Sep 2026). Whole-number rows and footnote markers on total rows needed regex fixes; Dec 2025 (scanned PDF) was typed by hand into `manual_releases.csv` |
| `fetch` / `discover` | `fetch` downloads the PDFs listed in `sources.csv`; `discover` helps find new links on TRAI's site and may need updating if the site layout changes |
| DAX measures | Built in Power BI Desktop and checked against the database for the latest month (Sep 2026) |
| Output of the real run | 30 months loaded and reconciled (operator rows sum to TRAI totals; wired + wireless = total). Three large month-on-month moves remain unexplained in the source and are shown as published: BSNL Jan 2026 (total -10.3%, wireless -11.9%), BSNL wireless Mar 2026 (-5.8%), Jio wired Aug 2025 (-10.5%) |

## 8. First-look findings to reproduce (wireless broadband, top five, Aug -> Sep 2026)

From TRAI Press Releases 125/2026 and 140/2026: Reliance Jio 523.22 -> 526.25 Mn (+3.03), Bharti Airtel 374.96 -> 377.31 (+2.35), Vodafone Idea 130.87 -> 130.99 (+0.12), BSNL 23.26 -> 23.96 (+0.70). In percentage terms BSNL grew fastest (~3.0%) off a small base while Vodafone Idea was almost flat (~0.1%). Reproduced from the database (`snapshot` command, Sep 2026):

1. **Two operators hold about 85% of wireless broadband.** Jio 49.7% and Airtel 35.6% of the top-five total, with Vodafone Idea 12.4% and BSNL 2.3%. HHI is about 3,900, well above the 2,500 level traditionally read as highly concentrated. *So what:* a new entrant or a partner choice is effectively a choice between two networks.
2. **Jio and Airtel also took most of the month's net adds.** Of about 6.2 Mn added in the month, Jio added 3.03 Mn and Airtel 2.35 Mn, so Vodafone Idea (+0.12 Mn) is not closing the gap. *So what:* share is hardening, not converging.
3. **BSNL is a wired player more than a wireless one.** It has 13.1% of wired broadband but only 2.3% of wireless. *So what:* any BSNL story depends on which segment is being discussed, and its wireless figures have unexplained drops (Jan and Mar 2026).

Caveat: the YoY columns for Airtel (about +25%) and BSNL (about -21%) in wireless are not like-for-like because of the Jan 2026 definition break, so they are not used as findings.

## 9. Limitations

- Top-five tables only: share of reported operators, not of the entire market.
- National level. Circle (licensed service area) analysis is the natural next step.
- Monthly cadence with a four-week lag: scheduled, not real-time.
- Operator data is self-reported by the providers to TRAI.

## 10. Roadmap

Circle-level shares; mobile (wireless subscriber) segment and MNP trends; ARPU and revenue from TRAI's quarterly performance indicators; a simple projection page; OCR fallback; move to a cloud database with scheduled refresh.

## 11. Results and run time

- A full rebuild of all 30 months from the PDFs (`init-db`, `ingest`, `dq`, `export-csv`) takes about 5 minutes (307 seconds measured on a laptop), roughly 10 seconds per release.
- `dq` runs 11 checks. Ten pass. The remaining one, large month-on-month moves, flags the three open items listed in section 7 on purpose, so they stay visible instead of being explained away.
