"""Reads job sites. Each source yields plain postings; update.py decides which of them belong on the site.

A posting has: key, title, org, place, url, closes, text. It can also have: sec, years, everyone (True or False when
the grade settles it), degrees (a list the employer gives), domicile, age, pay, via (where it was found).
Only feeds and pages that the sites allow automated readers to open are used. LinkedIn is not read: it does not allow it.
"""
import html, json, re, ssl, subprocess, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

AGENT = "Mozilla/5.0 (compatible; job-board-updater/1.0)"
PKT = timezone(timedelta(hours=5))
CONTEXT = {}  # hosts that need their certificate chain completed


def full_chain(host):
    """Some .gov.pk sites forget to send the middle certificate. Fetch it from its issuer, then verify as usual."""
    leaf = ssl.get_server_certificate((host, 443), timeout=30)
    info = subprocess.run(["openssl", "x509", "-noout", "-ext", "authorityInfoAccess"], input=leaf, text=True, capture_output=True).stdout
    with urllib.request.urlopen(re.search(r"CA Issuers - URI:(http\S+)", info)[1], timeout=30) as r:
        middle = r.read()
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)  # the chain must still end at a trusted root
    ctx.load_verify_locations(cadata=middle)
    return ctx


def fetch(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "User-Agent": AGENT, "Accept": "*/*"})
    host = urllib.parse.urlparse(url).netloc
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=60, context=CONTEXT.get(host)) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as e:
            if attempt == 2:
                raise
            if "unable to get local issuer" in str(e):
                CONTEXT[host] = full_chain(host)
            else:
                time.sleep(5)


def check(found):
    if not found:
        raise LookupError("no jobs found, so the page layout may have changed")


def pages(urls, workers=3):
    """Opens several pages, a few at a time. A page that fails is skipped."""
    def one(u):
        try:
            time.sleep(0.5)
            return fetch(u)
        except Exception as e:
            print(f"skipped {u}: {e}")
    with ThreadPoolExecutor(workers) as pool:
        return zip(urls, pool.map(one, urls))


def plain(text):
    text = html.unescape(html.unescape(text or ""))
    text = re.sub(r"(?is)<(script|style|svg)\b.*?</\1>", " ", text)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?i)</(p|li|h\d|div|td)>|<br\s*/?>", r" ; ", text))).strip()


def when(value, end_of_day=PKT):
    """Reads the date formats the sources use. A date without a time means the end of that day."""
    value = (value or "").strip()
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if len(value) > 10:
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        for f in ("%d %b %Y", "%b %d, %Y", "%d-%b-%Y", "%d-%b-%y", "%d %B %Y"):
            try:
                d = datetime.strptime(value, f)
                break
            except ValueError:
                pass
        else:
            return None
    return d.replace(hour=23, minute=59, tzinfo=end_of_day)


def tidy(title):
    """Turns A TITLE IN CAPITALS, P2 into A Title in Capitals, P2."""
    if not re.sub(r"\(.*?\)|,? ?[A-Z]{1,2}\d$", "", title).isupper():
        return title
    title = re.sub(r"\b(And|Of|For|In|The|To|On|With)\b", lambda m: m[1].lower(), title.title())
    title = re.sub(r"\b(Tjo|No[abc]|Gis|Ict|Gcf|Gef|Un|Hr|It|Bps|Mto|Bto|Ceo|Cfo|Kp|Kpk|Pps)\b", lambda m: m[1].upper(), title)
    return title[:1].upper() + title[1:]


def in_pakistan(place):
    return bool(re.search(r"pakistan|islamabad|lahore|karachi|peshawar|quetta|rawalpindi", place.lower()))


# ---------- official feeds

def gggi():
    for j in json.loads(fetch("https://boards-api.greenhouse.io/v1/boards/globalgreengrowthinstitute/jobs?content=true"))["jobs"]:
        yield dict(key=f"gh-{j['id']}", title=j["title"].strip(), org="GGGI", place=(j.get("location") or {}).get("name", ""),
                   url=j["absolute_url"], closes=when(j.get("application_deadline")), text=plain(j.get("content")), via="GGGI careers")


def un_careers():
    body = {"filterConfig": {"keyword": ""}, "pagination": {"page": 0, "itemPerPage": 1000, "sortBy": "startDate", "sortDirection": -1}}
    for j in json.loads(fetch("https://careers.un.org/api/public/opening/jo/list/filteredV2/en", body))["data"]["list"]:
        level, title = j.get("jobLevel") or "", j["postingTitle"].strip()
        everyone = True if re.match(r"(P|D|I)-\d", level) else False if re.match(r"(G|NO|FS|TC|S|LT|PIA)-", level) else None
        if level == "CON" and not re.search(r"(?i)\b(local|national)\b", title):
            everyone = True  # UN consultancies are open to every nationality unless they say local or national
        yield dict(key=f"un-{j['jobId']}", title=tidy(title), org=(j.get("dept") or {}).get("name", "United Nations"),
                   place=", ".join(d["description"].title() for d in j.get("dutyStation") or []),
                   url=f"https://careers.un.org/jobSearchDescription/{j['jobId']}?language=en", closes=when(j.get("endDate")),
                   text=plain(j.get("jobDescription")), everyone=everyone, sec="intern" if level.startswith("I-") else None,
                   pay="Unpaid. UN internships cover no travel or living costs" if level.startswith("I-") else "", via="UN Careers")


