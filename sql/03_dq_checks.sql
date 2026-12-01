-- 03_dq_checks.sql : every check returns the OFFENDING rows; zero rows = pass.
-- Run with:  python pipeline/trai_pipeline.py dq

-- check: unmapped_segments (table headings the parser could not classify - update SEGMENT_RULES)
SELECT DISTINCT s.segment_code, s.heading_raw
FROM dim_segment s
WHERE s.segment_code LIKE 'UNMAPPED%';

-- check: documents_not_parsed (scanned PDFs need OCR, or layout changed)
SELECT doc_id, data_month, status FROM raw_pr_documents WHERE status NOT IN ('parsed', 'manual');

-- check: top_five_vs_market_total (operator rows should add up to TRAI's own segment total within 1%)
SELECT l.month_key, s.segment_code,
       ROUND(SUM(l.subscribers_mn), 2) AS operators_sum_mn,
       ROUND(t.wireless_mn, 2)         AS trai_total_mn
FROM v_latest_facts l
JOIN dim_segment s ON s.segment_key = l.segment_key
JOIN fact_market_total t ON t.doc_id = l.doc_id
     AND t.metric IN ('Broadband Subscribers', 'Broadband Subscribers with M2M')
WHERE s.segment_code = 'BB_WIRELESS'
GROUP BY l.month_key, s.segment_code, t.wireless_mn
HAVING ABS(SUM(l.subscribers_mn) - t.wireless_mn) > 0.01 * t.wireless_mn;

-- check: gaps_in_month_sequence (months with no data between first and last loaded month)
SELECT d.month_key
FROM dim_date d
WHERE d.month_key BETWEEN (SELECT MIN(month_key) FROM fact_operator_subscribers)
                      AND (SELECT MAX(month_key) FROM fact_operator_subscribers)
  AND d.month_key NOT IN (SELECT DISTINCT month_key FROM fact_operator_subscribers);

-- check: month_mismatch (month in the PDF text differs from the month we expected)
SELECT doc_id, message FROM dq_log WHERE severity = 'ERROR' AND message LIKE 'month mismatch%';

-- check: negative_or_zero_values
SELECT doc_id, operator_key, segment_key, subscribers_mn
FROM fact_operator_subscribers WHERE subscribers_mn <= 0;

-- check: total_equals_wired_plus_wireless (per operator: broadband total must equal wireless + wired, within rounding)
-- Catches text-layer / OCR errors, e.g. a digit misread in a scanned release.
SELECT t.month_key, o.operator_group,
       t.subscribers_mn                    AS total_mn,
       COALESCE(w.subscribers_mn, 0)       AS wireless_mn,
       COALESCE(d.subscribers_mn, 0)       AS wired_mn
FROM v_latest_facts t
JOIN dim_segment st ON st.segment_key = t.segment_key AND st.segment_code = 'BB_TOTAL'
JOIN dim_operator o ON o.operator_key = t.operator_key
LEFT JOIN v_latest_facts w ON w.month_key = t.month_key AND w.operator_key = t.operator_key
       AND w.segment_key = (SELECT segment_key FROM dim_segment WHERE segment_code = 'BB_WIRELESS')
LEFT JOIN v_latest_facts d ON d.month_key = t.month_key AND d.operator_key = t.operator_key
       AND d.segment_key = (SELECT segment_key FROM dim_segment WHERE segment_code = 'BB_WIRED')
WHERE ABS(t.subscribers_mn - COALESCE(w.subscribers_mn, 0) - COALESCE(d.subscribers_mn, 0)) > 0.05;

-- check: broadband_total_row_missing (a release with no "Broadband Subscribers" total row means the reconciliation above silently covers nothing)
SELECT doc_id, data_month
FROM raw_pr_documents
WHERE status = 'parsed'
  AND doc_id NOT IN (SELECT doc_id FROM fact_market_total WHERE metric LIKE 'Broadband Subscribers%');

-- check: unchanged_vs_previous_month (a large operator with exactly the same figure as last month: probably carried forward, e.g. TRAI re-used Nov-2024 Jio/Airtel data)
SELECT v.month_key, v.segment_code, v.operator_group, ROUND(v.subscribers_mn, 2) AS subs_mn
FROM v_operator_monthly v
WHERE possible_carry_forward = 1
  AND NOT EXISTS (SELECT 1 FROM dq_annotation a            -- already documented as a TRAI carry-forward: not a surprise
                  WHERE a.kind IN ('carry_forward', 'reviewed') AND a.month_key = v.month_key
                    AND a.operator_group = v.operator_group AND a.segment_code = v.segment_code);

-- check: implausible_month_on_month_jump (>5% in a month for an operator above 5 Mn: a definition change, a restatement or a parsing error)
SELECT v.month_key, v.segment_code, v.operator_group, ROUND(v.subscribers_mn, 2) AS subs_mn, ROUND(v.growth_mom_pct, 1) AS mom_pct
FROM v_operator_monthly v
JOIN dim_date dd ON dd.month_key = v.month_key
WHERE v.subscribers_mn > 5 AND ABS(v.growth_mom_pct) > 5
  AND NOT EXISTS (SELECT 1 FROM dq_annotation a            -- last month was a stale carried-forward value, so a jump now is expected
                  WHERE a.kind = 'carry_forward' AND a.month_key = dd.prev_month_key
                    AND a.operator_group = v.operator_group AND a.segment_code = v.segment_code)
  AND NOT EXISTS (SELECT 1 FROM dq_annotation a            -- already reviewed by hand
                  WHERE a.kind IN ('reviewed', 'definition_break') AND a.month_key = v.month_key
                    AND a.operator_group = v.operator_group AND a.segment_code = v.segment_code);

-- check: operator_missing_from_total (an operator above 5 Mn in the wired or wireless table has no row in the same month's total table: a dropped row)
SELECT f.month_key, s.segment_code, o.operator_group, ROUND(f.subscribers_mn, 2) AS subs_mn
FROM v_latest_facts f
JOIN dim_segment s  ON s.segment_key  = f.segment_key AND s.segment_code IN ('BB_WIRED', 'BB_WIRELESS')
JOIN dim_operator o ON o.operator_key = f.operator_key
WHERE f.subscribers_mn > 5
  AND NOT EXISTS (SELECT 1 FROM v_latest_facts t
                  JOIN dim_segment st ON st.segment_key = t.segment_key AND st.segment_code = 'BB_TOTAL'
                  WHERE t.month_key = f.month_key AND t.operator_key = f.operator_key);
