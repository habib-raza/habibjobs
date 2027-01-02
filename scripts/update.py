"""Finds new openings, checks them, scores them and updates site/jobs.json. Uses only Python's standard library."""
import json, re, signal, sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sources
from sources import in_pakistan, when

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
JOBS, STATUS = ROOT / "site/jobs.json", ROOT / "site/status.json"
NOW = datetime.now(timezone.utc)
TODAY = (NOW + timedelta(hours=5)).date().isoformat()  # Pakistan date


def years_needed(text):
    """Years of experience asked for from someone with a master's, or None if the text does not say."""
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    t = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m: str(words[m[1]]), text.lower())
    t = re.sub(r"(\d) \(for [^)]*\)", r"\1", t)  # "3-5 (for Associate) or 5-6 (for Officer) years"
    found, masters = [], []
    for m in re.finditer(r"(\d{1,2})\s*(?:\(\d+\)\s*)?(?:\+|-\s*\d+|–\s*\d+|to \d+|or more)?\s*(?:\+\s*)?years?\b", t):
        n, after, before = int(m[1]), t[m.end():m.end() + 90], t[max(0, m.start() - 280):m.start()]
        near = re.split(r"[;•]|\.\s", after)[0]
        if re.search(r"(?:up to|max(?:imum)?(?: of)?|at most|no more than) $", t[:m.start()]):
            n = 0  # "a master's plus maximum 2 years of experience" is a limit, not a demand
        if not 0 <= n <= 15 or re.match(r"\s*(of age|old)\b", after) or not ("experience" in near or "experience" in before[-40:]):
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
        if in_title or count >= 3:
            rank[name] = (in_title > 0, count)
    return sorted(rank, key=rank.get, reverse=True)


def text_hits(text):
    """How often a text mentions any of the interests, to tell a real match from a passing mention."""
    return sum(text.lower().count(w) for words in CFG["interests"].values() for w in words)


LOCAL_ONLY = [r"country scale", r"\bnational(?:'s)? salary scale", r"\bnational position\b", r"not include relocation", r"no relocation",
              r"local(?:ly)?[- ](?:recruit|hire|based contract)", r"\bnationals? only\b", r"only (?:open )?(?:to|for) \w+ (?:nationals|citizens)",
              r"must (?:be|hold)[^.;]{0,30}\b(?:national|citizen|nationality|citizenship)\b(?![^.;]{0,40}\bmember)", r"nationals? of (?:the )?(?:host|duty)",
              r"(?:right|authori[sz]ation|authori[sz]ed|eligible|permit) to (?:live and )?work in", r"\bnpsa\b", r"\bno-?[abcd]\b(?= |,|\))",
              r"\bnational (?:officer|consultant|professional officer)", r"\b\w+ national with a\b", r"national (?:personnel service|psa\b)",
              r"nationals? (?:applicants?|candidates?) only", r"(?:open|only) (?:for|to) nationals", r"pre-selected by", r"\((?:national|local)[^)]*only\)",
              r"(?:already|currently) (?:be )?(?:based|residing|living) in", r"\blocal consultant"]
EVERYONE = [r"international scale", r"(?:all|any) nationalit(?:y|ies)", r"any nationality", r"internationally recruited", r"international recruitment",
            r"international(?:ly)? (?:professional|competitive)", r"nationals of (?:all|developing|member)", r"\bipsa\b", r"relocation (?:benefits|allowance|grant)",
            r"visa (?:support|sponsorship)"]


def open_to_all(title, text, place, everyone=None):
    """True, False, or None when the listing does not say. Local-only wording always wins.
    everyone is what the grade says: a UN "P" post is hired worldwide, a "G" or "NO" post locally."""
    if everyone is not None:
        return everyone and not re.search(r"pre-selected by|nationals? only|only (?:open )?to nationals|(?:for )?national applicants|local post for|\blocal consultant|\bnational consultant", f"{title} {text}".lower())
    t = f" {title} {text} ".lower()
    if any(re.search(p, t) for p in LOCAL_ONLY):
        return False
    if any(re.search(p, t) for p in EVERYONE) or re.search(r"remote|home[- ]based|worldwide", place.lower()):
        return True
    return None


