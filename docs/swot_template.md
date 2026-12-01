# SWOT: how to build it from the tracker

A SWOT is only useful if every bullet is a **claim + evidence + so-what**. Generic bullets ("strong brand") that any telecom client could have written add nothing.

## 1. Frame it first (write this before any bullets)

| Field | Your answer |
|---|---|
| Operator analysed | `[e.g. Vodafone Idea or BSNL]` |
| Segment | `[e.g. Wireless broadband (mobile + FWA)]` |
| Whose perspective? | `[e.g. an enterprise-connectivity vendor deciding whether to partner]` |
| Decision it informs | `[one sentence]` |
| Data window | `[first month - last month loaded]` |

## 2. Pull the evidence

```sql
SELECT * FROM v_swot_evidence WHERE operator_group = 'Vodafone Idea';
```

**Read `yoy_available` first.** If it is 0, no year-ago month is loaded and the signals rest on one month of movement. That is weak evidence: load more months before you write conclusions. Load at least 6 to 12 months; the source list has gaps, so check `dq` too.

## 3. Internal half: Strengths and Weaknesses (from your data)

`strength_signals` and `weakness_signals` are prompts, not conclusions. For each prompt you keep, write one bullet in this shape:

> **[Claim].** [Metric, value, month]. [Compared with what]. *So what for the client:* [implication]. *Source:* TRAI Press Release [no.].

Good vs weak:
- Weak: "Vodafone Idea is losing ground."
- Good: "Vodafone Idea's wireless-broadband base grew `[x]%` YoY against `[y]%` for the segment (`[month]`), so its share fell `[z]` pp. *So what:* `[implication for the client]`. *Source:* TRAI PR `[no.]`."

Rules: one metric per bullet; always name the month; always compare with something (peers, segment, prior period); never call a one-month move a trend.

## 4. External half: Opportunities and Threats (needs outside evidence)

The tracker supplies context only: `segment_hhi` (how concentrated the market is) and `leader_share_change_mom_pp` (what the leader is doing). Opportunities and Threats come from outside the operator, so each needs a source beyond your own model. Candidate evidence found in public TRAI-based coverage, **to be verified against the TRAI PDF before you use any of it**:

| Possible theme | Evidence seen | Where seen |
|---|---|---|
| Fixed wireless access (FWA) growth | FWA grew 2.53% month on month to 17.54 million in April 2026, the fastest broadband segment that month | News report citing TRAI April 2026 data |
| M2M / IoT connections | Bharti Airtel held 88.58 million M2M connections, a 61.16% share, in September 2026 | News report citing TRAI September 2026 data |
| Customer churn / switching | 16.77 million MNP (number portability) requests in September 2026 | TRAI Press Release 140/2026 |
| Rural vs urban growth | Rural wireless subscriptions rose from 544.58 to 546.14 million in September 2026 (0.29%) | News report citing TRAI September 2026 data |

Turn a theme into an Opportunity or a Threat only after you say *for whom*: FWA growth can be an Opportunity for one operator and a Threat for another.

## 5. Output

A 2x2 grid with 3 to 4 bullets per box, each with evidence and source, plus a closing "so what" line that answers the decision in section 1. In Power BI this is the "Strategic context" page: the grid on the left, the supporting metric visuals on the right.

## 6. Self-check before showing anyone
- Does every bullet name a metric, a month and a source?
- Are Strengths/Weaknesses internal to the operator, and Opportunities/Threats external?
- Did I avoid conclusions from a single month?
- Could a reader of a different operator's SWOT swap names and not notice? If so, make it more specific.
