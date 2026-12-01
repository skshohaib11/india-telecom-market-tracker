#!/usr/bin/env python3
"""India Telecom Subscriber & Market Share Tracker - ingestion pipeline.

Flow:  sources.csv -> fetch PDFs -> parse tables -> load SQL star schema -> run DQ checks -> export for Power BI

Commands
    init-db                    create the schema, views and date dimension
    fetch                      download every PDF listed in sources.csv into data/raw/
    ingest                     parse every PDF in data/raw/ and load it
    parse FILE                 debug: print what the parser sees in one PDF (use this on the first real file!)
    dq                         run sql/03_dq_checks.sql and print failures
    export-csv                 write the Power BI views to data/export/*.csv
    snapshot                   print the latest month per segment (sanity check against TRAI's PDFs)
    series OPERATOR [SEGMENT]  monthly series for one operator: shows jumps and repeated values
    discover                   look at TRAI's press-release listing for releases not yet in sources.csv

IMPORTANT: SEGMENT_RULES below were written from TRAI heading text seen in search results, not from
a local copy of the PDFs. Run `parse` on one real PDF per layout era and adjust the rules if needed.
Anything the rules cannot classify is stored as UNMAPPED_n and flagged by `dq` - it is never guessed.
"""
import argparse
import csv
import hashlib
import logging
import re
import sqlite3
import sys
import time
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
EXPORT_DIR = ROOT / "data" / "export"
DEFAULT_DB = ROOT / "data" / "telecom.db"
SQL_DIR = ROOT / "sql"
LOG = logging.getLogger("trai")

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

# ---- business rules ---------------------------------------------------------------------------
OPERATOR_GROUPS = [  # (regex on TRAI's printed name, brand-level group, ownership)
    (r"reliance jio", "Reliance Jio", "Private"),
    (r"bharti airtel", "Bharti Airtel", "Private"),
    (r"vodafone idea", "Vodafone Idea", "Private"),
    (r"bharat sanchar|bsnl", "BSNL", "Public"),
    (r"mahanagar telephone|mtnl", "MTNL", "Public"),
    (r"atria\s*conv|act fibernet", "ACT Fibernet", "Private"),   # also catches OCR damage like "Convere:ence"
    (r"kerala vision", "Kerala Vision Broadband", "Private"),
    (r"oneott", "ONEOTT Intertainment", "Private"),
    (r"intech online", "Intech Online", "Private"),
    (r"ibus virtual", "IBus Virtual Network", "Private"),
]

SEGMENT_RULES = [  # (regex on the table heading, segment_code, display name)
    # Confirmed on real PDFs (Sep-2026: Jio 541.17 total = 526.25 wireless + 14.92 wired).
    (r"top five\s+broadband\s*\(wired", "BB_TOTAL", "Broadband (wired + wireless)"),
    (r"top five\s+fixed wired", "BB_WIRED", "Fixed wired broadband"),
    (r"top five\s+fixed\s*\(wired\)", "BB_WIRED", "Fixed wired broadband"),   # Jan-Sep 2025 wording
    (r"top five\s+wired\s+broadband", "BB_WIRED", "Fixed wired broadband"),          # 2024 wording
    (r"top five\s+wireless\s*\(fixed wireless", "BB_WIRELESS", "Wireless broadband (mobile + FWA)"),
    (r"top five\s+wireless\s+broadband", "BB_WIRELESS", "Wireless broadband (mobile + FWA)"),   # older wording
]