def languages(text):
    """Languages the job needs, other than English. Ones that are only an advantage do not count."""
    t, need = text.lower(), []
    for w in CFG["other_languages"]:
        for m in re.finditer(rf"\b{w}\b", t):
            before, after = re.split(r"[.;:]", t[:m.start()][-70:])[-1], re.split(r"[.;:]", t[m.end():][:80])[0]
            wanted = re.search(r"fluen|proficien|native|required|command of|mandatory|working knowledge", before) or re.search(r"is required|are required|fluen|proficien|mandatory", after)
            if wanted and not re.search(r"advantage|desirable|asset|prefer|\bor\b|official|working languages|plus\b|beneficial", before + after):
                need.append(w)
                break
    return need


SCAM = [r"registration fee", r"refundable deposit", r"security deposit", r"guaranteed (?:job|visa)", r"visa on arrival job", r"earn (?:up to )?(?:rs|pkr|\$|usd)[^.;]{0,20}(?:daily|per day|a day)",
        r"no interview", r"(?:pay|send|transfer)[^.;]{0,40}(?:easypaisa|jazzcash|western union)", r"investment required", r"telegram", r"agent fee", r"processing fee"]


def looks_wrong(j):
    """First check that a post is genuine: a named employer, a real link and deadline, and no signs of a scam."""
    text = re.sub(r"[^.;]*(?:not|never) (?:charge|ask)[^.;]*", " ", f"{j['title']} {j['text']}".lower())  # "we do not charge a fee" is no warning sign
    if not j["url"].startswith("https://") or not j["title"].strip():
        return "no proper link"
    if re.search(r"(?i)^(?:a |an |the )?(?:reputed |leading |private |multinational |government |public sector )*(?:company|organi[sz]ation|firm|limited|department)$", j["org"].strip()):
        return "the employer is not named"
    signs = SCAM if j.get("sec") != "govt" else [p for p in SCAM if not p.endswith("fee")]  # test agencies charge a real fee
    sign = next((m[0] for p in signs for m in [re.search(p, text)] if m), None)
    if sign:
        return f"looks like a scam ({sign})"
    if j["closes"] and j["closes"] > NOW + timedelta(days=400):
        return "deadline looks wrong"
    if j.get("via", "").startswith("BrightSpyre") and not j["closes"]:
        return "no deadline"
    return None


def degree_fit(j):
    """(fits, degrees) for a government job: does it accept one of the person's degrees?"""
    if j.get("degrees"):  # the employer's own list
        fits = [d for d in j["degrees"] if re.search(CFG["my_degrees"], d.lower())]
        return bool(fits), fits
    t = j["text"].lower()
    named = [m[0] for m in re.finditer(CFG["my_degrees"] + "|" + CFG["my_degree_fields"], t)]
    if re.search(r"(?i)lecturer|teacher", j["title"]) and not re.search(r"business administration|public policy|management sciences|\bbba\b", t):
        return False, []
    level = re.search(r"bachelor|master|graduat|16[- ]years?|sixteen years|\bbs\b|\bbba\b|\bmba\b|\bm\.?a\b|degree|14[- ]years?", t)
    return bool(level and named), named


LOWER_POST = r"\bjunior\b|\bassistants?\b(?! (?:director|manager|commissioner|professor|registrar|controller|vice|chief|secretary|economist|collector|accounts officer|executive))|superintendent|supervisor|inspector|accountant|cashier|teller"
OFFICER_POST = r"officer|manager|director|analyst|specialist|economist|expert|consultant|research|coordinator|executive|commissioner|registrar|controller|vice president|secretary|lecturer"