def oracle(host, site, org, prefix, wanted):
    """IOM and UNDP use the same recruitment system. The list has no job text, so open each job that could fit."""
    api = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisition"
    rows = json.loads(fetch(f"{api}s?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=300,sortBy=POSTING_DATES_DESC"))
    rows = [r for r in rows["items"][0]["requisitionList"] if wanted(r["Title"], r.get("PrimaryLocationCountry"))]
    urls = {f'{api}Details?expand=all&onlyData=true&finder=ById;Id=%22{r["Id"]}%22,siteNumber={site}': r for r in rows}
    for u, page in pages(list(urls)):
        if not page or not json.loads(page).get("items"):
            continue
        d, r = json.loads(page)["items"][0], urls[u]
        flex = {f.get("Prompt"): str(f.get("Value")) for f in d.get("requisitionFlexFields") or []}
        kind = " ".join([d.get("RequisitionType") or "", flex.get("Grade", ""), flex.get("Vacancy Type", ""), flex.get("Contract Type", "")])
        everyone = None
        if re.search(r"(?i)\bnational|\bNPSA|\bNO-?[A-D]\b|\bG-?\d\b|\bSB-?\d|general service", re.sub("(?i)international", "", kind)):
            everyone = False
        elif re.search(r"(?i)professional|international|\bIPSA|\bP-?\d\b", kind) or re.search(r"\(P\)", r["Title"]):
            everyone = True
        intern = bool(re.search(r"(?i)\bintern(ship)?\b", kind + " " + r["Title"]))
        yield dict(key=f"{prefix}-{r['Id']}", title=r["Title"].strip(), org=flex.get("Agency") or org, place=d.get("PrimaryLocation") or "",
                   url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r['Id']}", closes=when(d.get("ExternalPostedEndDate") or r.get("PostingEndDate")),
                   text=" ".join(plain(d.get(k)) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")),
                   everyone=everyone or intern, sec="intern" if intern else None, via=f"{org} careers")


def iom(skip):
    return oracle("fa-evlj-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1001", "IOM", "iom",
                  lambda t, c: not skip(t) and (c == "PK" or bool(re.search(r"\(P\)|\bintern", t, re.I))))


def undp(skip):
    return oracle("estm.fa.em2.oraclecloud.com", "CX_1", "UNDP", "undp", lambda t, c: not skip(t) and not re.search(r"(?i)\btier\b", t))


def reliefweb():
    """Public feeds, newest 20 jobs each: Pakistan, climate, 0 to 2 years of experience, and internships."""
    seen = set()
    for query in ("C182", "T4588", "E258", "TY265"):
        for item in re.findall(r"(?s)<item>.*?</item>", fetch(f"https://reliefweb.int/jobs/rss.xml?advanced-search=%28{query}%29")):
            tag = lambda n: html.unescape((re.search(rf"(?s)<{n}>(.*?)</{n}>", item) or ["", ""])[1]).strip()
            link, body = tag("link"), tag("description")
            field = lambda n: plain((re.search(rf'(?s)class="{n}">[^:<]*:(.*?)</div>', body) or ["", ""])[1]).strip(" ;")
            if link in seen:
                continue
            seen.add(link)
            text = plain(body)
            yield dict(key="rw-" + re.search(r"/job/(\d+)", link)[1], title=plain(tag("title")), org=field("tag source"), place=field("tag country") or "Worldwide",
                       url=link, closes=when(field("date closing"), timezone.utc), text=text, years=2 if query == "E258" else None,
                       sec="intern" if query == "TY265" else None, via="ReliefWeb")


# ---------- Pakistan