# ---- parsing patterns -------------------------------------------------------------------------
RE_MONTH = re.compile(r"(?:end of|as on|month of|Net Addition in)\s+(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(%s),?\s+(\d{4})" % "|".join(MONTHS), re.I)
RE_PR = re.compile(r"Press\s+Release\s+No\.?\s*(\d+)\s*/\s*(\d{4})", re.I)
RE_PR_FILE = re.compile(r"PR_No\.?\s*(\d+)\s*of\s*(\d{4})", re.I)
RE_RELEASE_DATE = re.compile(r"New Delhi,?\s*(\d{1,2})(?:st|nd|rd|th)?\s+(%s)\s+(\d{4})" % "|".join(MONTHS), re.I)
# TRAI sometimes prints a whole number with no decimals ("... Ltd 12", "... Ltd. 32"), so decimals are optional.
RE_ROW = re.compile(r"^\s*(\d)\s*[.|\s]+([A-Za-z][^\d]*?)\s+(\d[\d,]*(?:\.\d+)?)\b(?!\s*%)")
RE_TOTAL = re.compile(r"^(?P<metric>[A-Za-z][A-Za-z \-/&()]+?)\s*\(Million\)\s+"
                      r"(?P<w>\d[\d,]*\.\d+)[*$@#]*\s+(?P<l>\d[\d,]*\.\d+)[*$@#]*\s+(?P<t>\d[\d,]*\.\d+)[*$@#]*\s*$")


# 2026 layout: the label sits on one line ("Broadband Subscribers with M2M") and the three numbers on the next.
RE_BB_M2M = re.compile(r"^Broadband Subscribers\s+(with|without|including|excluding)\s+M2M\b(?P<rest>.*)$", re.I)
RE_HEAD_STOP = re.compile(r"^\s*(S\.?\s?N|Sl\b|Service Provider|Particulars|\d)", re.I)
RE_THREE = re.compile(r"^(\d[\d,]*\.\d+)\s+(\d[\d,]*\.\d+)\s+(\d[\d,]*\.\d+)\s*$")


def num(s):
    return float(s.replace(",", ""))


@dataclass
class Parsed:
    doc_key: str
    text_len: int = 0
    text_month: int = 0           # yyyymm found in the text (0 = not found)
    release_date: str = None
    tables: list = field(default_factory=list)   # [(heading, [(rank, name, value), ...])]
    totals: list = field(default_factory=list)   # [(metric, wireless, wireline, total)]


def extract_text(pdf_path):
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def parse_text(text, fallback_key):
    p = Parsed(doc_key=fallback_key, text_len=len(text.strip()))
    m = RE_PR.search(text) or RE_PR_FILE.search(fallback_key)
    if m:
        p.doc_key = f"{m.group(2)}-{m.group(1)}"
    found = [int(y) * 100 + [x.lower() for x in MONTHS].index(mo.lower()) + 1 for mo, y in RE_MONTH.findall(text)]
    if found:
        p.text_month = max(found)   # a release also mentions the previous month, never a later one
    m = RE_RELEASE_DATE.search(text)
    if m:
        mon = [x.lower() for x in MONTHS].index(m.group(2).lower()) + 1
        p.release_date = date(int(m.group(3)), mon, int(m.group(1))).isoformat()

    heading, rows, cont = None, [], 0
    pending, pending_age = None, 0
    for line in text.splitlines():
        low = line.lower()
        bm = RE_BB_M2M.match(line.strip())
        if bm:
            word = {"including": "with", "excluding": "without"}.get(bm.group(1).lower(), bm.group(1).lower())
            label = f"Broadband Subscribers {word} M2M"
            same_line = re.findall(r"\d[\d,]*\.\d+", bm.group("rest"))
            if len(same_line) == 3:                       # Jun-2026 layout: numbers on the same line as the label
                p.totals.append((label, *[num(x) for x in same_line]))
                pending = None
            else:                                         # Jul-Sep 2026 layout: numbers on the next line
                pending, pending_age = label, 0
            continue
        if pending:
            t3 = RE_THREE.match(line.strip())
            if t3:
                p.totals.append((pending, num(t3.group(1)), num(t3.group(2)), num(t3.group(3))))
                pending = None
                continue
            pending_age += 1
            if pending_age > 2:
                pending = None
        tm = RE_TOTAL.match(line.strip())
        if tm:
            p.totals.append((tm["metric"].strip(), num(tm["w"]), num(tm["l"]), num(tm["t"])))
            continue
        if "top five" in low and "market share" not in low:
            if heading and rows:
                p.tables.append((heading, rows))
            heading, rows, cont = line.strip(), [], 0
            continue
        if heading:
            rm = RE_ROW.match(line)
            if rm:
                rows.append((int(rm.group(1)), rm.group(2).strip(" |"), num(rm.group(3))))
            elif "market share" in low:
                if rows:
                    p.tables.append((heading, rows))
                heading, rows = None, []
            elif not rows and cont < 2 and line.strip() and not RE_HEAD_STOP.match(line):
                heading += " " + line.strip()   # heading wrapped onto the next line
                cont += 1
    if heading and rows:
        p.tables.append((heading, rows))
    return p