def grade_17(j):
    """Is a government job at BPS-17 level or above? True, False, or "no grade" for an officer post that does not name one."""
    words = f"{j['title']} ; {j.get('grade') or ''}"
    if re.search(r"\bMP[- ]*(?:[Ss]cale|I)", words):
        return True  # management scales are above BPS-20
    for scale, lowest in (("BPS", 17), ("BS", 17), ("PPS", 7), ("SPS", 8)):
        grades = [int(n) for n in re.findall(rf"\b{scale}[- ]*(\d{{1,2}})\b", words)]
        if grades:
            return min(grades) >= lowest
    if "State Bank" not in j["org"] and re.search(r"\bOG[- ]*(?:III|IV|V|[3-9])\b", words):
        return False  # OG-II is the bank grade equal to BPS-17, and OG-III is below it
    if "State Bank" not in j["org"] and re.search(r"\b(?:OG[- ]*(?:II?|[12])|AVP|SVP|VP)\b", words):
        return True
    title = j["title"].lower()
    return "no grade" if re.search(OFFICER_POST, title) and not re.search(LOWER_POST, title) else False


def known(j):
    """"world" for a well-known international organisation, "pakistan" for a well-known Pakistani one, or None."""
    if j["key"].split("-")[0] in ("gh", "un", "iom", "undp", "unicef", "unops", "ilo", "aiib", "unw", "asi", "mh", "akrsp"):
        return "world"  # read from the organisation's own site
    for kind, names in (("world", CFG["international_organisations"]), ("pakistan", CFG["known_pakistani_organisations"])):
        if any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", j["org"], 0 if n.isupper() else re.I) for n in names):
            return kind
    return None


def other_province(j):
    """The province a job is reserved for, when that is not the person's own."""
    if j.get("domicile"):
        d = " ".join(j["domicile"]).lower()
        return None if re.search(CFG["domicile_ok"], d) else ", ".join(j["domicile"])[:80]
    commission = re.search(r"(?i)\b(punjab|sindh|balochistan|azad jammu|ajk)\b.*(public service commission|police)|\b(ppsc|spsc|bpsc)\b", f"{j['org']} {j['title']}")
    if commission:
        return (commission[1] or commission[3]).title()
    t = j["text"].lower()
    near = " ".join(t[max(0, m.start() - 80):m.end() + 120] for m in re.finditer(r"domicile", t))
    found = re.findall(r"punjab|sindh|balochistan|gilgit|azad jammu|islamabad capital", near)
    return ", ".join(dict.fromkeys(f.title() for f in found)) if found and not re.search(CFG["domicile_ok"], near) else None


def score(title, text, years, sec, topics, fits=()):
    t = f" {title} {text} ".lower()
    hits = lambda words: [w for w in words if w in t]
    deg, ski, foc = hits(CFG["degree_words"]), hits(CFG["skill_words"]), hits(CFG["focus_words"])
    s = [27 if fits else min(28, 12 + 5 * len(deg)), 14 if years is None else 24, min(20, 3 * len(ski)), min(20, 4 * len(foc))]
    gaps = []
    lang = languages(text)
    if lang:
        gaps.append("May need " + " and ".join(w.title() for w in lang) + ".")
    if sec not in ("govt", "local") and re.search(r"(must be|open (only )?to|only) [^.;]{0,30}nationals", t):
        gaps.append("May be limited to certain nationalities.")
    cap = bool(gaps)
    why = "Matches your interests: " + ", ".join(topics[:3]) + "." if topics else ""
    gap = " ".join(gaps) or ("Experience needed is not clear. Read the listing." if years is None else "No experience needed." if years == 0 else f"Asks for {years} year{'s' if years > 1 else ''} of experience.")
    return s, cap, why, gap


