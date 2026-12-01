"""End-to-end test on SYNTHETIC PDFs (not real TRAI files).

The operator figures are the wireless-broadband top-five values quoted from TRAI Press Releases 125/2026
(Aug 2026) and 140/2026 (Sep 2026); the page layout is a simplified imitation. The test proves the
parse -> load -> SQL views -> DQ chain works. It does NOT prove the parser handles every real TRAI layout:
run `trai_pipeline.py parse <real.pdf>` for that.

Run:  python tests/test_pipeline.py
"""
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
PIPE = ROOT / "pipeline" / "trai_pipeline.py"

RELEASES = {
    # file name: (press release no, release date line, month text, rows, issued-again flag)
    "2026-08__PR_No125of2026.pdf": ("125/2026", "28th September 2026", "August 2026",
        [("Reliance Jio Infocomm Ltd.", 523.22), ("Bharti Airtel Ltd.", 374.96), ("Vodafone Idea Ltd.", 130.87),
         ("Bharat Sanchar Nigam Ltd.", 23.26), ("IBus Virtual Network Services Private Limited", 0.12)]),
    "2026-09__PR_No140of2026.pdf": ("140/2026", "27th October 2026", "September 2026",
        [("Reliance Jio Infocomm Ltd.", 526.25), ("Bharti Airtel Ltd.", 377.31), ("Vodafone Idea Ltd.", 130.99),
         ("Bharat Sanchar Nigam Ltd.", 23.96), ("IBus Virtual Network Services Private Limited", 0.12)]),
}


def make_pdf(path, pr, rel, month, rows):
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 800
    lines = [f"(Press Release No. {pr})", f"TELECOM REGULATORY AUTHORITY OF INDIA", f"New Delhi, {rel}",
             f"Highlights of Telecom Subscription Data at the end of {month}",
             f"Broadband Subscribers (Million) {sum(v for _, v in rows):.2f} 44.82 {sum(v for _, v in rows) + 44.82:.2f}",
             "Top five Wireless (Fixed wireless & Mobile) Access Broadband Service providers at the end of",
             f"{month}", "S.N. Service Provider Subscriber base (In million)"]
    lines += [f"{i}. {n} {v:.2f}" for i, (n, v) in enumerate(rows, 1)]
    lines += ["Market Share of Top Five Wireless (Fixed wireless & Mobile) Access Broadband Service providers 99.99%",
              "Top five Mystery Table (heading the rules do not know) at the end of " + month,
              "1. Reliance Jio Infocomm Ltd. 10.00", "2. Bharti Airtel Ltd. 5.00",
              "Market Share of Top Five Mystery 99%"]
    for ln in lines:
        c.drawString(40, y, ln)
        y -= 18
    c.save()


MANUAL = None
RAW = None    # set in main(): a temp folder, so the test can never touch your real data/raw
CORR = None


def sh(*args, corr=None, manual=None):
    base = [sys.executable, str(PIPE), "--raw-dir", str(RAW), "--corrections", str(corr or CORR),
            "--manual", str(manual or MANUAL)]
    return subprocess.run(base + list(args), capture_output=True, text=True)