# ---- database helpers -------------------------------------------------------------------------
def connect(db):
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def run_sql_file(conn, name):
    conn.executescript((SQL_DIR / name).read_text(encoding="utf-8"))


def populate_dim_date(conn, start_year=2017, end_year=2031):
    rows = []
    for y in range(start_year, end_year + 1):
        for m in range(1, 13):
            fy_end = y + 1 if m >= 4 else y
            pm = (y * 100 + m - 1) if m > 1 else ((y - 1) * 100 + 12)
            rows.append((y * 100 + m, date(y, m, monthrange(y, m)[1]).isoformat(), y, m, MONTHS[m - 1],
                         f"{y}-Q{(m - 1) // 3 + 1}", f"FY{str(fy_end)[2:]}",
                         f"Q{((m - 4) % 12) // 3 + 1}", pm, (y - 1) * 100 + m))
    conn.executemany("INSERT OR IGNORE INTO dim_date VALUES (?,?,?,?,?,?,?,?,?,?)", rows)


def operator_group_of(raw):
    for pattern, g, o in OPERATOR_GROUPS:
        if re.search(pattern, raw, re.I):
            return g, o
    return None, None


def load_corrections(path):
    """Manual overrides for values the PDF text layer got wrong (e.g. OCR errors). Every use is logged."""
    out = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out[(r["doc_id"].strip(), r["segment_code"].strip(), r["operator_group"].strip())] = (
                    float(r["corrected_value_mn"]), r["reason"].strip())
    return out


def get_operator_key(conn, raw):
    """One dim_operator row per brand group; every printed spelling is kept in operator_alias for audit."""
    row = conn.execute("SELECT operator_key FROM operator_alias WHERE operator_raw=?", (raw,)).fetchone()
    if row:
        return row[0]
    group, owner = operator_group_of(raw)
    if group is None:
        group, owner = raw.strip(), "Private"
        LOG.warning("operator not in OPERATOR_GROUPS, kept as printed: %s", raw)
    r = conn.execute("SELECT operator_key FROM dim_operator WHERE operator_group=?", (group,)).fetchone()
    key = r[0] if r else conn.execute("INSERT INTO dim_operator(operator_group, ownership) VALUES (?,?)",
                                      (group, owner)).lastrowid
    conn.execute("INSERT INTO operator_alias VALUES (?,?)", (raw, key))
    return key


def get_segment_key(conn, heading, unmapped_counter):
    for pattern, code, name in SEGMENT_RULES:
        if re.search(pattern, heading, re.I):
            break
    else:
        code = "UNMAPPED_" + hashlib.sha1(heading.lower().encode()).hexdigest()[:6]
        name = heading[:80]
    row = conn.execute("SELECT segment_key FROM dim_segment WHERE segment_code=?", (code,)).fetchone()
    if row:
        return row[0], code
    cur = conn.execute("INSERT INTO dim_segment(segment_code, segment_name, heading_raw) VALUES (?,?,?)",
                       (code, name, heading))
    return cur.lastrowid, code


def log(conn, doc_id, severity, msg):
    LOG.log(logging.ERROR if severity == "ERROR" else logging.INFO, "%s: %s", doc_id, msg)
    conn.execute("INSERT INTO dq_log VALUES (?,?,?,?)", (datetime.now().isoformat(timespec="seconds"), doc_id, severity, msg))