def skip(title, govt=False):
    """Support, senior and unrelated posts, judged by the title alone."""
    title = re.sub("social security|education cannot wait|(?:ongoing|continuous) recruitment", "", title.lower())  # not a security, education or recruitment job
    lists = ("govt_skip_titles",) if govt else ("skip_titles", "technical_finance_titles", "other_professions")
    if re.search(r"\b(?:programme|program|project|meal|m&e|monitoring|grants?|research|policy|reporting|documentation) (?:officer|associate|assistant|coordinator|analyst)\b", title):
        lists = lists[:2]  # a programme officer for education or health is still a programme officer
    return next((k for k in lists if any(re.search(rf"\b{re.escape(w)}s?\b", title) for w in CFG[k])), None)


def govt_skip(title):
    return skip(title, True)


INTERNATIONAL = {"un", "iom", "undp", "unw", "unicef", "unops", "ilo", "asi", "uv", "rw", "mh", "akrsp", "kdz", "rspn"}  # in Pakistan, their jobs are shown for any subject that fits the degrees
WORDS = {"technical_finance_titles": "technical finance", "skip_titles": "senior or support post", "other_professions": "another profession", "govt_skip_titles": "not a graduate post"}


def reason_out(j, sec, years, topics):
    """Why a job does not belong on the site, or None if it does."""
    if j["closes"] and j["closes"] < NOW:
        return "closed"
    out = looks_wrong(j) or WORDS.get(skip(j["title"], sec == "govt"))
    if out:
        return out
    if years is not None and years > (CFG["max_years_international"] if sec == "intl" else CFG["max_years"]):
        return f"asks for {years} years"
    if sec == "govt" and not grade_17(j) and j["key"].split("-")[0] not in ("fpsc", "kppsc"):  # those two are read by grade already
        return "below BPS-17"
    if j.get("notice"):
        return None
    if sec == "govt":  # any subject is fine here, as long as the degree and the province fit
        if other_province(j):
            return "reserved for " + other_province(j)
        return None if degree_fit(j)[0] else "your degree is not accepted or not named"
    ours = in_pakistan(j["place"]) and j["key"].split("-")[0] in INTERNATIONAL and has(CFG["degree_words"], j["text"].lower())
    if not topics and not ours:
        return "not one of your interests"
    if sec == "phd":
        t = j["text"].lower()
        if not re.search(r"(?i)polic|econom|financ|governance|energy transition|climate justice|social protection|sustainable development|public administration", j["title"]) or sum(t.count(w) for w in ("economi", "public policy", "social science", "development studies", "finance", "policy")) < 5:
            return "another subject"
        if re.search(r"(?:uk|home)[^.;]{0,30}(?:students|applicants|candidates|fee[- ]status)? only|only (?:open|available) to (?:uk|home)|open to (?:uk|home) (?:students|applicants)(?! and)", t):
            return "UK students only"
        if not re.search(r"fully[- ]funded|stipend|studentship|scholarship|salary", t):
            return "no funding"
        return None
    if len(topics) == 1 and not ours and not interests(j["title"], "") and text_hits(j["text"]) < 6:
        return "not one of your interests"
    if sec in ("intl", "local") and not known(j):
        return "not a well-known organisation"
    if sec == "intl" and years is None:
        return "does not state the experience"
    if sec == "local" or j.get("sec") == "local" or in_pakistan(j["place"]):
        return None
    everyone = open_to_all(j["title"], j["text"], j["place"], j.get("everyone"))
    if not everyone:
        return "for locals" if everyone is False else "does not say it is open to everyone"
    return "needs " + " and ".join(w.title() for w in languages(j["text"])) if languages(j["text"]) else None


def section(j):
    if j.get("sec") in ("govt", "phd", "intern"):
        return j["sec"]
    if re.search(r"\bintern(ship)?s?\b|fellow|trainee", j["title"].lower()):
        return "intern"
    return "local" if j.get("sec") == "local" or in_pakistan(j["place"]) else "intl"


RECENT = {"UN Careers": "year", "UNDP": "year", "UNICEF careers": "two years", "UNOPS careers": "two years"}  # how recently an intern must have graduated


