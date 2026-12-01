-- 04_swot_evidence.sql : evidence for the INTERNAL half of a SWOT (Strengths / Weaknesses) from the tracker's data.
-- Opportunities and Threats are about the external environment: the view only supplies context for them
-- (segment concentration, what the leader is doing). Those points need outside sources - see docs/swot_template.md.
--
-- The view returns one row per operator for the latest month loaded in each segment.
-- The signals are prompts for the analyst, not conclusions. Check `yoy_available` first: with no year-ago month
-- loaded, the signals rest on one month of movement and are weak evidence.
-- String concatenation uses || (SQLite / PostgreSQL). On SQL Server replace with CONCAT().

DROP VIEW IF EXISTS v_swot_evidence;
CREATE VIEW v_swot_evidence AS
WITH latest AS (
    SELECT segment_code, MAX(month_key) AS month_key
    FROM v_operator_monthly
    GROUP BY segment_code
),
cur AS (
    SELECT m.*, dd.prev_year_key
    FROM v_operator_monthly m
    JOIN latest l  ON l.segment_code = m.segment_code AND l.month_key = m.month_key
    JOIN dim_date dd ON dd.month_key = m.month_key
),
joined AS (
    SELECT c.*,
           p.subscribers_mn                                       AS py_subscribers_mn,
           c.share_of_reported_pct - p.share_of_reported_pct      AS share_change_yoy_pp,
           RANK() OVER (PARTITION BY c.segment_code ORDER BY c.subscribers_mn DESC) AS share_rank
    FROM cur c
    LEFT JOIN v_operator_monthly p
           ON p.month_key = c.prev_year_key
          AND p.segment_code = c.segment_code
          AND p.operator_group = c.operator_group
),
scored AS (
    SELECT j.*,
           -- segment growth over operators that exist in both periods, so a new entrant doesn't distort it
           100.0 * (SUM(CASE WHEN j.py_subscribers_mn IS NOT NULL THEN j.subscribers_mn END) OVER (PARTITION BY j.segment_code)
                    / NULLIF(SUM(j.py_subscribers_mn) OVER (PARTITION BY j.segment_code), 0) - 1) AS segment_growth_yoy_pct,
           MAX(CASE WHEN j.share_rank = 1 THEN j.share_change_mom_pp END) OVER (PARTITION BY j.segment_code) AS leader_share_change_mom_pp
    FROM joined j
)
SELECT s.month_end,
       s.segment_code,
       s.segment_name,
       s.operator_group,
       s.ownership,
       s.subscribers_mn,
       s.share_of_reported_pct,
       s.share_rank,
       s.net_add_mom_mn,
       s.growth_mom_pct,
       s.share_change_mom_pp,
       s.growth_yoy_pct,
       s.segment_growth_yoy_pct,
       s.share_change_yoy_pp,
       CASE WHEN s.growth_yoy_pct IS NULL OR s.yoy_comparable = 0 THEN 0 ELSE 1 END AS yoy_available,
       c.hhi                                                                       AS segment_hhi,
       s.leader_share_change_mom_pp,
       -- Strength prompts
       TRIM(
         CASE WHEN s.share_rank <= 2 THEN 'Top-2 by subscribers; ' ELSE '' END ||
         CASE WHEN s.growth_yoy_pct > s.segment_growth_yoy_pct THEN 'Growing faster than the segment (YoY); ' ELSE '' END ||
         CASE WHEN s.share_change_yoy_pp > 0 THEN 'Gaining share (YoY); ' ELSE '' END ||
         CASE WHEN s.share_change_mom_pp > 0 THEN 'Gaining share (MoM); ' ELSE '' END
       )                                                                           AS strength_signals,
       -- Weakness prompts
       TRIM(
         CASE WHEN s.share_rank >= 4 THEN 'Ranked 4th or lower; ' ELSE '' END ||
         CASE WHEN s.growth_yoy_pct < s.segment_growth_yoy_pct THEN 'Growing slower than the segment (YoY); ' ELSE '' END ||
         CASE WHEN s.share_change_yoy_pp < 0 THEN 'Losing share (YoY); ' ELSE '' END ||
         CASE WHEN s.share_change_mom_pp < 0 THEN 'Losing share (MoM); ' ELSE '' END
       )                                                                           AS weakness_signals
FROM scored s
JOIN v_market_concentration c
  ON c.month_key = s.month_key AND c.segment_code = s.segment_code;