def main():
    tmp = Path(tempfile.mkdtemp())
    db = tmp / "t.db"
    global RAW, CORR, MANUAL
    MANUAL = tmp / "manual_empty.csv"
    MANUAL.write_text("doc_id,data_month,release_date,segment_code,operator_group,subscribers_mn,source_note\n", encoding="utf-8")
    raw = RAW = tmp / "raw"
    raw.mkdir()
    CORR = tmp / "corrections_empty.csv"
    CORR.write_text("doc_id,segment_code,operator_group,corrected_value_mn,reason\n", encoding="utf-8")
    made = []
    for name, (pr, rel, month, rows) in RELEASES.items():
        p = raw / name
        make_pdf(p, pr, rel, month, rows)
        made.append(p)
    try:
        assert sh("--db", str(db), "init-db").returncode == 0
        r = sh("--db", str(db), "ingest")
        assert r.returncode == 0, r.stderr
        conn = sqlite3.connect(db)

        # 1. rows loaded and mapped
        n = conn.execute("SELECT COUNT(*) FROM v_latest_facts").fetchone()[0]
        assert n == 14, n   # 5 + 2 mystery per month
        seg = {r[0] for r in conn.execute("SELECT segment_code FROM dim_segment")}
        assert "BB_WIRELESS" in seg and any(s.startswith("UNMAPPED") for s in seg), seg

        # 2. month-on-month maths: Jio 526.25 - 523.22 = 3.03
        jio = conn.execute("""SELECT net_add_mom_mn, share_of_reported_pct, share_change_mom_pp
                              FROM v_operator_monthly
                              WHERE operator_group='Reliance Jio' AND segment_code='BB_WIRELESS' AND month_key=202609""").fetchone()
        assert abs(jio[0] - 3.03) < 1e-6, jio
        assert 49 < jio[1] < 51, jio       # Jio is ~half of the five reported operators
        assert jio[2] is not None

        # 3. no spurious year-on-year when the prior year is not loaded
        yoy = conn.execute("SELECT growth_yoy_pct FROM v_operator_monthly WHERE month_key=202609 AND segment_code='BB_WIRELESS'").fetchall()
        assert all(v[0] is None for v in yoy)

        # 4. concentration view returns a plausible HHI (0-10000)
        hhi = conn.execute("SELECT hhi FROM v_market_concentration WHERE segment_code='BB_WIRELESS' AND month_key=202609").fetchone()[0]
        assert 3000 < hhi < 6000, hhi

        # 5. the DQ command must FAIL here because of the deliberate unmapped table, and say so
        d = sh("--db", str(db), "dq")
        assert d.returncode == 1 and "unmapped_segments" in d.stdout, d.stdout
        assert "top_five_vs_market_total  (0 rows)" in d.stdout.replace("[ ok ] ", ""), d.stdout

        # 6. re-ingesting is idempotent
        before = conn.execute("SELECT COUNT(*) FROM fact_operator_subscribers").fetchone()[0]
        sh("--db", str(db), "ingest")
        after = sqlite3.connect(db).execute("SELECT COUNT(*) FROM fact_operator_subscribers").fetchone()[0]
        assert before == after

        # 7. a corrected re-issue of Aug supersedes the original without deleting it
        conn.execute("INSERT INTO raw_pr_documents VALUES ('2026-126',202608,'2026-09-30',NULL,'x',NULL,'parsed','now')")
        conn.execute("""INSERT INTO fact_operator_subscribers
                        SELECT '2026-126', month_key, segment_key, operator_key, rank_in_table, subscribers_mn + 1
                        FROM fact_operator_subscribers WHERE doc_id='2026-125'""")
        conn.commit()
        v = conn.execute("""SELECT subscribers_mn FROM v_operator_monthly
                            WHERE operator_group='Reliance Jio' AND segment_code='BB_WIRELESS' AND month_key=202608""").fetchone()[0]
        assert abs(v - 524.22) < 1e-6, v
        kept = conn.execute("SELECT COUNT(*) FROM fact_operator_subscribers WHERE doc_id='2026-125'").fetchone()[0]
        assert kept > 0
        # 8. SWOT evidence view: without a year-ago month it must say so; with one, signals must be sensible
        s = {r[0]: r for r in conn.execute(
            "SELECT operator_group, yoy_available, strength_signals, weakness_signals FROM v_swot_evidence WHERE segment_code='BB_WIRELESS'")}
        assert s["Reliance Jio"][1] == 0 and "Top-2" in s["Reliance Jio"][2], s["Reliance Jio"]
        conn.execute("INSERT INTO raw_pr_documents VALUES ('2025-120',202509,'2025-10-27',NULL,'y',NULL,'parsed','now')")
        seg = conn.execute("SELECT segment_key FROM dim_segment WHERE segment_code='BB_WIRELESS'").fetchone()[0]
        for grp, val in [("Reliance Jio", 450.0), ("Bharti Airtel", 330.0), ("Vodafone Idea", 120.0), ("BSNL", 28.0)]:
            ok = conn.execute("SELECT operator_key FROM dim_operator WHERE operator_group=?", (grp,)).fetchone()[0]
            conn.execute("INSERT INTO fact_operator_subscribers VALUES ('2025-120',202509,?,?,1,?)", (seg, ok, val))
        conn.commit()
        # the seeded Jan-2026 definition break (Airtel M2M) sits between Sep-2025 and Sep-2026, so YoY must be refused...
        brk = conn.execute("SELECT yoy_available FROM v_swot_evidence WHERE segment_code='BB_WIRELESS' AND operator_group='Reliance Jio'").fetchone()[0]
        assert brk == 0
        # ...and the signal logic itself is tested with that annotation removed
        conn.execute("DELETE FROM dq_annotation WHERE kind='definition_break'")
        conn.commit()
        s = {r[0]: r for r in conn.execute(
            "SELECT operator_group, yoy_available, strength_signals, weakness_signals FROM v_swot_evidence WHERE segment_code='BB_WIRELESS'")}
        assert s["Reliance Jio"][1] == 1 and "faster than the segment" in s["Reliance Jio"][2], s["Reliance Jio"]
        assert "slower than the segment" in s["Vodafone Idea"][3], s["Vodafone Idea"]
        assert "Ranked 4th or lower" in s["BSNL"][3] and "Losing share (YoY)" in s["BSNL"][3], s["BSNL"]
        # 9. reconciliation: total must equal wireless + wired; a corrections.csv value must fix a bad one
        for code, name in [("BB_TOTAL", "t"), ("BB_WIRED", "w")]:
            conn.execute("INSERT OR IGNORE INTO dim_segment(segment_code, segment_name) VALUES (?,?)", (code, name))
        kt = conn.execute("SELECT segment_key FROM dim_segment WHERE segment_code='BB_TOTAL'").fetchone()[0]
        kw = conn.execute("SELECT segment_key FROM dim_segment WHERE segment_code='BB_WIRED'").fetchone()[0]
        def op(g): return conn.execute("SELECT operator_key FROM dim_operator WHERE operator_group=?", (g,)).fetchone()[0]
        rows = [(kt, "Reliance Jio", 541.17), (kw, "Reliance Jio", 14.92),      # 526.25 + 14.92 = 541.17  OK
                (kt, "Bharti Airtel", 400.00), (kw, "Bharti Airtel", 11.55)]    # 377.31 + 11.55 != 400    BAD
        for k, g, v in rows:
            conn.execute("INSERT INTO fact_operator_subscribers VALUES ('2026-140',202609,?,?,1,?)", (k, op(g), v))
        conn.commit()
        d = sh("--db", str(db), "dq").stdout
        assert "[FAIL] total_equals_wired_plus_wireless  (1 rows)" in d, d
        assert "Bharti Airtel" in d and "[FAIL] broadband_total_row_missing" not in d.split("total_equals")[0], d

        # 10. a corrections file override is applied and logged
        corr = tmp / "corrections_test.csv"
        corr.write_text("doc_id,segment_code,operator_group,corrected_value_mn,reason\n"
                        "2026-140,BB_WIRELESS,Reliance Jio,999.99,test override\n", encoding="utf-8")
        db2 = tmp / "t2.db"
        sh("--db", str(db2), "init-db")
        sh("--db", str(db2), "ingest", corr=corr)
        c2 = sqlite3.connect(db2)
        v = c2.execute("""SELECT f.subscribers_mn FROM fact_operator_subscribers f JOIN dim_segment s USING(segment_key)
                          JOIN dim_operator o USING(operator_key)
                          WHERE f.doc_id='2026-140' AND s.segment_code='BB_WIRELESS' AND o.operator_group='Reliance Jio'""").fetchone()[0]
        assert v == 999.99, v
        assert c2.execute("SELECT COUNT(*) FROM dq_log WHERE message LIKE 'correction applied%'").fetchone()[0] == 1
        # 11. real 2026 layout (copied from TRAI PR 140/2026 text): label line, then numbers line
        import importlib.util
        spec = importlib.util.spec_from_file_location("trai_pipeline", PIPE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        txt = ("Broadband Subscribers with M2M\n1,058.79 48.89 1,107.68\ncellular mobile connections (Million)\n"
               "Broadband Subscribers without M2M\n964.98 48.89 1,013.87\ncellular mobile connections (Million)\n"
               "Urban Telephone Subscribers (Million) 764.35 43.43 807.78\n")
        got = mod.parse_text(txt, "x.pdf").totals
        assert ("Broadband Subscribers with M2M", 1058.79, 48.89, 1107.68) in got, got
        assert ("Broadband Subscribers without M2M", 964.98, 48.89, 1013.87) in got, got
        assert ("Urban Telephone Subscribers", 764.35, 43.43, 807.78) in got, got

        # 12. reconciliation uses the "with M2M" total, and is not vacuous
        conn.execute("UPDATE fact_market_total SET metric='Broadband Subscribers with M2M'")
        conn.commit()
        d = sh("--db", str(db), "dq").stdout
        assert "[ ok ] top_five_vs_market_total  (0 rows)" in d, d
        conn.execute("UPDATE fact_market_total SET wireless_mn = wireless_mn * 1.05 WHERE doc_id='2026-140'")
        conn.commit()
        d = sh("--db", str(db), "dq").stdout
        assert "[FAIL] top_five_vs_market_total" in d, d
        # 13. one operator row per brand even when TRAI/OCR spell it differently
        k1 = mod.get_operator_key(conn, "Bharat Sanchar Nigam Ltd")
        assert k1 == mod.get_operator_key(conn, "Bharat Sanchar Nigam Ltd.")
        assert mod.get_operator_key(conn, "Atria Convere:ence Technolomes Ltd.") == mod.get_operator_key(conn, "Atria Convergence Technologies Ltd.")
        assert conn.execute("SELECT COUNT(*) FROM dim_operator WHERE operator_group='BSNL'").fetchone()[0] == 1

        # 14. wrapped heading is joined; latest month mentioned wins (OCR may garble the main heading)
        pw = mod.parse_text("Top five Broadband\n(Wired & Wireless) Service providers\nS.N. Service Provider Subscriber base\n"
                            "1. Reliance Jio Infocomm Ltd. 1.00\nIn the month of February 2026, 14.00 million\n"
                            "at the end of January 2026\nNet Addition in February 2026 (Million)\n", "x.pdf")
        assert pw.tables and "(Wired" in pw.tables[0][0], pw.tables
        assert pw.text_month == 202602, pw.text_month
        # 15. every heading wording seen in the 13 real releases maps to the right segment
        import re as _re
        real_headings = {
            "BB_TOTAL": ["Top five Broadband (Wired + Wireless) Service Providers as on 31st May 2025 (In million)",
                         "Top five Broadband (Wired & Wireless) Service providers at the end of September 2026"],
            "BB_WIRED": ["Top Five Fixed Wired Broadband Service providers as on 31st May 2025",
                         "Top Five Fixed (Wired) Broadband Service providers as on 30th June 2025 Subscriber base (In million)",
                         "Top Five Fixed (Wired) Access Broadband Service providers as on 31st August 2025",
                         "Top Five Fixed Wired Access Broadband Service providers at the end of September 2026"],
            "BB_WIRELESS": ["Top five Wireless Broadband (Fixed Wireless Broadband + Mobile Broadband) Subscriber base",
                            "Top five Wireless (Fixed wireless & mobile) Broadband Service providers as on 30th June 2025",
                            "Top five Wireless (Fixed Wireless & Mobile) Access Broadband Service providers as on 31st August 2025"],
        }
        for code, heads in real_headings.items():
            for h in heads:
                hit = [c for pat, c, _ in mod.SEGMENT_RULES if _re.search(pat, h, _re.I)]
                assert hit == [code], (h, hit)
        # 16. Jun-2026 layout (copied from the real first page): same-line numbers, "including / excluding" wording
        jun = ("Broadband Subscribers including M2M 1039.78 47.71 1087.50\ncellular mobile connections (Million)\n"
               "Broadband Subscribers excluding M2M 953.79 47.71 1001.50\ncellular mobile connections (Million)\n"
               "Urban Telephone Subscribers (Million) 749.39 42.68 792.06\n")
        got = mod.parse_text(jun, "x.pdf").totals
        assert ("Broadband Subscribers with M2M", 1039.78, 47.71, 1087.50) in got, got
        assert ("Broadband Subscribers without M2M", 953.79, 47.71, 1001.50) in got, got
        assert len(got) == 3, got
        # 17. snapshot command runs and shows the operators
        snap = sh("--db", str(db), "snapshot")
        assert snap.returncode == 0 and "Reliance Jio" in snap.stdout and "BB_WIRELESS" in snap.stdout, snap.stdout + snap.stderr
        # 18. 2024 wording: "As on 31st May, 2024, top five ..." (comma after the month, "Wired Broadband")
        p24 = mod.parse_text("As on 31st May, 2024, top five Broadband (Wired+Wireless) Service providers (In million)\n"
                             "1. Reliance Jio Infocomm Ltd. 486.62\n", "x.pdf")
        assert p24.text_month == 202405, p24.text_month
        h = "As on 31st May, 2024, top five Wired Broadband Service providers (In million)"
        assert [c for pat, c, _ in mod.SEGMENT_RULES if _re.search(pat, h, _re.I)] == ["BB_WIRED"]

        # 19. a figure identical to last month is flagged as a possible carry-forward
        s_b = conn.execute("SELECT segment_key FROM dim_segment WHERE segment_code='BB_WIRELESS'").fetchone()[0]
        conn.execute("INSERT INTO raw_pr_documents VALUES ('2026-999',202610,'2026-11-27',NULL,'z',NULL,'parsed','now')")
        conn.execute("INSERT INTO fact_operator_subscribers VALUES ('2026-999',202610,?,?,1,526.25)", (s_b, op("Reliance Jio")))
        conn.commit()
        assert conn.execute("SELECT possible_carry_forward FROM v_operator_monthly WHERE operator_group='Reliance Jio' AND segment_code='BB_WIRELESS' AND month_key=202610").fetchone()[0] == 1
        assert "[FAIL] unchanged_vs_previous_month" in sh("--db", str(db), "dq").stdout
        ser = sh("--db", str(db), "series", "Reliance Jio", "BB_WIRELESS")
        assert ser.returncode == 0 and "SAME AS PREV MONTH" in ser.stdout, ser.stdout + ser.stderr

        # 20. hand-entered rows for a scanned PDF load, are logged, and are not reported as unparsed
        man = tmp / "manual_test.csv"
        man.write_text("doc_id,data_month,release_date,segment_code,operator_group,subscribers_mn,source_note\n"
                       "2026-19,202512,2026-02-10,BB_WIRELESS,Reliance Jio,500.00,typed from scanned PDF\n"
                       "2026-19,202512,2026-02-10,BB_WIRELESS,Bharti Airtel,350.00,typed from scanned PDF\n", encoding="utf-8")
        db3 = tmp / "t3.db"
        sh("--db", str(db3), "init-db")
        sh("--db", str(db3), "ingest", manual=man)
        c3 = sqlite3.connect(db3)
        assert c3.execute("SELECT status FROM raw_pr_documents WHERE doc_id='2026-19'").fetchone()[0] == "manual"
        assert c3.execute("SELECT COUNT(*) FROM fact_operator_subscribers WHERE doc_id='2026-19'").fetchone()[0] == 2
        assert c3.execute("SELECT COUNT(*) FROM dq_log WHERE message LIKE 'manual entry loaded%'").fetchone()[0] == 1
        assert "[ ok ] documents_not_parsed  (0 rows)" in sh("--db", str(db3), "dq", manual=man).stdout

        # 21. whole numbers without decimals and asterisks on totals (real May/Aug-2024 and Jan-2025 layouts)
        sys.path.insert(0, str(ROOT / "pipeline"))
        import trai_pipeline as tp
        assert tp.RE_ROW.match("1. Reliance Jio Infocomm Ltd 12").group(3) == "12"
        assert tp.RE_ROW.match("4. Bharat Sanchar Nigam Ltd. 32").group(3) == "32"
        assert tp.RE_ROW.match("5. Intech Online Pvt. Ltd. 0.25").group(3) == "0.25"
        assert tp.RE_ROW.match("Market Share of Top Five 98.43%") is None
        m = tp.RE_TOTAL.match("Broadband Subscribers (Million) 904.02* 41.15 945.16")
        assert m and m.group("w") == "904.02" and m.group("t") == "945.16"
        assert tp.RE_TOTAL.match("Urban Telephone Subscribers (Million) 631.60* 32.24$ 663.83")
        # 22. documented carry-forward months are not reported as surprises
        c4 = sqlite3.connect(db3)
        assert c4.execute("SELECT COUNT(*) FROM dq_annotation WHERE kind='carry_forward'").fetchone()[0] == 33
        assert c4.execute("SELECT COUNT(*) FROM dq_annotation WHERE kind='reviewed'").fetchone()[0] == 8
        # 23. the whole dq run must complete (no SQL error in any check), even when some checks report rows
        full = sh("--db", str(db3), "dq", manual=man)
        assert "Traceback" not in full.stderr, full.stderr
        for name in ("unchanged_vs_previous_month", "implausible_month_on_month_jump", "operator_missing_from_total"):
            assert name in full.stdout, name + "\n" + full.stdout
        # 24. a documented definition break makes year-on-year and share comparisons non-comparable until a year has passed
        db4 = tmp / "t4.db"
        sh("--db", str(db4), "init-db")
        c5 = sqlite3.connect(db4)
        c5.execute("INSERT OR IGNORE INTO dim_segment(segment_code, segment_name) VALUES ('BB_WIRELESS', 'w')")
        seg_w = c5.execute("SELECT segment_key FROM dim_segment WHERE segment_code='BB_WIRELESS'").fetchone()[0]
        for doc, mk in (("2025-901", 202501), ("2025-902", 202512), ("2026-901", 202601), ("2026-902", 202612), ("2027-901", 202701)):
            c5.execute("INSERT INTO raw_pr_documents VALUES (?,?,?,NULL,'z',NULL,'parsed','now')", (doc, mk, f"{mk // 100}-{mk % 100:02d}-28"))
            c5.execute("INSERT INTO fact_operator_subscribers VALUES (?,?,?,?,1,?)",
                       (doc, mk, seg_w, tp.get_operator_key(c5, "Bharti Airtel"), 300.0 + (mk % 100)))
        c5.commit()
        rows = {r[0]: r[1:] for r in c5.execute(
            "SELECT month_key, definition_break, yoy_comparable, mom_comparable FROM v_operator_monthly WHERE operator_group='Bharti Airtel' AND segment_code='BB_WIRELESS'")}
        assert rows[202601] == (1, 0, 0), rows[202601]      # the break month itself
        assert rows[202612][1] == 0, rows[202612]            # still compares against a pre-break month
        assert rows[202701][1] == 1, rows[202701]            # a full year later it is like-for-like again
        assert rows[202501][1] == 1, rows[202501]
        ser = sh("--db", str(db4), "series", "Bharti Airtel", "BB_WIRELESS")
        assert "DEFINITION BREAK" in ser.stdout and "YoY NOT LIKE-FOR-LIKE" in ser.stdout, ser.stdout + ser.stderr
        # 25. export-csv must write every file Power BI needs, each with a header and rows
        exp = tmp / "export"          # never the real data/export folder
        r = sh("--db", str(db), "--export-dir", str(exp), "export-csv")
        assert r.returncode == 0, r.stdout + r.stderr
        for f in ("v_operator_monthly", "v_market_concentration", "v_swot_evidence",
                  "dim_date", "dim_operator", "dim_segment", "dq_annotation"):
            lines = (exp / f"{f}.csv").read_text(encoding="utf-8").splitlines()
            assert len(lines) >= 2, f
        hdr = (exp / "v_operator_monthly.csv").read_text(encoding="utf-8").splitlines()[0]
        assert "yoy_comparable" in hdr and "definition_break" in hdr, hdr
        print("ALL TESTS PASSED")
    finally:
        for p in made:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
