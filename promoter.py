"""Daily promoter buying report (NSE + BSE).  `python promoter.py` builds, `python promoter.py send` notifies."""
import html, json, os, sys, time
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
    mode = t.get("mode", "").lower().replace("-", " ")
    if any(w in mode for w in ("inter se", "pledge", "encumb", "gift")):
        return False                    # no new promoter group holding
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
    from bse import BSE
    with BSE(download_folder=".") as b:     # the library's connection settings, which BSE accepts
        r = b.session.get("https://api.bseindia.com/BseIndiaAPI/api/getCorp_Regulation_ng/w", timeout=60,
                          params={"scripCode": "", "Regulation": "", "fromDT": f"{FROM:%Y%m%d}",
                                  "ToDate": f"{NOW:%Y%m%d}", "Isdefault": "2"})
    r.raise_for_status()
    rows = []
    for d in r.json()["Table"]:
        get = lambda k: str(d.get(k) or "").strip()
        t = {"company": get("Companyname"), "symbol": get("Fld_ScripCode"), "person": get("Fld_PromoterName"),
             "category": get("Fld_PersonCatgName"), "type": get("Fld_TransactionType"),
             "mode": get("ModeOfAquisation"), "qty": get("Fld_SecurityNo"), "value": get("Fld_SecurityValue"),
             "before": get("Fld_SecurityNoPrior"), "after": get("Fld_SecurityNoPost"),
             "pct": get("Fld_PercentofShareholdingPost"),
             "link": "https://www.bseindia.com" + get("xbrlurl") if get("xbrlurl") else ""}
        key = f"bse:{get('Fld_ID')}:{t['person']}:{t['qty']}:{t['after']}"
        if key in seen or get("Fld_SecurityTypeName").lower() != "equity" or not is_increase(t):
            continue
        seen[key] = f"{NOW:%Y-%m-%d}"
        rows.append(t)
    return rows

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
    on_nse = {(num(t.get("qty")), num(t.get("after"))) for t in rows}
    other = [t for t in other if (num(t["qty"]), num(t["after"])) not in on_nse]   # same trade on both
    order = lambda t: (t.get("mode") != "Market Purchase", -num(t.get("value")))
    rows.sort(key=order)
    other.sort(key=order)
    e = html.escape
    def cells(t, scale):
        return [e(t["company"]) + f" ({e(t['symbol'])})" + (" – revised" if t.get("revised") else ""),
                e(t.get("person", "")), e(t.get("mode", "")), f"{num(t.get('qty')):,.0f}",
                f"{num(t.get('value')) / 1e5:,.2f}", f"{num(t.get('pct')) * scale:.2f}%", a(t["link"])]
    head = ["Company", "Promoter", "Mode", "Shares", "Value (₹ lakh)", "Holding after", "Filing"]
    warn = f"<p>{failed} NSE filings could not be read and will be retried.</p>" if failed else ""
    PAGE.parent.mkdir(exist_ok=True)
    PAGE.write_text(f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Promoter buying</title>
<style>:root{{color-scheme:light dark}}body{{font:15px system-ui;margin:16px}}div{{overflow-x:auto}}
table{{border-collapse:collapse}}td,th{{border:1px solid #8886;padding:6px 8px;text-align:left}}</style>
<h1>Promoter holding increases</h1><p>New filings as of {NOW:%d %b %Y, %H:%M} IST</p>{warn}
<h2>NSE</h2>{table(head, [cells(t, 100) for t in rows])}
<h2>BSE</h2><p>{e(note)}</p>{table(head, [cells(t, 1) for t in other])}""", encoding="utf-8")
    cutoff = f"{NOW - timedelta(days=60):%Y-%m-%d}"
    SEEN.write_text(json.dumps({k: v for k, v in seen.items() if v >= cutoff}))
    text = f"Promoter buying, {NOW:%d %b}\n"
    for label, found in (("NSE", rows), ("BSE", other)):
        names = list(dict.fromkeys(t["symbol" if label == "NSE" else "company"] for t in found))
        text += f"{label} companies: {len(names)}\n{', '.join(names[:20])}\n"
    SUMMARY.write_text(text + note, encoding="utf-8")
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
