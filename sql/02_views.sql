-- 02_views.sql : analytics layer. Power BI should import THESE views, not the raw tables.
-- Needs window functions (SQLite >= 3.25, PostgreSQL, SQL Server, Azure SQL).

DROP VIEW IF EXISTS v_market_concentration;
DROP VIEW IF EXISTS v_operator_monthly;
DROP VIEW IF EXISTS v_latest_facts;

-- 1) Keep only the newest release for each month/segment/operator.
--    This is how corrected or re-issued TRAI releases supersede older ones without deleting history.
CREATE VIEW v_latest_facts AS
SELECT doc_id, month_key, segment_key, operator_key, rank_in_table, subscribers_mn, release_date
FROM (
    SELECT f.doc_id, f.month_key, f.segment_key, f.operator_key, f.rank_in_table, f.subscribers_mn,
           d.release_date,
           ROW_NUMBER() OVER (
               PARTITION BY f.month_key, f.segment_key, f.operator_key
               ORDER BY COALESCE(d.release_date, '1900-01-01') DESC, f.doc_id DESC
           ) AS rn
    FROM fact_operator_subscribers f
    JOIN raw_pr_documents d ON d.doc_id = f.doc_id
) t
WHERE rn = 1;

-- 2) Operator x segment x month with share, month-on-month and year-on-year movement.
--    Previous periods are joined by explicit key (dim_date.prev_month_key / prev_year_key),
--    so missing months in the source list do not silently produce wrong comparisons.
--    NOTE: share is "share of the reported operators" (TRAI prints the top five per table).
CREATE VIEW v_operator_monthly AS
WITH cur AS (
    SELECT l.month_key, l.segment_key, l.operator_key, l.subscribers_mn,
           SUM(l.subscribers_mn) OVER (PARTITION BY l.month_key, l.segment_key) AS reported_total_mn
    FROM v_latest_facts l
)
SELECT dd.month_end,
       dd.month_key,
       dd.fy,
       dd.fy_quarter,
       s.segment_code,
       s.segment_name,
       o.operator_group,
       o.ownership,
       c.subscribers_mn,
       c.reported_total_mn,
       100.0 * c.subscribers_mn / NULLIF(c.reported_total_mn, 0)                       AS share_of_reported_pct,
       c.subscribers_mn - pm.subscribers_mn                                            AS net_add_mom_mn,
       100.0 * (c.subscribers_mn / NULLIF(pm.subscribers_mn, 0) - 1)                   AS growth_mom_pct,
       c.subscribers_mn - py.subscribers_mn                                            AS net_add_yoy_mn,
       100.0 * (c.subscribers_mn / NULLIF(py.subscribers_mn, 0) - 1)                   AS growth_yoy_pct,
       100.0 * c.subscribers_mn / NULLIF(c.reported_total_mn, 0)
         - 100.0 * pm.subscribers_mn / NULLIF(pm.reported_total_mn, 0)                 AS share_change_mom_pp,
       -- identical to last month for a large operator: almost certainly a carried-forward value, not new data
       CASE WHEN ABS(c.subscribers_mn - pm.subscribers_mn) < 0.005 AND c.subscribers_mn > 5 THEN 1 ELSE 0 END AS possible_carry_forward,
       -- this operator's own series changes definition in this month (see dq_annotation, kind = definition_break)
       CASE WHEN EXISTS (SELECT 1 FROM dq_annotation a
                         WHERE a.kind = 'definition_break' AND a.segment_code = s.segment_code
                           AND a.operator_group = o.operator_group AND a.month_key = c.month_key)
            THEN 1 ELSE 0 END AS definition_break,
       -- 0 when ANY operator in this segment has a definition break after the year-ago month: year-on-year growth and
       -- share change then compare different things (a step in one operator also moves every operator's share)
       CASE WHEN EXISTS (SELECT 1 FROM dq_annotation a
                         WHERE a.kind = 'definition_break' AND a.segment_code = s.segment_code
                           AND a.month_key > dd.prev_year_key AND a.month_key <= c.month_key)
            THEN 0 ELSE 1 END AS yoy_comparable,
       CASE WHEN EXISTS (SELECT 1 FROM dq_annotation a
                         WHERE a.kind = 'definition_break' AND a.segment_code = s.segment_code
                           AND a.month_key = c.month_key)
            THEN 0 ELSE 1 END AS mom_comparable
FROM cur c
JOIN dim_date     dd ON dd.month_key   = c.month_key
JOIN dim_segment  s  ON s.segment_key  = c.segment_key
JOIN dim_operator o  ON o.operator_key = c.operator_key
LEFT JOIN cur pm ON pm.operator_key = c.operator_key AND pm.segment_key = c.segment_key
                AND pm.month_key = dd.prev_month_key
LEFT JOIN cur py ON py.operator_key = c.operator_key AND py.segment_key = c.segment_key
                AND py.month_key = dd.prev_year_key;

-- 3) Market concentration (Herfindahl-Hirschman Index, 0-10,000) per segment and month.
CREATE VIEW v_market_concentration AS
SELECT month_end, month_key, segment_code, segment_name,
       SUM(share_of_reported_pct * share_of_reported_pct) AS hhi,
       MAX(share_of_reported_pct)                          AS leader_share_pct,
       COUNT(*)                                            AS operators_reported
FROM v_operator_monthly
GROUP BY month_end, month_key, segment_code, segment_name;