def load_release(conn, parsed, data_month, file_name, sha, url=None, corrections=None):
    corrections = corrections or {}
    doc_id = parsed.doc_key
    if parsed.text_len < 200:
        status = "needs_ocr"
    elif not parsed.tables:
        status = "no_tables"
    else:
        status = "parsed"
    conn.execute("DELETE FROM fact_operator_subscribers WHERE doc_id=?", (doc_id,))
    conn.execute("DELETE FROM fact_market_total WHERE doc_id=?", (doc_id,))
    conn.execute("INSERT OR REPLACE INTO raw_pr_documents VALUES (?,?,?,?,?,?,?,?)",
                 (doc_id, data_month, parsed.release_date, url, file_name, sha, status,
                  datetime.now().isoformat(timespec="seconds")))
    if parsed.text_month and parsed.text_month != data_month:
        log(conn, doc_id, "ERROR", f"month mismatch: sources.csv says {data_month}, PDF text says {parsed.text_month}")
    if status != "parsed":
        log(conn, doc_id, "WARN", f"status={status}; nothing loaded")
        return 0
    counter, n = [0], 0
    for heading, rows in parsed.tables:
        seg_key, seg_code = get_segment_key(conn, heading, counter)
        log(conn, doc_id, "INFO", f"table [{seg_code}] {heading[:95]} ({len(rows)} rows)")
        for rank, name, value in rows:
            fix = corrections.get((doc_id, seg_code, operator_group_of(name)[0]))
            if fix:
                log(conn, doc_id, "WARN", f"correction applied: {seg_code}/{name}: PDF text {value} -> {fix[0]} ({fix[1]})")
                value = fix[0]
            conn.execute("INSERT OR REPLACE INTO fact_operator_subscribers VALUES (?,?,?,?,?,?)",
                         (doc_id, data_month, seg_key, get_operator_key(conn, name), rank, value))
            n += 1
    for metric, w, l, t in parsed.totals:
        conn.execute("INSERT OR REPLACE INTO fact_market_total VALUES (?,?,?,?,?,?)", (doc_id, data_month, metric, w, l, t))
    log(conn, doc_id, "INFO", f"loaded {n} operator rows, {len(parsed.totals)} total rows")
    return n


# ---- commands ---------------------------------------------------------------------------------
def load_manual(conn, path):
    """Rows typed in by the analyst from a scanned PDF that has no text layer. Always logged as a WARN."""
    if not path.exists():
        return
    docs = {}
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if (r.get("doc_id") or "").strip():
                docs.setdefault(r["doc_id"].strip(), []).append(r)
    names = {code: name for _, code, name in SEGMENT_RULES}
    for doc_id, rows in docs.items():
        data_month = int(rows[0]["data_month"])
        conn.execute("DELETE FROM fact_operator_subscribers WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM fact_market_total WHERE doc_id=?", (doc_id,))
        conn.execute("INSERT OR REPLACE INTO raw_pr_documents VALUES (?,?,?,?,?,?,?,?)",
                     (doc_id, data_month, (rows[0].get("release_date") or "").strip() or None, None, "manual entry", None,
                      "manual", datetime.now().isoformat(timespec="seconds")))
        ranks = {}
        for r in rows:
            code = r["segment_code"].strip()
            seg = conn.execute("SELECT segment_key FROM dim_segment WHERE segment_code=?", (code,)).fetchone()
            seg_key = seg[0] if seg else conn.execute(
                "INSERT INTO dim_segment(segment_code, segment_name, heading_raw) VALUES (?,?,?)",
                (code, names.get(code, code), "manual entry")).lastrowid
            ranks[code] = ranks.get(code, 0) + 1
            conn.execute("INSERT OR REPLACE INTO fact_operator_subscribers VALUES (?,?,?,?,?,?)",
                         (doc_id, data_month, seg_key, get_operator_key(conn, r["operator_group"].strip()),
                          ranks[code], float(r["subscribers_mn"])))
        log(conn, doc_id, "WARN", f"manual entry loaded: {len(rows)} rows ({rows[0].get('source_note', '')})")


