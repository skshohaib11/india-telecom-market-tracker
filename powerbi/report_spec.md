# Power BI report specification

A report is an answer to a client question, not a collection of charts. Every page below states the question it answers.

**Global rules:** a Segment slicer synced across all pages (default = Wireless broadband); a "Data as of <Latest Month Label>" text box on every page; consistent operator colours (Jio, Airtel, Vi, BSNL, Others) and the same number format everywhere (millions, 2 decimals; share to 1 decimal); every chart titled with its takeaway, not its contents.

| Page | Question it answers | Visuals |
|---|---|---|
| 1. Market snapshot | Where does the market stand this month and who is winning? | KPI cards (total reported subscribers, leader share, HHI, latest MoM net adds); 100% stacked column of share over time; dynamic headline text from `Headline (dynamic text)` |
| 2. Operator battleground | Who is gaining or losing share, and how fast? | Net adds by operator (clustered bars, latest month); share-change (pp) bar with diverging colours; line of YoY growth by operator; table with conditional formatting |
| 3. Market structure | Is the market consolidating? Where does the public sector stand? | HHI line over time; leader-share line; Private vs Public share area chart; annotation on Vodafone Idea vs BSNL trajectory |
| 4. Scenario / outlook (stretch) | If the last 6 months' trend continues, where will shares be in 12 months? | Simple linear projection from Python (`statsmodels` or numpy polyfit) loaded as a separate table; clearly labelled "illustrative, not a forecast" |
| 5. Methodology & data quality | Can I trust these numbers and what are the limits? | Source list; the `dq_annotation` table; definitions (what "wireless broadband" includes); refresh log; known limitations |
| 6. Strategic context (SWOT) | What do the numbers mean for one operator, from a named client's point of view? | Operator slicer; 2x2 SWOT grid as text boxes holding your written bullets (each with metric, month, source); beside it, the supporting visuals: share trend, `v_swot_evidence` signals table, HHI card. Write the bullets yourself using `docs/swot_template.md`; do not auto-generate them from the signals |

## Refresh design (be honest in the interview)

TRAI publishes monthly, roughly four weeks after month-end, so this is an **automated, scheduled** tracker, not a live feed.
1. Schedule `fetch` -> `ingest` -> `dq` (cron, Windows Task Scheduler or a GitHub Actions workflow) to run in the last week of each month.
2. Load into a cloud SQL database (Azure SQL / PostgreSQL) using the same DDL as `sql/`; for a laptop demo, use the CSV export.
3. In Power BI Service use scheduled refresh. A cloud database needs no gateway; an on-premises database does.
4. If `dq` fails, the run stops and the report keeps showing the last good month, which is what an enterprise would want.

## Publishing for a portfolio

Power BI reports with private data can't be shared publicly, but this dataset is public. Options: publish to web (only for public data and only if your organisation/account allows it), or record a 2-minute screen walkthrough and attach PDF exports of each page to the repo.