def njp(skip):
    """National Jobs Portal: the federal government's own site. It lists accepted degrees, experience, age and domicile."""
    rows = re.split(r'(?=<a [^>]*href="https://njp\.gov\.pk/jobs/\d+")', fetch("https://njp.gov.pk/jobs/search"))[1:]
    check(rows)
    urls, badge = [], {}
    for r in rows:
        url, title = re.search(r'href="([^"]+)"', r)[1], plain(re.search(r"(?s)>(.*?)</a>", r)[1]).strip(" ;")
        low = re.search(r"\b(?:BPS-(?:0?\d|1[0-3])|PPS-[1-5])\b", plain(r))
        if url not in urls and title and title != "View Details" and not low and not skip(title):
            urls.append(url)
            badge[url] = [plain(b).strip(" ;") for b in re.findall(r"(?s)fa-shield-alt[^>]*></i>(.*?)</span>", r)]
    for u, page in pages(urls):
        if not page or "<h1" not in page:
            continue
        main = page[page.index("<h1"):]
        part = lambda name: [plain(x).strip(" ;") for x in re.findall(r"(?s)<span[^>]*>(.*?)</span>", (re.search(rf"(?s)<h4[^>]*>\s*{name}\s*</h4>(.*?)(?=<h4|<button|Disclaimer|Card 1)", main) or ["", ""])[1])]
        card = lambda name: plain((re.search(rf"(?s)<p[^>]*>\s*{name}\s*</p>\s*<p[^>]*>(.*?)</p>", main) or ["", ""])[1]).strip(" ;")
        exp = re.search(r"\d+", " ".join(part("Experience")))
        closes = re.search(r"Application Deadline.*?(\d{1,2} \w{3} \d{4})", plain(main))
        grade = card("Grade")
        yield dict(key="njp-" + u.rsplit("/", 1)[1], sec="govt", title=plain(re.search(r"(?s)<h1[^>]*>(.*?)</h1>", main)[1]).strip(" ;") + (f" ({grade})" if grade and "PS-" in grade else ""),
                   org=plain((re.search(r'(?s)</h1>.*?<p[^>]*>(.*?)</p>', main) or ["", ""])[1]).strip(" ;"), place=card("Location") or "Pakistan", url=u,
                   closes=when(closes[1]) if closes else None, text=plain(main.split("About Employer")[0]), years=int(exp[0]) if exp else 0,
                   degrees=part("Qualifications"), domicile=part("Domicile") or badge[u], age=" ".join(part("Age Limit")).replace("Max: ", ""), via="National Jobs Portal (official)")


def ilmkidunya(skip):
    """Copies of newspaper job adverts, with the sector, deadline, wording and the original advert picture."""
    site, found, listed = "https://www.ilmkidunya.com", {}, 0
    row = re.compile(r'(?s)<strong>\d\d \w{3} \d\d</strong>\s*<a href="[^"]*">(.*?)</a>.*?<p>(.*?)</p>.*?<a href="(/jobs/[^"]+-(\d{5,}))"')
    for path in ["/jobs/"] + [f"/jobs/load-more-jobs?skip={n}&cityId=&companyId=" for n in (10, 30, 50, 70)]:
        for org, post, link, num in row.findall(fetch(site + path)):
            listed += 1
            if not skip(plain(post)):
                found[site + link] = (plain(org), plain(post), "ikd-" + num)
        time.sleep(1)
    check(listed)
    for u, page in pages(list(found)):
        if not page or "Last Date to Apply" not in page:
            continue
        org, post, key = found[u]
        info = lambda n: plain((re.search(rf"(?s)<span>{n}:</span>(.*?)</li>", page) or ["", ""])[1]).strip(" ;")
        table = [[plain(c) for c in re.findall(r"(?s)<td>(.*?)</td>", r)] for r in re.findall(r"(?s)<tr>(.*?)</tr>", page)]
        posts = list(dict.fromkeys(c[1] for c in table if len(c) > 3 and c[1]))
        body = page.split("last application date of", 1)[-1][:25000]
        heading = plain((re.search(r"(?s)<h[12][^>]*>(.*?)</h[12]>", body) or ["", ""])[1]).strip(" ;")
        names = [n.strip() for n in ", ".join(posts[:3] or [post]).split(",")]
        name = tidy(", ".join(n for n in names if not any(n != o and o.lower().startswith(n.lower()) for o in names)).upper())
        name = name.replace("Assustabt", "Assistant").replace("Profoessor", "Professor")
        if len(posts) < 2 and post.lower().split()[0] in heading.lower() and len(heading) < 120:  # the heading often has the full job title
            name = re.split(r" [–—-] ", heading)[-1]
        public = "private" not in org.lower() and (info("Job Type").lower() == "government" or re.search(r"(?i)\bgovernment|public sector|ministry|commission|authority|department|national (bank|univ)|bank of (khyber|punjab)|police|board of|federal", org))
        yield dict(key=key, sec="govt" if public else "local", title=name, org=org, place=re.sub("^Others?$", "", info("Location")) or "Pakistan", url=u,
                   closes=when(info("Last Date to Apply")), text=" ; ".join([heading] + [c[3] for c in table if len(c) > 3] + [plain(body)])[:9000],
                   several=len(posts) > 1, via="Ilmkidunya (newspaper advert)")