def cmd_init(a):
    a.db.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(a.db)
    run_sql_file(conn, "01_schema.sql")
    populate_dim_date(conn)
    run_sql_file(conn, "02_views.sql")
    run_sql_file(conn, "04_swot_evidence.sql")
    conn.commit()
    print(f"initialised {a.db}")


def cmd_fetch(a):
    import requests
    a.raw_dir.mkdir(parents=True, exist_ok=True)
    with open(ROOT / "sources.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            target = a.raw_dir / f"{row['data_month']}__{Path(row['url']).name}"
            if target.exists():
                continue
            r = requests.get(row["url"], timeout=60, headers={"User-Agent": "telecom-tracker-portfolio/1.0"})
            r.raise_for_status()
            target.write_bytes(r.content)
            print("downloaded", target.name)
            time.sleep(1)   # be polite to a government server


def cmd_ingest(a):
    conn = connect(a.db)
    corrections = load_corrections(a.corrections)
    for pdf in sorted(a.raw_dir.glob("*.pdf")):
        ym = pdf.name.split("__")[0]
        data_month = int(ym.replace("-", ""))
        sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
        parsed = parse_text(extract_text(pdf), pdf.name)
        load_release(conn, parsed, data_month, pdf.name, sha, corrections=corrections)
        conn.commit()
    load_manual(conn, a.manual)
    conn.commit()


def cmd_parse(a):
    p = parse_text(extract_text(a.file), a.file.name)
    print(f"doc={p.doc_key} text_chars={p.text_len} month_in_text={p.text_month} released={p.release_date}")
    for heading, rows in p.tables:
        print("\nTABLE:", heading)
        for r in rows:
            print("   ", r)
    for t in p.totals:
        print("TOTAL:", t)
    if not p.tables:
        print("\nNo tables found: scanned PDF (needs OCR) or the heading/row patterns need updating.")


def cmd_dq(a):
    conn = connect(a.db)
    blocks = re.split(r"^-- check:\s*", (SQL_DIR / "03_dq_checks.sql").read_text(encoding="utf-8"), flags=re.M)[1:]
    failed = 0
    for block in blocks:
        title, _, sql = block.partition("\n")
        rows = conn.execute(sql).fetchall()
        print(f"[{'FAIL' if rows else ' ok '}] {title.split('(')[0].strip()}  ({len(rows)} rows)")
        for r in rows[:30]:
            print("        ", r)
        failed += bool(rows)
    sys.exit(1 if failed else 0)


def cmd_export(a):
    conn = connect(a.db)
    out = a.export_dir
    out.mkdir(parents=True, exist_ok=True)
    for name, order in (("v_operator_monthly", "month_key, segment_code, operator_group"),
                        ("v_market_concentration", "month_key, segment_code"),
                        ("v_swot_evidence", "segment_code, share_rank")):
        cur = conn.execute(f"SELECT * FROM {name} ORDER BY {order}")
        with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in cur.description])
            w.writerows(cur.fetchall())
    for name in ("dim_date", "dim_operator", "dim_segment", "dq_annotation"):
        cur = conn.execute(f"SELECT * FROM {name}")
        with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in cur.description])
            w.writerows(cur.fetchall())
    print("exported to", out)


def cmd_snapshot(a):
    """Print the latest month per segment: a quick sanity view you can check against TRAI's PDFs."""
    conn = connect(a.db)
    f = lambda v, fmt: "   n/a" if v is None else format(v, fmt)
    for seg, in conn.execute("SELECT DISTINCT segment_code FROM v_operator_monthly ORDER BY 1").fetchall():
        mk = conn.execute("SELECT MAX(month_key) FROM v_operator_monthly WHERE segment_code=?", (seg,)).fetchone()[0]
        print(f"\n== {seg}  month {mk} ==")
        print(f"{'operator':<24}{'subs (Mn)':>10}{'share %':>9}{'MoM Mn':>9}{'YoY %':>9}")
        for op, subs, share, mom, yoy in conn.execute(
                """SELECT operator_group, subscribers_mn, share_of_reported_pct, net_add_mom_mn, growth_yoy_pct
                   FROM v_operator_monthly WHERE segment_code=? AND month_key=? ORDER BY subscribers_mn DESC""", (seg, mk)):
            print(f"{op:<24}{subs:>10.2f}{f(share, '9.2f')}{f(mom, '9.2f')}{f(yoy, '9.1f')}")
        h = conn.execute("SELECT hhi, leader_share_pct FROM v_market_concentration WHERE segment_code=? AND month_key=?", (seg, mk)).fetchone()
        if h:
            print(f"HHI {h[0]:.0f}   leader share {h[1]:.1f}%")