def listing(j):
    """(what goes on the site, None) or (None, why it was left out)."""
    sec, text = section(j), j["text"]
    years = max((y for y in (j.get("years"), years_needed(text)) if y is not None), default=None)
    if years is None and re.search(r"fresh (?:and [a-z]+ )?graduates|no (?:prior |previous )?experience (?:is )?(?:needed|required)|freshers", text.lower()):
        years = 0
    topics = interests(j["title"], text)
    if sec == "intern" and years is None:
        years = 0
    out = reason_out(j, sec, years, topics)
    if out:
        return None, out
    fits = degree_fit(j)[1] if sec == "govt" else []
    s, cap, why, gap = score(j["title"], text, years, sec, topics, fits)
    if sec == "govt":
        s[3] = s[3] if topics else min(s[3], 4)
        named = list(dict.fromkeys(f.upper() if len(f) < 5 else f for f in (x.strip(" ,").replace("commerce, ", "") for x in fits)))[:3]
        why = f"Accepts your degree ({', '.join(named)}). {why}".strip()
        if j.get("notice"):
            why, gap = "New advert on the official site.", "The daily search cannot read these posts. Open the advert, look only at posts of BPS-17 or above, and check the degree, experience, age limit and deadline."
        elif grade_17(j) == "no grade":
            gap += " The advert gives no BPS grade. This is an officer post, so confirm its grade."
        age = j.get("age") or (re.search(r"(?i)(?:maximum age|age limit|max(?:imum)?\.? age)[^.]{0,70}?(\d{2})", text) or [None, None])[1]
        extra = [f"Age limit: {age}{'' if 'year' in str(age) else ' years'}." if age else "",
                 "Check the domicile rules." if re.search(r"(?i)\b(punjab|sindh|balochistan)\b", j["org"]) else ""]
        gap = " ".join([gap] + [x for x in extra if x])
    if sec == "phd":
        gap = "Check the fees and funding for international students, and the entry grades."
    if sec == "local" and not why:
        why = "A job in Pakistan with an international organisation, and it accepts a degree close to yours."
    if j.get("sec") == "intern" and j.get("via") in ("unvacancies.org", "ReliefWeb"):
        gap = "Internships are usually for students and recent graduates. Check the exact rule in the listing."
    if j.get("sec") == "intern" and j.get("via") in RECENT:
        gap = f"You must be enrolled, or have graduated within the last {RECENT[j['via']]}. Check the exact rule in the listing."
    limit = re.search(r"(?i)master[^;•]{0,300}?(?:maximum|up to|at most|no more than) (?:of )?(1|2|one|two) years?[^;•.]{0,30}experience", text)
    if limit and sec != "govt":
        gap = f"{gap} Only for people with up to {limit[1].lower()} years of experience after a master's, so check that you are not over the limit.".replace("No experience needed. ", "")
    if j.get("note"):
        gap = f"{gap} {j['note']}"
        if "years of experience" in j["note"] or "year of experience" in j["note"]:
            gap = gap.replace("No experience needed. It also requires", "It requires")
    if not j["closes"] and not j.get("notice"):
        gap += " No deadline is given, so apply early."
    low = (min(40, sum(s)) if cap else sum(s)) < CFG["minimum_score"]
    if low and sec != "govt" and topics and not interests(j["title"], ""):
        return None, "low score"
    if sec == "govt":
        cap = False
    return dict(sec=sec, title=j["title"][:140], org=j["org"][:120], place=j["place"][:90], url=j["url"], closes=j["closes"].isoformat() if j["closes"] else None,
                s=None if j.get("notice") else s, cap=cap, pay=j.get("pay", ""), why=why, gap=gap, via=j.get("via", ""), seen=False, src="auto", added=TODAY, **({"world": True} if sec == "local" and known(j) == "world" else {})), None


