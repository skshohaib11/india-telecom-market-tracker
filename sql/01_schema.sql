-- 01_schema.sql : star schema for the India Telecom Subscriber & Market Share Tracker
-- Portable DDL: runs on SQLite (dev) and PostgreSQL / SQL Server / Azure SQL (swap TEXT -> VARCHAR if needed).
-- Grain of the fact table: one row per (TRAI press release, segment, operator).
-- A month can be reported by more than one release (TRAI re-issues / corrects), so history is KEPT and the
-- "latest release wins" rule is applied in the view v_latest_facts, not by overwriting rows.

DROP TABLE IF EXISTS dq_annotation;
DROP TABLE IF EXISTS dq_log;
DROP TABLE IF EXISTS fact_market_total;
DROP TABLE IF EXISTS fact_operator_subscribers;
DROP TABLE IF EXISTS raw_pr_documents;
DROP TABLE IF EXISTS dim_segment;
DROP TABLE IF EXISTS operator_alias;
DROP TABLE IF EXISTS dim_operator;
DROP TABLE IF EXISTS dim_date;

CREATE TABLE dim_date (
    month_key      INTEGER PRIMARY KEY,      -- yyyymm, e.g. 202609
    month_end      TEXT    NOT NULL,         -- ISO date of last day of month
    year           INTEGER NOT NULL,
    month_num      INTEGER NOT NULL,
    month_name     TEXT    NOT NULL,
    quarter_cy     TEXT    NOT NULL,         -- calendar quarter, e.g. 2026-Q3
    fy             TEXT    NOT NULL,         -- Indian financial year (Apr-Mar), e.g. FY27
    fy_quarter     TEXT    NOT NULL,         -- Q1 = Apr-Jun
    prev_month_key INTEGER NOT NULL,         -- explicit keys avoid gaps / DATEADD problems
    prev_year_key  INTEGER NOT NULL
);

CREATE TABLE dim_operator (
    operator_key   INTEGER PRIMARY KEY,
    operator_group TEXT NOT NULL UNIQUE,     -- cleaned brand-level name: ONE row per operator
    ownership      TEXT NOT NULL             -- Private / Public
);

-- Every spelling TRAI (or OCR) printed, mapped to the operator: keeps the audit trail without duplicating operators.
CREATE TABLE operator_alias (
    operator_raw   TEXT PRIMARY KEY,
    operator_key   INTEGER NOT NULL REFERENCES dim_operator(operator_key)
);

CREATE TABLE dim_segment (
    segment_key    INTEGER PRIMARY KEY,
    segment_code   TEXT NOT NULL UNIQUE,     -- e.g. BB_WIRELESS
    segment_name   TEXT NOT NULL,
    heading_raw    TEXT                      -- table heading as printed (audit trail)
);

CREATE TABLE raw_pr_documents (
    doc_id        TEXT PRIMARY KEY,          -- e.g. 2026-140 (press release number / year)
    data_month    INTEGER NOT NULL,          -- yyyymm the release reports on
    release_date  TEXT,                      -- date TRAI published it
    source_url    TEXT,
    file_name     TEXT,
    sha256        TEXT,
    status        TEXT NOT NULL,             -- parsed / needs_ocr / no_tables
    ingested_at   TEXT NOT NULL
);

CREATE TABLE fact_operator_subscribers (
    doc_id         TEXT    NOT NULL REFERENCES raw_pr_documents(doc_id),
    month_key      INTEGER NOT NULL REFERENCES dim_date(month_key),
    segment_key    INTEGER NOT NULL REFERENCES dim_segment(segment_key),
    operator_key   INTEGER NOT NULL REFERENCES dim_operator(operator_key),
    rank_in_table  INTEGER,
    subscribers_mn REAL    NOT NULL,         -- millions
    PRIMARY KEY (doc_id, segment_key, operator_key)
);

CREATE TABLE fact_market_total (
    doc_id       TEXT    NOT NULL REFERENCES raw_pr_documents(doc_id),
    month_key    INTEGER NOT NULL REFERENCES dim_date(month_key),
    metric       TEXT    NOT NULL,           -- e.g. Broadband Subscribers
    wireless_mn  REAL,
    wireline_mn  REAL,
    total_mn     REAL,
    PRIMARY KEY (doc_id, metric)
);

CREATE TABLE dq_log (
    logged_at TEXT NOT NULL,
    doc_id    TEXT,
    severity  TEXT NOT NULL,                 -- INFO / WARN / ERROR
    message   TEXT NOT NULL
);

-- Human-written caveats that must travel with the numbers into Power BI.
CREATE TABLE dq_annotation (
    month_key      INTEGER,
    operator_group TEXT,
    segment_code   TEXT,
    kind           TEXT NOT NULL,           -- 'carry_forward' (known stale value), 'reviewed' (checked, not a data error), 'definition_break' (what is counted changed) or 'info'
    note           TEXT NOT NULL,
    source         TEXT
);

