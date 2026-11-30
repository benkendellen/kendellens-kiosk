"""Builds data.json for Kendellen's Kiosk from the scout files on OneDrive.

Runs inside GitHub Actions. Each scout file's OneDrive share link is kept in a
GitHub secret (never in this public repo). Stakes and profit/loss are included
and shown on the public site.

Prices: every pick is shown and settled at the price it had when the scout FIRST
flagged it as a KEEP (Ben's rule, 28 Nov). P/L = (price - 1) x stake for a win,
-stake for a loss, 0 for a void; stake is 1 unit when none is given.
"""
import csv, io, json, os, re, sys, urllib.request, urllib.error, http.cookiejar
from datetime import datetime, timezone
from urllib.parse import urlsplit

SCOUTS = [
    ("CF_URL", "Cards & Fouls", "#f5c84b"),
    ("MD_URL", "Matchday", "#60a5fa"),
    ("EARLY_URL", "Early Market", "#c084fc"),
    ("EPL_URL", "EPL Shots", "#34d399"),
    ("RUGBY_URL", "Rugby Points", "#fb923c"),
    ("OVERS_URL", "Overs", "#f472b6"),
]
MAX_SETTLED = 60
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "text/csv,application/json,application/octet-stream,*/*",
}


def _fetch(url):
    # SharePoint "Anyone" links redirect and hand out a cookie on the way;
    # a cookie jar keeps it so the final download isn't refused (403).
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    req = urllib.request.Request(url, headers=BROWSER_HEADERS)
    with opener.open(req, timeout=60) as r:
        return r.read().decode("utf-8-sig", errors="replace")


def _direct_url(url):
    """Turn https://host/:x:/g/personal/<user>/<token>?e=.. into the direct download.aspx form."""
    p = urlsplit(url)
    m = re.match(r"^/:[a-z]:/[a-z]/(personal/[^/]+|sites/[^/]+)/([^/?]+)", p.path)
    if not m:
        return None
    return f"{p.scheme}://{p.netloc}/{m.group(1)}/_layouts/15/download.aspx?share={m.group(2)}"


def download(url):
    url = url.strip()
    tries = [url if "download=1" in url else url + ("&" if "?" in url else "?") + "download=1"]
    direct = _direct_url(url)
    if direct:
        tries.append(direct)
    last = None
    for u in tries:
        try:
            body = _fetch(u)
        except urllib.error.HTTPError as e:
            last = e
            continue
        if body.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            last = RuntimeError("got a web page instead of the file (is the link set to 'Anyone with the link'?)")
            continue
        return body
    raise last


def num(s):
    try:
        return round(float(s), 2)
    except (TypeError, ValueError):
        return None


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9. ]", "", re.sub(r"\(.*?\)", "", str(s).lower()))).strip()


def overs_row(r):
    """Overs Picks writes snake_case columns and the best price across bookmakers."""
    v = r.get("verdict", "").upper()
    return {
        "Date": r.get("run_date", ""), "Fixture": r.get("fixture", ""), "Kick-off": r.get("kickoff", ""),
        "Team / Player": r.get("team_or_match", "") or "Match", "Market": "Goals",
        "Line": f"Over {r['line']}" if r.get("line") else "",
        "Bet365 price": r.get("price", ""), "Book": r.get("bookmaker", ""),
        "Verdict": "KEEP" if v in ("HOLD", "UPGRADE") else v,
        "Result": r.get("result", ""), "P/L": r.get("pl", ""), "Reason": r.get("reason", ""),
    }