SOURCES = [  # official sites first, so that they win when the same job is found twice
    ("GGGI", "gh", sources.gggi), ("UN Careers", "un", sources.un_careers), ("IOM", "iom", lambda: sources.iom(skip)), ("UNDP", "undp", lambda: sources.undp(skip)),
    ("UNICEF", "unicef", lambda: sources.unicef(skip)), ("UNOPS", "unops", lambda: sources.unops(skip)), ("ILO", "ilo", lambda: sources.successfactors("jobs.ilo.org", "ILO", "ilo", skip)),
    ("AIIB", "aiib", lambda: sources.successfactors("jobs.aiib.org", "AIIB", "aiib", skip)), ("National Jobs Portal", "njp", lambda: sources.njp(govt_skip)), ("FPSC", "fpsc", lambda: sources.fpsc(govt_skip)),
    ("KP Public Service Commission", "kppsc", lambda: sources.kppsc(govt_skip)), ("ETEA", "etea", lambda: sources.etea(govt_skip)), ("BrightSpyre", "bs", lambda: sources.brightspyre(skip)),
    ("UN Women", "unw", lambda: sources.unwomen(skip)), ("Adam Smith International", "asi", lambda: sources.adamsmith(skip)),
    ("RSPN", "rspn", lambda: sources.rspn(skip)), ("AKRSP", "akrsp", lambda: sources.akrsp(skip)), ("Karandaaz", "kdz", lambda: sources.karandaaz(skip)), ("Muslim Hands", "mh", lambda: sources.muslim_hands(skip)), ("State Bank of Pakistan", "sbp", lambda: sources.state_bank(govt_skip)), ("PIDE", "pide", lambda: sources.pide(govt_skip)), ("OTS", "ots", lambda: sources.ots(govt_skip)),
    ("ReliefWeb", "rw", lambda: sources.reliefweb(skip)), ("unvacancies.org", "uv", lambda: sources.unvacancies(skip)), ("jobs.ac.uk", "ac", sources.phds)]
COMPLETE = {"gh", "un", "iom", "undp", "njp", "unops", "ilo", "aiib", "fpsc", "kppsc", "etea"}  # these list every open job, so one that disappears was withdrawn


def same(d):
    """The same job on two sites gets the same name, whatever reference numbers they add."""
    title = re.sub(r"\([^)]*\)|\b(?:va|req|ref|job)\w*\d\w*\b|\b\d{4,}\b|,? ?\bp-?[1-5]\b|, pakistan$", " ", d["title"].lower())
    return re.sub(r"[^a-z0-9]+", " ", title).strip()[:100]


def twin(key, d, jobs):
    """The key of a listing that is already on the site for this job, if there is one."""
    day, prefix = (d["closes"] or "")[:10], key.split("-")[0]
    for k, o in jobs.items():
        if k == key or o.get("out") or (prefix in ("fpsc", "kppsc", "njp") and k.startswith(prefix + "-")):  # these list several posts with nearly the same title
            continue
        if o["url"].split("?")[0] == d["url"].split("?")[0] and re.search(r"\d{4,}|jobs/\w{20,}", d["url"]):
            return k
        if same(o) == same(d) and (d["org"][:6].lower() == o["org"][:6].lower() or (o["closes"] or "")[:10] == day):
            return k


class TooSlow(BaseException):
    """A site used up its time. Not an Exception, so that the code that skips single bad pages does not catch it."""


def stop(*_):
    raise TooSlow("the site is too slow today")