-- Known carry-forward: Jio and Airtel did not submit internet data for Dec-2024 to Apr-2025, so TRAI re-used their
-- Nov-2024 figures (identical values in the PDFs; TRAI footnote). Same again for Airtel in Dec-2025 (re-used Nov-2025).
INSERT INTO dq_annotation
SELECT m.k, o.n, s.c, 'carry_forward',
       'Not new data: TRAI re-used the last reported figure because the operator did not submit internet subscription data this month.',
       'TRAI Telecom Subscription Data footnotes, Dec-2024 to Apr-2025'
FROM (SELECT 202412 AS k UNION ALL SELECT 202501 UNION ALL SELECT 202502 UNION ALL SELECT 202503 UNION ALL SELECT 202504) m
CROSS JOIN (SELECT 'Reliance Jio' AS n UNION ALL SELECT 'Bharti Airtel') o
CROSS JOIN (SELECT 'BB_TOTAL' AS c UNION ALL SELECT 'BB_WIRED' UNION ALL SELECT 'BB_WIRELESS') s;

INSERT INTO dq_annotation
SELECT 202512, 'Bharti Airtel', s.c, 'carry_forward',
       'Not new data: Airtel did not submit December 2025 internet data, so TRAI used its November 2025 figures.',
       'TRAI Press Release 19/2026 footnote'
FROM (SELECT 'BB_TOTAL' AS c UNION ALL SELECT 'BB_WIRED' UNION ALL SELECT 'BB_WIRELESS') s;

INSERT INTO dq_annotation VALUES
 (202509, NULL, NULL, 'info',
  'Press Release 118/2025 was withdrawn for typographical errors and replaced by 120/2025. The later release overrides the earlier one.',
  'TRAI Press Release 120/2025'),
 (202511, NULL, NULL, 'info',
  'From this release TRAI computes tele-density using a different population projection base, so tele-density is not comparable with earlier months.',
  'TRAI Telecom Subscription Data, Nov-2025');

-- Reviewed: flagged by a dq check, then checked by hand. "Reviewed" means NOT a parsing or OCR error; it does not mean the cause is known.
INSERT INTO dq_annotation VALUES
 (202604, 'Vodafone Idea', 'BB_WIRELESS', 'reviewed',
  'Same 128.91 as March 2026. Neither the March nor April 2026 release carries a not-submitted or last-reported footnote, and the April top-five total row moved from 128.91 to 128.92, so this reads as a genuinely flat month.',
  'TRAI releases for Mar-2026 and Apr-2026'),
 (202411, 'Reliance Jio', 'BB_WIRED', 'reviewed',
  'Drop to 11.48 is what TRAI published: the Jan-2025 release repeats 11.48 as the Nov-2024 figure, and Jio total = wireless + wired in the Nov-2024 release.',
  'TRAI Telecom Subscription Data, Nov-2024 and Jan-2025'),
 (202407, 'BSNL', 'BB_TOTAL',    'reviewed', 'Large BSNL step-up. Reconciles with wired + wireless in the same release, so not a parsing error. Cause not established.', 'TRAI release for Jul-2024'),
 (202407, 'BSNL', 'BB_WIRELESS', 'reviewed', 'Large BSNL step-up. Reconciles with the total in the same release, so not a parsing error. Cause not established.', 'TRAI release for Jul-2024'),
 (202408, 'BSNL', 'BB_TOTAL',    'reviewed', 'Large BSNL step-up. Whole-number 32 in the wireless table reconciles with total 36.2 minus wired 4.2. Cause not established.', 'TRAI release for Aug-2024'),
 (202408, 'BSNL', 'BB_WIRELESS', 'reviewed', 'Large BSNL step-up. Value 32 (printed as a whole number) reconciles with the total. Cause not established.', 'TRAI release for Aug-2024'),
 (202408, 'Reliance Jio', 'BB_WIRED', 'reviewed', 'Just over the 5 percent threshold on a small base (about 13 Mn); reconciles with the total in the same release.', 'TRAI release for Aug-2024'),
 (202410, 'Bharti Airtel', 'BB_WIRED', 'reviewed', 'Just over the 5 percent threshold on a small base (about 9 Mn); reconciles with the total in the same release.', 'TRAI release for Oct-2024');

-- Definition break: from the Jan-2026 release TRAI also reports M2M cellular connections provider by provider. Airtel's wireless
-- broadband figure jumped by 44.7 Mn (304.21 -> 348.91) in one step, while the same release lists 40.03 Mn "Broadband M2M"
-- for Airtel. Treated as NOT comparable with earlier months until confirmed; Jio, Vodafone Idea and BSNL show no matching step.
INSERT INTO dq_annotation VALUES
 (202601, 'Bharti Airtel', 'BB_WIRELESS', 'definition_break',
  'Step of +44.7 Mn (Nov-2025 304.21 to Jan-2026 348.91; Dec-2025 was a repeat of Nov). TRAI Jan-2026 lists 40.03 Mn Broadband M2M for Airtel, so the series very probably now includes M2M broadband connections. Do not compare year-on-year across this month.',
  'TRAI Press Release 39/2026, provider-wise M2M table'),
 (202601, 'Bharti Airtel', 'BB_TOTAL', 'definition_break',
  'Same break as the wireless table (the total is wireless plus wired).',
  'TRAI Press Release 39/2026, provider-wise M2M table');
