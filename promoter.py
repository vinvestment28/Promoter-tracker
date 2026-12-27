"""Daily promoter buying report (NSE + BSE).  `python promoter.py` builds, `python promoter.py send` notifies."""
import html, json, os, sys, tempfile, time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

NOW = datetime.now(timezone(timedelta(hours=5, minutes=30)))
FROM = NOW - timedelta(days=4)          # overlap covers weekends and late filings
SEEN, PAGE, SUMMARY = Path("seen.json"), Path("docs/index.html"), Path("summary.txt")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/141.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*"}
FIELDS = {
    "NameOfThePerson": "person",
    "CategoryOfPerson": "category",
    "SecuritiesAcquiredOrDisposedTransactionType": "type",
    "ModeOfAcquisitionOrDisposal": "mode",
    "SecuritiesAcquiredOrDisposedNumberOfSecurity": "qty",
    "SecuritiesAcquiredOrDisposedValueOfSecurity": "value",
    "SecuritiesHeldPriorToAcquisitionOrDisposalNumberOfSecurity": "before",
    "SecuritiesHeldPostAcquistionOrDisposalNumberOfSecurity": "after",   # NSE's spelling
    "SecuritiesHeldPostAcquistionOrDisposalPercentageOfShareholding": "pct",
}

def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0

def parse(xml_bytes):
    rows = defaultdict(dict)
    for el in ET.fromstring(xml_bytes).iter():
        ctx, name = el.attrib.get("contextRef", ""), el.tag.split("}")[-1]
        if ctx.startswith("Disclosure") and name in FIELDS and el.text:
            rows[ctx][FIELDS[name]] = el.text.strip()
    return list(rows.values())

def is_increase(t):
    return ("promoter" in t.get("category", "").lower()
            and t.get("type", "").lower() in ("buy", "acquisition")
            and num(t.get("after")) > num(t.get("before")))

def nse(seen):
    s = requests.Session()
    s.headers.update(UA)
    r = s.get("https://www.nseindia.com/api/corporates-pit-gg", timeout=60, params={
        "index": "equities", "from_date": f"{FROM:%d-%m-%Y}", "to_date": f"{NOW:%d-%m-%Y}"})
    r.raise_for_status()
    rows, failed = [], 0
    for f in r.json()["data"]:
        key = str(f["appId"])
        if key in seen:
            continue
        try:
            x = s.get(f["xmlFileName"], timeout=60)
            x.raise_for_status()
            trades = parse(x.content)
        except Exception as e:
            print("skipped, will retry next run:", key, e)
            failed += 1
            continue
        finally:
            time.sleep(0.5)             # NSE blocks fast clients
        for t in filter(is_increase, trades):
            rows.append({**t, "company": f["companyName"], "symbol": f["symbol"],
                         "revised": f.get("typeOfSubmission") == "Revision", "link": f.get("ixbrl", "")})
        seen[key] = f"{NOW:%Y-%m-%d}"
    return rows, failed

def bse(seen):
    """BSE filings are mostly PDFs, so these are listed for manual checking."""
    from bse import BSE
    out = []
    with BSE(download_folder=tempfile.gettempdir()) as b:
        for page in range(1, 31):
            data = b.announcements(page_no=page, from_date=FROM.replace(tzinfo=None),
                                   to_date=NOW.replace(tzinfo=None), category="Insider Trading / SAST")
            table = data.get("Table") or []
            if not table:
                break
            for a in table:
                key = "bse:" + str(a.get("NEWSID"))
                if key in seen:
                    continue
                seen[key] = f"{NOW:%Y-%m-%d}"
                pdf = a.get("ATTACHMENTNAME")
                text = f"{a.get('NEWSSUB')} {a.get('HEADLINE')}".lower()
                if any(w in text for w in ("trading window", "pledge", "encumb")):
                    continue
                if not any(w in text for w in ("promoter", "7(2)", "7 (2)")):
                    continue
                out.append((a.get("SLONGNAME") or str(a.get("SCRIP_CD")), a.get("NEWSSUB") or "",
                            f"https://www.bseindia.com/xml-data/corpfiling/AttachLive/{pdf}" if pdf else ""))
            time.sleep(1)
    return out

def table(head, rows):
    if not rows:
        return "<p>Nothing new.</p>"
    th = "".join(f"<th>{h}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<div><table><tr>{th}</tr>{body}</table></div>"

def a(url, text="View"):
    return f'<a href="{html.escape(url)}">{text}</a>' if url else ""

def build():
    seen = json.loads(SEEN.read_text()) if SEEN.exists() else {}
    rows, failed = nse(seen)
    try:
        other, note = bse(seen), ""
    except Exception as e:
        other, note = [], f"BSE could not be read today ({e})."
        print(note)
    rows.sort(key=lambda t: (t.get("mode") != "Market Purchase", -num(t.get("value"))))
    e = html.escape
    nse_rows = [[e(t["company"]) + f" ({e(t['symbol'])})" + (" – revised" if t["revised"] else ""),
                 e(t.get("person", "")), e(t.get("mode", "")), f"{num(t.get('qty')):,.0f}",
                 f"{num(t.get('value')) / 1e5:,.2f}", f"{num(t.get('pct')) * 100:.2f}%", a(t["link"])]
                for t in rows]
    warn = f"<p>{failed} NSE filings could not be read and will be retried.</p>" if failed else ""
    PAGE.parent.mkdir(exist_ok=True)
    PAGE.write_text(f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Promoter buying</title>
<style>:root{{color-scheme:light dark}}body{{font:15px system-ui;margin:16px}}div{{overflow-x:auto}}
table{{border-collapse:collapse}}td,th{{border:1px solid #8886;padding:6px 8px;text-align:left}}</style>
<h1>Promoter holding increases</h1><p>New filings as of {NOW:%d %b %Y, %H:%M} IST</p>{warn}
<h2>NSE</h2>{table(["Company", "Promoter", "Mode", "Shares", "Value (₹ lakh)", "Holding after", "Filing"], nse_rows)}
<h2>BSE filings to check (may include sales or pledges)</h2><p>{e(note)}</p>
{table(["Company", "Subject", "Filing"], [[e(c), e(s), a(u)] for c, s, u in other])}""", encoding="utf-8")
    cutoff = f"{NOW - timedelta(days=60):%Y-%m-%d}"
    SEEN.write_text(json.dumps({k: v for k, v in seen.items() if v >= cutoff}))
    names = list(dict.fromkeys(t["symbol"] for t in rows))
    SUMMARY.write_text(f"Promoter buying, {NOW:%d %b}\nNSE companies: {len(names)}\n"
                       f"{', '.join(names[:20])}\nBSE filings to check: {len(other)}\n{note}", encoding="utf-8")
    print(SUMMARY.read_text(encoding="utf-8"))

def send():
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage", timeout=30,
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"],
                            "text": SUMMARY.read_text(encoding="utf-8") +
                                    f"\n{os.environ['PAGE_URL']}?d={NOW:%Y%m%d%H%M}"})
    if not r.ok:
        sys.exit(f"Telegram error: {r.status_code} {r.text}")

if __name__ == "__main__":
    send() if sys.argv[1:] == ["send"] else build()
