"""Finds new openings, scores them and updates site/jobs.json. Uses only Python's standard library."""
import html, json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
JOBS, STATUS = ROOT / "site/jobs.json", ROOT / "site/status.json"
NOW = datetime.now(timezone.utc)
IN_PAKISTAN = []  # every GGGI post in Pakistan, shown in status.json even if it scores low
TODAY = (NOW + timedelta(hours=5)).date().isoformat()  # Pakistan date


def get(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "User-Agent": "habibjobs/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def plain(text):
    text = html.unescape(html.unescape(text or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def when(value):
    try:
        d = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def years_needed(text):
    """Smallest number of years asked for, or None if the text does not say."""
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ten": 10}
    t = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m: str(words[m[1]]), text.lower())
    found = [int(n) for n in re.findall(r"(\d{1,2})\s*(?:\(\d+\)\s*)?(?:\+|-\s*\d+|–\s*\d+|to \d+|or more)?\s*years?[^.;]{0,60}?experience", t)]
    found = [n for n in found if 0 < n <= 20]
    return min(found) if found else None


def score(title, text, years, sec):
    t = f" {title} {text} ".lower()
    hits = lambda words: [w for w in words if w in t]
    deg, ski, foc = hits(CFG["degree_words"]), hits(CFG["skill_words"]), hits(CFG["focus_words"])
    s = [min(28, 12 + 5 * len(deg)),
         14 if years is None else 24 if years <= 2 else 16 if years == 3 else 9 if years == 4 else 3,
         min(20, 3 * len(ski)), min(20, 4 * len(foc))]
    gaps = []
    if years is not None and years > CFG["max_years"]:
        gaps.append(f"Asks for {years} years of experience.")
    lang = [w for w in CFG["other_languages"] if re.search(rf"(fluen\w*|proficien\w*|native|required)[^.;]{{0,40}}\b{w}\b|\b{w}\b[^.;]{{0,25}}(is required|fluen\w*|proficien\w*)", t)]
    if lang:
        gaps.append("May need " + " or ".join(w.title() for w in lang) + ".")
    if re.search(r"(must be|open (only )?to|only) [^.;]{0,30}nationals", t):
        gaps.append("May be limited to certain nationalities.")
    if sec == "intl" and re.search(r"assistant|administrat|procurement|driver", title.lower()):
        gaps.append("Support posts like this are usually hired locally.")
    cap = bool(gaps)
    why = "Matches: " + ", ".join(dict.fromkeys(w.strip() for w in (foc + ski)[:5])) + "." if foc or ski else ""
    gap = " ".join(gaps) or ("Experience needed is not clear. Read the listing." if years is None else f"Asks for {years} year{'s' if years > 1 else ''} of experience.")
    if sec == "intl" and not cap:
        gap += " Check that it is open to people from outside the country."
    return s, cap, why, gap


def listing(key, title, org, place, url, closes, text, years, section):
    if any(w in title.lower() for w in CFG["skip_titles"]):
        return None
    if closes and closes < NOW:
        return None
    s, cap, why, gap = score(title, text, years, section)
    if (min(40, sum(s)) if cap else sum(s)) < CFG["minimum_score"]:
        return None
    return key, dict(sec=section, title=title[:140], org=org, place=place, url=url,
                     closes=closes.isoformat() if closes else None, s=s, cap=cap, pay="", why=why, gap=gap,
                     seen=False, src="auto", added=TODAY)


def section(title, place, kind=""):
    if re.search(r"\bintern(ship)?s?\b|fellow|trainee", (title + " " + kind).lower()):
        return "intern"
    return "local" if "pakistan" in place.lower() or "islamabad" in place.lower() else "intl"


def greenhouse():
    for b in CFG["greenhouse_boards"]:
        IN_PAKISTAN.clear()
        for j in get(f"https://boards-api.greenhouse.io/v1/boards/{b['token']}/jobs?content=true")["jobs"]:
            text, place = plain(j.get("content")), (j.get("location") or {}).get("name", "")
            if "pakistan" in place.lower() or "islamabad" in place.lower():
                IN_PAKISTAN.append(f"{j['title'].strip()} (closes {j.get('application_deadline') or 'not stated'})")
            yield listing(f"gh-{j['id']}", j["title"].strip(), b["org"], place, j["absolute_url"],
                          when(j.get("application_deadline")), text, years_needed(text), section(j["title"], place))


def reliefweb():
    app = os.environ.get("RELIEFWEB_APPNAME", "").strip()
    if not app:
        raise LookupError("waiting for your approved app name")
    level = {"0-2 years": 2, "3-4 years": 3, "5-9 years": 5, "10+ years": 10}
    fields = ["title", "url", "body", "date.closing", "country.name", "source.name", "type.name", "experience.name"]
    pakistan = {"field": "country.name", "value": "Pakistan"}
    early = {"operator": "AND", "conditions": [{"field": "experience.name", "value": "0-2 years"},
                                               {"field": "theme.name", "value": "Climate Change and Environment"}]}
    for flt in (pakistan, early):
        data = get(f"https://api.reliefweb.int/v2/jobs?appname={app}",
                   {"limit": 100, "sort": ["date.created:desc"], "filter": flt, "fields": {"include": fields}})
        for row in data["data"]:
            f, names = row["fields"], lambda k: ", ".join(x["name"] for x in row["fields"].get(k) or [])
            text, place = plain(f.get("body")), names("country")
            years = level.get(names("experience")) or years_needed(text)
            yield listing(f"rw-{row['id']}", f["title"].strip(), names("source"), place, f["url"],
                          when((f.get("date") or {}).get("closing")), text, years, section(f["title"], place, names("type")))


def main():
    jobs = json.loads(JOBS.read_text(encoding="utf-8"))
    same = lambda d: re.sub(r"[^a-z0-9]+", " ", f"{d['title']} {d['org']}".lower()).strip()
    known, added, report = {same(d): k for k, d in jobs.items()}, 0, []
    for name, source in (("GGGI", greenhouse), ("ReliefWeb", reliefweb)):
        try:
            rows = [r for r in source() if r]
            for key, d in rows:
                if key in jobs:
                    jobs[key] = {**d, "added": jobs[key]["added"]}
                elif same(d) in known:  # added by hand: keep its score, use the official link and deadline
                    mine = jobs[known[same(d)]]
                    if not mine["closes"] or mine.get("est") or name == "GGGI":
                        mine.update(closes=d["closes"] or mine["closes"], url=d["url"]); mine.pop("est", None)
                else:
                    jobs[key] = d; known[same(d)] = key; added += 1
            if name == "GGGI":  # the feed is complete, so anything missing from it was withdrawn or no longer fits
                live = {k for k, _ in rows}
                jobs = {k: d for k, d in jobs.items() if not k.startswith("gh-") or k in live}
            report.append({"name": name, "ok": True, "note": f"{len(rows)} matching"})
        except Exception as e:  # one broken source must never wipe or block the rest
            report.append({"name": name, "ok": False, "note": str(e)[:120]})
            print(f"{name}: {e}", file=sys.stderr)
    old = NOW - timedelta(days=30)
    jobs = {k: d for k, d in jobs.items() if not (d.get("src") == "auto" and when(d["closes"]) and when(d["closes"]) < old)}
    JOBS.write_text(json.dumps(jobs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    STATUS.write_text(json.dumps({"at": NOW.isoformat(timespec="seconds"), "added": added, "gggi_pakistan": IN_PAKISTAN, "sources": report}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Added {added}. {report}")


if __name__ == "__main__":
    main()
