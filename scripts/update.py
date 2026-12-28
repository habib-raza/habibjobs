"""Finds new openings, scores them and updates site/jobs.json. Uses only Python's standard library."""
import html, json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
JOBS, STATUS = ROOT / "site/jobs.json", ROOT / "site/status.json"
NOW = datetime.now(timezone.utc)
IN_PAKISTAN = []  # every GGGI post in Pakistan, shown in status.json even if it scores low
LEFT_OUT = []  # jobs that were found but do not pass the rules, with the reason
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
    """Years of experience asked for from someone with a master's, or None if the text does not say."""
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    t = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m: str(words[m[1]]), text.lower())
    found, masters = [], []
    for m in re.finditer(r"(\d{1,2})\s*(?:\(\d+\)\s*)?(?:\+|-\s*\d+|–\s*\d+|to \d+|or more)?\s*(?:\+\s*)?years?\b", t):
        n, after, before = int(m[1]), t[m.end():m.end() + 90], t[max(0, m.start() - 110):m.start()]
        near = re.split(r"[;•]|\.\s", after)[0]
        if not 0 < n <= 15 or re.match(r"\s*(of age|old)\b", after) or not ("experience" in near or "experience" in before[-40:]):
            continue
        degrees = re.findall(r"master|advanced (?:university )?degree|bachelor|first[- ]level|university degree", re.split(r"[;•]|\.\s", before)[-1])
        (masters if degrees and degrees[-1][:3] in ("mas", "adv") else found).append(n)
    if masters:
        return max(masters)
    return max(found) if found else None  # the longest one, so "5 years, 2 of them in research" counts as 5


def has(words, text):
    return [w for w in words if re.search(rf"(?<!\w){re.escape(w)}", text)]


def interests(title, text):
    """The person's interests that a job matches: those in the title first, then those the text mentions most."""
    title, text, rank = title.lower(), text.lower(), {}
    for name, words in CFG["interests"].items():
        in_title = len(has(words, title))
        count = sum(text.count(w) for w in has(words, text))
        if in_title or count >= 2:
            rank[name] = (in_title > 0, count)
    return sorted(rank, key=rank.get, reverse=True)


LOCAL_ONLY = [r"country scale", r"\bnational(?:'s)? salary scale", r"\bnational position\b", r"not include relocation", r"no relocation",
              r"local(?:ly)?[- ](?:recruit|hire|based contract)", r"\bnationals? only\b", r"only (?:open )?(?:to|for) \w+ (?:nationals|citizens)",
              r"must (?:be|hold)[^.;]{0,30}\b(?:national|citizen|nationality|citizenship)\b(?![^.;]{0,40}\bmember)", r"nationals? of (?:the )?(?:host|duty)",
              r"(?:right|authori[sz]ation|authori[sz]ed|eligible|permit) to (?:live and )?work in", r"\bnpsa\b", r"\bno-?[abcd]\b(?= |,|\))",
              r"\bnational (?:officer|consultant|professional officer)", r"\b\w+ national with a\b"]
EVERYONE = [r"international scale", r"(?:all|any) nationalit(?:y|ies)", r"any nationality", r"internationally recruited", r"international recruitment",
            r"international(?:ly)? (?:professional|competitive)", r"nationals of (?:all|developing|member)", r"\bipsa\b", r"relocation (?:benefits|allowance|grant)",
            r"visa (?:support|sponsorship)"]


def open_to_all(title, text, place):
    """True, False, or None when the listing does not say. Local-only wording always wins."""
    t = f" {title} {text} ".lower()
    if any(re.search(p, t) for p in LOCAL_ONLY):
        return False
    if any(re.search(p, t) for p in EVERYONE) or re.search(r"remote|home[- ]based|worldwide", place.lower()):
        return True
    return None


def languages(text):
    return [w for w in CFG["other_languages"] if re.search(rf"(fluen\w*|proficien\w*|native|required|command of)[^.;]{{0,40}}\b{w}\b|\b{w}\b[^.;]{{0,25}}(is required|fluen\w*|proficien\w*)", text.lower())]


def score(title, text, years, sec, topics):
    t = f" {title} {text} ".lower()
    hits = lambda words: [w for w in words if w in t]
    deg, ski, foc = hits(CFG["degree_words"]), hits(CFG["skill_words"]), hits(CFG["focus_words"])
    s = [min(28, 12 + 5 * len(deg)),
         14 if years is None else 24,
         min(20, 3 * len(ski)), min(20, 4 * len(foc))]
    gaps = []
    lang = languages(text)
    if lang:
        gaps.append("May need " + " or ".join(w.title() for w in lang) + ".")
    if re.search(r"(must be|open (only )?to|only) [^.;]{0,30}nationals", t):
        gaps.append("May be limited to certain nationalities.")
    cap = bool(gaps)
    why = "Matches your interests: " + ", ".join(topics[:3]) + "."
    gap = " ".join(gaps) or ("Experience needed is not clear. Read the listing." if years is None else f"Asks for {years} year{'s' if years > 1 else ''} of experience.")
    return s, cap, why, gap


def reason_out(title, place, text, years, sec, topics):
    """Why a job does not belong on the site, or None if it does."""
    words = lambda key: any(re.search(rf"\b{re.escape(w)}s?\b", title.lower()) for w in CFG[key])
    if words("technical_finance_titles"):
        return "technical finance"
    if words("skip_titles"):
        return "senior or support post"
    if years is not None and years > CFG["max_years"]:
        return f"asks for {years} years"
    if not topics:
        return "not one of your interests"
    if sec == "intl":
        everyone = open_to_all(title, text, place)
        if not everyone:
            return "for locals" if everyone is False else "does not say it is open to everyone"
        if languages(text):
            return "needs " + " or ".join(w.title() for w in languages(text))
    return None


def listing(key, title, org, place, url, closes, text, years, section):
    if closes and closes < NOW:
        return None
    topics = interests(title, text)
    out = reason_out(title, place, text, years, section, topics)
    if not out:
        s, cap, why, gap = score(title, text, years, section, topics)
        if (min(40, sum(s)) if cap else sum(s)) >= CFG["minimum_score"]:
            return key, dict(sec=section, title=title[:140], org=org, place=place, url=url,
                             closes=closes.isoformat() if closes else None, s=s, cap=cap, pay="", why=why, gap=gap,
                             seen=False, src="auto", added=TODAY)
        out = "low score"
    LEFT_OUT.append(f"{title[:90]}, {place}: {out}")
    return None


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
                for k, d in jobs.items():  # kept but marked, so it still shows for someone who applied
                    if k.startswith("gh-") and k not in live:
                        d["out"] = True
            report.append({"name": name, "ok": True, "note": f"{len(rows)} matching"})
        except Exception as e:  # one broken source must never wipe or block the rest
            report.append({"name": name, "ok": False, "note": str(e)[:120]})
            print(f"{name}: {e}", file=sys.stderr)
    old = NOW - timedelta(days=365)
    jobs = {k: d for k, d in jobs.items() if not (d.get("src") == "auto" and when(d["closes"]) and when(d["closes"]) < old)}
    JOBS.write_text(json.dumps(jobs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    STATUS.write_text(json.dumps({"at": NOW.isoformat(timespec="seconds"), "added": added, "gggi_pakistan": IN_PAKISTAN, "sources": report, "left_out": LEFT_OUT}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Added {added}. {report}")


if __name__ == "__main__":
    main()