def main(only=()):
    """Reads every source, or only those whose prefix is in `only`, and saves the list and a report."""
    signal.signal(signal.SIGALRM, stop)
    jobs = json.loads(JOBS.read_text(encoding="utf-8"))
    before = json.loads(STATUS.read_text(encoding="utf-8"))
    reports, stamp = {r["name"]: r for r in before["sources"]}, NOW.isoformat(timespec="seconds")
    added, report, left_out = 0, [], []
    queue = [(*s, True) for s in SOURCES if not only or s[1] in only]
    for name, prefix, source, first in queue:
        why, live, kept, count, noted = Counter(), set(), 0, 0, 0
        print(f"{datetime.now(timezone.utc):%H:%M:%S} {name}", flush=True)
        signal.alarm(420)  # seconds for one site; UNOPS normally takes 200
        try:
            for j in source():
                count += 1
                d, out = listing(j)
                if out:
                    for o in jobs.values():  # a listing added by hand before its requirements were known
                        if o["url"] == j["url"] and o.get("seen") is False and out.startswith("asks for"):
                            o["out"] = True
                    if out != "closed" and jobs.get(j["key"], {}).get("src") == "auto":  # its text or our rules changed
                        jobs[j["key"]]["out"] = True
                    why[re.sub(r"asks for \d+ years", "asks for more experience", re.sub(r"^(needs|reserved for|looks like a scam) .*", r"\1", out))] += 1
                    if out not in ("closed", "for locals", "senior or support post", "not a graduate post", "not one of your interests") and noted < 60:
                        noted += 1
                        left_out.append(f"{name}: {j['title'][:80]}, {j['place'][:40]}: {out}")
                    continue
                key = j["key"]
                live.add(key)
                kept += 1
                if key in jobs and jobs[key].get("src") == "auto":
                    jobs[key] = {**d, "added": jobs[key]["added"]}
                    continue
                other = twin(key, d, jobs)
                if other:  # already here from another site or added by hand
                    mine = jobs[other]
                    if mine.get("src") != "auto" and prefix in COMPLETE:  # keep the hand-made score, use the official deadline
                        mine.update(closes=d["closes"] or mine["closes"], url=d["url"])
                        mine.pop("est", None)
                    live.add(other)
                    continue
                jobs[key] = d
                added += 1
            if prefix in COMPLETE:
                for k, d in jobs.items():  # kept but marked, so it still shows for someone who applied
                    if k.startswith(prefix + "-") and d.get("src") == "auto" and k not in live:
                        d["out"] = True
            report.append({"name": name, "ok": True, "read": stamp, "note": f"{count} read, {kept} matching", "left_out": dict(why.most_common())})
        except (Exception, TooSlow) as e:  # one broken source must never wipe or block the rest
            if first:  # sites are often slow or busy for a moment, so try once more after all the others
                queue.append((name, prefix, source, False))
                print(f"{name}: {type(e).__name__}: {e}. Trying again at the end.", file=sys.stderr)
                continue
            last = reports.get(name, {}).get("read")  # a site that was read within the last day is still up to date
            report.append({"name": name, "ok": bool(last) and NOW - datetime.fromisoformat(last) < timedelta(hours=26), "read": last, "note": f"{type(e).__name__}: {e}"[:160]})
            print(f"{name}: {type(e).__name__}: {e}", file=sys.stderr)
        finally:
            signal.alarm(0)
    old = NOW - timedelta(days=365)
    jobs = {k: d for k, d in jobs.items() if not (d.get("src") == "auto" and when(d["closes"]) and when(d["closes"]) < old)}
    JOBS.write_text(json.dumps(jobs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    status = {"at": stamp, "added": added, "sources": report, "left_out": list(dict.fromkeys(left_out))}
    if only:  # the rest of the last full report still holds
        names = tuple(f"{r['name']}:" for r in report)
        reports.update({r["name"]: r for r in report})
        status = {**before, "sources": [reports[n] for n, *_ in SOURCES if n in reports], "left_out": [x for x in before["left_out"] if not x.startswith(names)] + status["left_out"]}
    STATUS.write_text(json.dumps(status, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Added {added}.", *[f"{r['name']}: {r['note']}" for r in report], sep="\n")
    if not any(r["read"] == stamp for r in report):
        sys.exit("No source could be read.")


if __name__ == "__main__":
    main(sys.argv[1:])