def cmd_series(a):
    """Monthly series for one operator and segment: spot step changes, repeats and gaps."""
    conn = connect(a.db)
    print(f"{a.operator} / {a.segment}")
    print(f"{'month':<8}{'subs (Mn)':>10}{'MoM %':>8}{'YoY %':>8}  flag")
    rows = conn.execute("""SELECT month_key, subscribers_mn, growth_mom_pct, growth_yoy_pct, possible_carry_forward,
                                  definition_break, yoy_comparable
                           FROM v_operator_monthly WHERE operator_group=? AND segment_code=? ORDER BY month_key""",
                        (a.operator, a.segment)).fetchall()
    for mk, subs, mom, yoy, stale, brk, yoy_ok in rows:
        if brk:
            flag = "DEFINITION BREAK (see dq_annotation)"
        elif stale:
            flag = "SAME AS PREV MONTH (carry-forward?)"
        elif mom is not None and abs(mom) > 5:
            flag = "BIG JUMP"
        else:
            flag = ""
        if not yoy_ok and not brk:
            flag = (flag + "  " if flag else "") + "YoY NOT LIKE-FOR-LIKE"
        print(f"{mk:<8}{subs:>10.2f}{'   n/a' if mom is None else format(mom, '8.1f')}{'   n/a' if yoy is None else format(yoy, '8.1f')}  {flag}")
    if not rows:
        print("no rows: check the operator name (e.g. 'Bharti Airtel') and segment (BB_TOTAL / BB_WIRED / BB_WIRELESS)")


def cmd_discover(a):
    """Untested against the live site (blocked in the build environment). Prints candidate new releases."""
    import requests
    html = requests.get("https://www.trai.gov.in/notifications/press-release", timeout=60,
                        headers={"User-Agent": "telecom-tracker-portfolio/1.0"}).text
    known = {r["url"] for r in csv.DictReader(open(ROOT / "sources.csv", encoding="utf-8"))}
    for href, title in re.findall(r'href="([^"]+)"[^>]*>\s*(TRAI releases Telecom Subscription Data[^<]+)<', html):
        print(title.strip(), "->", href, "(known)" if href in known else "(NEW - open it, find the PDF link, add to sources.csv)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--raw-dir", type=Path, default=RAW_DIR, help="folder holding the downloaded PDFs")
    ap.add_argument("--corrections", type=Path, default=ROOT / "corrections.csv")
    ap.add_argument("--export-dir", type=Path, default=EXPORT_DIR, help="where export-csv writes the Power BI files")
    ap.add_argument("--manual", type=Path, default=ROOT / "manual_releases.csv", help="hand-entered rows for scanned PDFs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in [("init-db", cmd_init), ("fetch", cmd_fetch), ("ingest", cmd_ingest), ("dq", cmd_dq),
                     ("export-csv", cmd_export), ("discover", cmd_discover), ("snapshot", cmd_snapshot)]:
        sub.add_parser(name).set_defaults(fn=fn)
    sr = sub.add_parser("series")
    sr.add_argument("operator")
    sr.add_argument("segment", nargs="?", default="BB_WIRELESS")
    sr.set_defaults(fn=cmd_series)
    sp = sub.add_parser("parse")
    sp.add_argument("file", type=Path)
    sp.set_defaults(fn=cmd_parse)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    a.fn(a)


if __name__ == "__main__":
    main()
