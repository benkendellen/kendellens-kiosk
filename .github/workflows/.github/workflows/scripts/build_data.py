"""Builds data.json for Kendellen's Kiosk from the scout files on OneDrive.

Runs inside GitHub Actions. Each scout file's OneDrive share link is kept in a
GitHub secret (never in this public repo). Stakes and profit/loss are included
and shown on the public site.
"""
import csv, io, json, os, re, sys, urllib.request
from datetime import datetime, timezone

SCOUTS = [
    ("CF_URL", "Cards & Fouls", "#f5c84b"),
    ("MD_URL", "Matchday", "#60a5fa"),
    ("EARLY_URL", "Early Market", "#c084fc"),
    ("EPL_URL", "EPL Shots", "#34d399"),
    ("RUGBY_URL", "Rugby Points", "#fb923c"),
]
MAX_SETTLED = 60


def download(url):
    url = url.strip()
    if "download=1" not in url:
        url += ("&" if "?" in url else "?") + "download=1"
    req = urllib.request.Request(url, headers={"User-Agent": "kendellens-kiosk"})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read().decode("utf-8-sig", errors="replace")
    if body.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        raise RuntimeError("got a web page instead of the file (is the link set to 'Anyone with the link'?)")
    return body


def num(s):
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9. ]", "", re.sub(r"\(.*?\)", "", str(s).lower()))).strip()


def rows_to_picks(text, name, color):
    out = []
    for i, r in enumerate(csv.DictReader(io.StringIO(text))):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        who, market, line = r.get("Team / Player", ""), r.get("Market", ""), r.get("Line", "")
        if name == "Rugby Points":
            who, market = "Match", "Total points"
            line = " ".join(x for x in (r.get("Side", ""), r.get("Line", "")) if x)
        price = r.get("Bet365 price") or r.get("Match-day price") or r.get("Early price") or ""
        try:
            price = round(float(price), 2)
        except ValueError:
            price = None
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
            "stake": r.get("Stake", ""), "pl": num(r.get("P/L") or r.get("P/L (1u)") or ""),
        })
    return out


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
    latest = {}
    for p in all_rows:
        if p["_key"] not in latest or p["_order"] > latest[p["_key"]]["_order"]:
            latest[p["_key"]] = p
    keeps = [p for p in latest.values() if p["_verdict"] == "KEEP"]
    upcoming = sorted([p for p in keeps if not p["result"]], key=lambda p: p["kickoff"])
    settled = sorted([p for p in keeps if p["result"]], key=lambda p: p["kickoff"], reverse=True)[:MAX_SETTLED]
    picks = [{k: v for k, v in p.items() if not k.startswith("_")} for p in upcoming + settled]

    # Keep the previous file's data if this run couldn't read anything new.
    old = {}
    if os.path.exists("data.json"):
        try:
            old = json.load(open("data.json", encoding="utf-8"))
        except Exception:
            old = {}
    if not picks and old.get("picks"):
        picks = old["picks"]

    news = old.get("news") or {"updatedAt": "", "fixtures": []}
    if os.environ.get("NEWS_URL"):
        try:
            txt = download(os.environ["NEWS_URL"])
            n = json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
            if isinstance(n.get("fixtures"), list):
                news = n
        except Exception as e:
            problems.append(f"News: {e}")

    new = {"picks": picks, "news": news}
    if {"picks": old.get("picks"), "news": old.get("news")} == new:
        print("No changes.")
    else:
        new = {"updatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"), **new}
        with open("data.json", "w", encoding="utf-8") as f:
            json.dump(new, f, ensure_ascii=False, indent=1)
        print(f"Wrote data.json: {len(upcoming)} upcoming, {len(settled)} settled, {len(news.get('fixtures', []))} news fixtures.")
    for p in problems:
        print("WARNING:", p)
    if problems and not picks:
        sys.exit(1)


if __name__ == "__main__":
    main()