def rows_to_picks(text, name, color):
    out = []
    for i, r in enumerate(csv.DictReader(io.StringIO(text))):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        if name == "Overs":
            r = overs_row(r)
        who, market, line = r.get("Team / Player", ""), r.get("Market", ""), r.get("Line", "")
        if name == "Rugby Points":
            who, market = "Match", "Total points"
            line = " ".join(x for x in (r.get("Side", ""), r.get("Line", "")) if x)
        price = num(r.get("Bet365 price") or r.get("Price now") or r.get("Early price") or r.get("Match-day price") or "")
        res = r.get("Result", "").lower()
        result = "won" if res.startswith("won") else "lost" if res.startswith("lost") else "void" if res.startswith(("void", "push")) else ""
        stage = 1 if (name == "Early Market" or "early" in r.get("Run", "").lower()) else 2
        out.append({
            "_key": "|".join([norm(r.get("Fixture", "")), norm(who), norm(market), norm(line)]),
            "_order": (r.get("Date", ""), stage, i),
            "_verdict": r.get("Verdict", "").upper(),
            "scout": name, "color": color,
            "fixture": r.get("Fixture", ""), "kickoff": r.get("Kick-off", ""),
            "who": who, "market": market, "line": line, "price": price,
            "result": result, "reason": r.get("Reason", ""),
            "stake": r.get("Stake", ""), "book": r.get("Book", "") or "Bet365",
            "pl": num(r.get("P/L") or r.get("P/L (1u)") or ""),
        })
    return out


def settle_at(price, stake, result):
    try:
        st = float(stake) if stake not in ("", None) else 1.0
    except ValueError:
        st = 1.0
    if result == "won" and price is not None:
        return round((price - 1) * st, 2)
    if result == "lost":
        return round(-st, 2)
    if result == "void":
        return 0.0
    return None


def main():
    all_rows, problems = [], []
    for env, name, color in SCOUTS:
        url = os.environ.get(env, "")
        if not url:
            continue
        try:
            all_rows += rows_to_picks(download(url), name, color)
        except Exception as e:
            problems.append(f"{name}: {e}")

    # One row per pick: the latest verdict wins (later date, then match-day over early, then later row).
    latest, first_keep = {}, {}
    for p in all_rows:
        k = p["_key"]
        if k not in latest or p["_order"] > latest[k]["_order"]:
            latest[k] = p
        if p["_verdict"] == "KEEP" and p["price"] is not None:
            if k not in first_keep or p["_order"] < first_keep[k]["_order"]:
                first_keep[k] = p

    keeps = []
    for k, p in latest.items():
        if p["_verdict"] != "KEEP":
            continue
        # Result can sit on any row of the pick; take the latest one that has it.
        rows = sorted([r for r in all_rows if r["_key"] == k], key=lambda r: r["_order"])
        settled_rows = [r for r in rows if r["result"]]
        if settled_rows and not p["result"]:
            p = dict(p, result=settled_rows[-1]["result"])
        # Price lock: first flagged KEEP price (and its bookmaker and stake).
        fk = first_keep.get(k)
        if fk:
            p = dict(p, price=fk["price"], book=fk["book"], stake=fk["stake"] or p["stake"])
        if p["result"]:
            p["pl"] = settle_at(p["price"], p["stake"], p["result"])
        keeps.append(p)

    upcoming = sorted([p for p in keeps if not p["result"]], key=lambda p: p["kickoff"])
    settled = sorted([p for p in keeps if p["result"]], key=lambda p: p["kickoff"], reverse=True)[:MAX_SETTLED]
    picks = [{k: v for k, v in p.items() if not k.startswith("_")} for p in upcoming + settled]

    # Keep the last good picks for any scout whose download failed this time.
    try:
        with open("data.json", encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        old = {}
    failed = {p.split(":")[0] for p in problems}
    if failed:
        kept = [p for p in old.get("picks", []) if p.get("scout") in failed]
        up = sorted([p for p in picks if not p["result"]] + [p for p in kept if not p.get("result")], key=lambda p: p["kickoff"])
        st = sorted([p for p in picks if p["result"]] + [p for p in kept if p.get("result")], key=lambda p: p["kickoff"], reverse=True)[:MAX_SETTLED]
        picks = up + st

    # News: keep the last good copy if it can't be read.
    news = old.get("news", {"updatedAt": "", "fixtures": []})
    news_url = os.environ.get("NEWS_URL", "")
    if news_url:
        try:
            news = json.loads(download(news_url))
        except Exception as e:
            problems.append(f"News: {e}")

    data = {"updatedAt": old.get("updatedAt", ""), "picks": picks, "news": news}
    if data["picks"] != old.get("picks") or data["news"] != old.get("news") or not data["updatedAt"]:
        data["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open("data.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        print(f"data.json updated: {len(picks)} picks")
    else:
        print("No changes.")

    for p in problems:
        print("WARNING:", p, file=sys.stderr)


if __name__ == "__main__":
    main()