def brightspyre(skip):
    """Jobs with NGOs and development organisations in Pakistan."""
    site, found, listed = "https://resume.brightspyre.com", {}, 0
    for n in range(1, 9):
        page = fetch(f"{site}/jobs?page={n}")
        for block in re.split(r'(?=<div property="title")', page)[1:]:
            m = re.search(r'title-job" href="(/jobs/([^"]+))"[^>]*>(.*?)</a>', block, re.S)
            org = re.search(r'(?s)type="PropertyValue"[^>]*>(.*?)</span>', block)
            last = re.search(r'(?s)property="validThrough"[^>]*>\s*([\d-]+)', block)
            listed += bool(m)
            if m and not skip(plain(m[3])):
                found[site + m[1]] = dict(key="bs-" + m[2], title=plain(m[3]), org=plain(org[1]).strip(" ;") if org else "", closes=when(last[1]) if last else None)
        time.sleep(1)
    check(listed)
    for u, page in pages(list(found)):
        if page:
            text = plain(page).split("Last date to apply", 1)[-1]
            place = re.search(r"Locations[ ;]+(.*?)[ ;]+Category", text)
            yield dict(found[u], url=u, place=f"{place[1].strip(' ;')}, Pakistan" if place else "Pakistan", text=text[:12000], sec="local", via="BrightSpyre")


# ---------- other UN agencies and PhDs

def unvacancies(skip):
    """Junior international posts (P-1 and P-2) at UN agencies without a feed of their own, such as UNICEF, WHO and UNESCO."""
    site, urls, listed = "https://unvacancies.org", {}, 0
    for grade in ("p-1", "p-2"):
        for link, inner in re.findall(r'(?s)<a [^>]*href="(/jobs/[a-z0-9-]+-[A-Za-z0-9-]*\d{4,})"[^>]*>(.*?)</a>', fetch(f"{site}/jobs/grade/{grade}")):
            listed += 1
            if not skip(plain(inner)):
                urls[site + link] = grade
    check(listed)
    for u, page in pages(list(urls)):
        for block in re.findall(r'(?s)<script[^>]*ld\+json[^>]*>(.*?)</script>', page or ""):
            try:
                d = json.loads(block)
            except ValueError:
                continue
            if d.get("@type") != "JobPosting":
                continue
            loc = d.get("jobLocation") or {}
            loc = (loc[0] if isinstance(loc, list) and loc else loc) or {}
            a = loc.get("address", {}) if isinstance(loc, dict) else {}
            country = a.get("addressCountry")
            country = country.get("name") if isinstance(country, dict) else country
            official = re.search(r'href="(https://[^"]+(?:oraclecloud\.com|unesco\.org|unicef\.org|who\.int|itu\.int|taleo\.net|un\.org|fao\.org|successfactors\.\w+)[^"]*/?(?:job|careers|requisition)[^"]*)"', page)
            yield dict(key="uv-" + u.rsplit("-", 1)[1], title=plain(d["title"]), org=(d.get("hiringOrganization") or {}).get("name", ""),
                       place=", ".join(x for x in (a.get("addressLocality"), country) if x), url=html.unescape(official[1]) if official else u,
                       closes=when((d.get("validThrough") or "")[:25], timezone.utc), text=plain(d.get("description")),
                       everyone=True, via="unvacancies.org")


def phds():
    """Funded PhDs on jobs.ac.uk, the UK universities' job site."""
    site, found = "https://www.jobs.ac.uk", {}
    for words in ("climate policy", "environmental economics", "development economics", "sustainable finance", "public policy", "energy policy"):
        page = fetch(f"{site}/search/?keywords={urllib.parse.quote_plus(words)}&jobTypeFacet%5B0%5D=phds")
        for block in re.split(r'(?=<div class="j-search-result__result)', page)[1:]:
            m = re.search(r'(?s)<a href="(/job/(\w+)/[^"]*)">(.*?)</a>', block)
            grab = lambda c: plain((re.search(rf'(?s)class="[^"]*{c}[^"]*">(.*?)</(?:div|span)>', block) or ["", ""])[1]).strip(" ;")
            if m:
                found[site + m[1]] = dict(key="ac-" + m[2], title=plain(m[3]), org=grab("result__employer"), place=plain((re.search(r"(?s)Location:(.*?)</div>", block) or ["", ""])[1]).strip(" ;"))
        time.sleep(1)
    check(found)
    for u, page in pages(list(found)):
        if page:
            text = plain(page)
            last = re.search(r"Closes:?[ ;]+(\d{1,2})(?:st|nd|rd|th)? (\w+) (\d{4})", text)
            yield dict(found[u], url=u, sec="phd", closes=when(f"{last[1]} {last[2]} {last[3]}", timezone.utc) if last else None, text=text[:14000], via="jobs.ac.uk")
