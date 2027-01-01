"""Reads job sites. Each source yields plain postings; update.py decides which of them belong on the site.

A posting has: key, title, org, place, url, closes, text. It can also have: sec, years, everyone (True or False when
the grade settles it), degrees (a list the employer gives), domicile, age, pay, via (where it was found).
Only feeds and pages that the sites allow automated readers to open are used. LinkedIn is not read: it does not allow it.
"""
import html, json, re, ssl, subprocess, tempfile, time, urllib.parse, urllib.request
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


RULES = {}  # each site's robots.txt


def allowed(url):
    """Does the site's robots.txt let automated readers open this address? The longest matching rule decides."""
    part = urllib.parse.urlparse(url)
    if part.netloc not in RULES:
        rules, ours, naming = [], False, False
        try:
            lines = download(f"https://{part.netloc}/robots.txt").decode("utf-8", "replace").splitlines()
        except urllib.error.HTTPError:
            lines = []  # no robots.txt, so no rules
        for line in lines:
            name, _, value = (x.strip() for x in line.split("#")[0].partition(":"))
            if name.lower() == "user-agent":
                ours, naming = value == "*" or (naming and ours), True
            elif name:
                naming = False
                if ours and value and name.lower() in ("allow", "disallow"):
                    rules.append((len(value), name.lower() == "allow", re.compile(re.escape(value).replace(r"\*", ".*").replace(r"\$", "$"))))
        RULES[part.netloc] = rules
    path = part.path + (f"?{part.query}" if part.query else "")
    hits = [(size, allow) for size, allow, rule in RULES[part.netloc] if rule.match(path)]
    return max(hits)[1] if hits else True


def fetch(url, body=None):
    if not allowed(url):
        raise PermissionError(f"robots.txt does not allow {url}")
    return download(url, body).decode("utf-8", "replace")


def download(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "User-Agent": AGENT, "Accept": "*/*"})
    host = urllib.parse.urlparse(url).netloc
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=40, context=CONTEXT.get(host)) as r:
                data, end = bytearray(), time.monotonic() + 90
                while part := r.read1(65536):
                    data += part
                    if time.monotonic() > end:
                        raise TimeoutError("the page arrives too slowly")
                if r.length:
                    raise ConnectionError("the page was cut short")
                return bytes(data)
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as e:
            if attempt == 2:
                raise
            if "unable to get local issuer" in str(e):
                CONTEXT[host] = full_chain(host)
            else:
                time.sleep(5)


def check(found, page=""):
    if not found:
        raise LookupError("no jobs found, so the page layout may have changed" + (f". It says: {plain(page)[:80]!r}" if page else ""))


def pages(urls, workers=3):
    """Opens several pages, a few at a time. A page that fails is skipped."""
    def one(u):
        try:
            time.sleep(0.5)
            return fetch(u)
        except Exception as e:
            print(f"skipped {u}: {e}")
    pool = ThreadPoolExecutor(workers)
    try:
        return list(zip(urls, pool.map(one, urls)))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def plain(text):
    text = html.unescape(html.unescape(text or ""))
    text = re.sub(r"(?is)<(script|style|svg)\b.*?</\1>", " ", text)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?i)</(p|li|h\d|div|td)>|<br\s*/?>", r" ; ", text))).strip()


def read_file(url):
    """The text of a PDF, or of a picture of an advert."""
    if not allowed(url):
        raise PermissionError(f"robots.txt does not allow {url}")
    with tempfile.NamedTemporaryFile() as f:
        f.write(download(url))
        f.flush()
        command = ["pdftotext", "-layout", f.name, "-"] if urllib.parse.urlparse(url).path.lower().endswith(".pdf") else ["tesseract", f.name, "-"]
        return subprocess.run(command, capture_output=True, text=True, check=True, timeout=120).stdout


def when(value, end_of_day=PKT):
    """Reads the date formats the sources use. A date without a time means the end of that day."""
    value = (value or "").strip()
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if len(value) > 10:
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        for f in ("%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d-%b-%y", "%d %B %Y"):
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
        if re.search(r"(?i)\bassistant\b", title) and not re.match(r"(P|D|I)-", level):
            everyone = False  # assistants are General Service staff, hired from the country of the office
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


def unwomen(skip):
    return oracle("estm.fa.em2.oraclecloud.com", "CX_1001", "UN Women", "unw", lambda t, c: not skip(t) and not re.search(r"(?i)local post|nationals of|national consultant|driver", t))


def undp(skip):
    return oracle("estm.fa.em2.oraclecloud.com", "CX_1", "UNDP", "undp", lambda t, c: not skip(t) and not re.search(r"(?i)\btier\b", t))


# ---------- Pakistan

def njp(skip):
    """National Jobs Portal: the federal government's own site. It lists accepted degrees, experience, age and domicile.
    Posts below BPS-17 (or PPS-6) are left out."""
    rows = re.split(r'(?=<a [^>]*href="https://njp\.gov\.pk/jobs/\d+")', fetch("https://njp.gov.pk/jobs/search"))[1:]
    check(rows)
    urls, badge = [], {}
    for r in rows:
        url, title = re.search(r'href="([^"]+)"', r)[1], plain(re.search(r"(?s)>(.*?)</a>", r)[1]).strip(" ;")
        low = re.search(r"\b(?:BPS-(?:0?\d|1[0-6])|PPS-[1-5])\b", plain(r))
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
                   closes=when(closes[1]) if closes else None, text=plain(re.sub(r"(?s)<h4[^>]*>\s*Qualifications\s*</h4>.*?(?=<h4|<button|Disclaimer|Card 1)", "", main.split("About Employer")[0])), years=int(exp[0]) if exp else None,
                   degrees=part("Qualifications"), domicile=part("Domicile") or badge[u], age=" ".join(part("Age Limit")).replace("Max: ", ""), via="National Jobs Portal (official)")


def notice(key, org, url, posts=""):
    """An official site has a new advert that cannot be read automatically, so point to it instead of guessing."""
    return dict(key=key, sec="govt", notice=True, title=f"New recruitment: {org}{posts}", org=org, place="Pakistan", url=url, closes=None, text="", via="Official site")


def kppsc(skip):
    """Khyber Pakhtunkhwa Public Service Commission: BPS-17 and above from the open advertisement."""
    page = fetch("https://www.kppsc.gov.pk/advertisement")
    if "No active advertisement" in page:
        return
    files = list(dict.fromkeys(re.findall(r'href="(https?://[^"]*/adarchive/files/[^"]+\.pdf)"', page, re.I)))
    check(files)
    for u in files:
        u = u.replace("http://", "https://")
        number = re.sub(r"\W+", "-", u.rsplit("/", 1)[1][:-4])
        yield from kppsc_posts(read_file(u), u, number, skip) or [notice(f"kppsc-{number}", "KP Public Service Commission", u)]


def kppsc_posts(text, url, number, skip):
    text, jobs, read, office = text.replace("\f", ""), [], 0, ""
    last = re.search(r"by\s+(\d\d)\.(\d\d)\.(\d{4})", text)
    parts = re.split(r"(?m)^ +(\d+) +[A-Z ]+\(\d+\) (?:\(LEFTOVER\) )?POST\(S\)\s+OF\s", text)
    for before, n, block in zip(parts[0::2], parts[1::2], parts[2::2]):
        office = (re.findall(r"(?m)^ *((?:[A-Z][A-Z ,&]+\n +)?[A-Z ,&]*DEPARTMENT) *$", before) or [office])[-1]
        name, _, rest = block.partition("QUALIFICATION")
        grade, who = re.search(r"\(BPS-(\d+)\)", name), re.search(r"ELIGIBILITY\s*:\s*(\w+)", rest)
        degree, _, rules = rest.partition("AGE LIMIT")
        title = re.sub(r"\s+", " ", re.sub(r"\(BPS-\d+\)", "", name)).strip()
        if not grade or not who or not degree:
            continue
        read += 1
        if int(grade[1]) < 17 or skip(title) or re.search(r"minority|disabled|women|female", title.lower()):
            continue
        jobs.append(dict(key=f"kppsc-{number}-{n}", sec="govt", title=f"{tidy(title)} (BPS-{grade[1]})", org=tidy(re.sub(r"\s+", " ", office)) or "KP Public Service Commission", place="Khyber Pakhtunkhwa", url=url,
                         closes=when(f"{last[3]}-{last[2]}-{last[1]}") if last else None, text=re.sub(r"\s+", " ", degree).strip(" :"), age=re.split(r" {2,}|\n", rules.strip(" :"))[0], domicile=["Khyber Pakhtunkhwa"],
                         note="Post " + n + " in the advert. Posts are divided by zone, so check yours." + ("" if who[1] == "Both" else f" Open to {who[1].lower()} candidates only."), via="KP Public Service Commission (official)"))
    return jobs if read else None


def fpsc(skip):
    """Federal Public Service Commission: BS-17 and above from the open general recruitment adverts."""
    site = "https://www.fpsc.gov.pk"
    page = fetch(site + "/Jobs?section=GR")
    if "No active Jobs" in page:
        return
    files = list(dict.fromkeys(re.findall(r'href="([^"]+\.pdf)"', page, re.I)))
    check(files)
    for u in files:
        u = urllib.parse.quote(urllib.parse.urljoin(site, html.unescape(u)), safe=":/%")
        number = re.search(r"(\d+)[^/]*$", u)[1]
        yield from fpsc_posts(read_file(u), u, skip) or [notice(f"fpsc-{number}", "Federal Public Service Commission", u)]


def fpsc_posts(text, url, skip):
    last, jobs, read = re.search(r"(?i)closing\s+date\W*(\d{1,2})-(\d\d)-(\d{4})", text), [], 0
    for block in re.split(r"(?=Case\s+No\.?\s*F\.)", text)[1:]:
        block = re.sub(r"\s+", " ", block)
        m = re.match(r"Case No\.? ?F\.([\w-]+)/\S+ ?(?:\([^)]*\))? ?(.*?)\(BS-(\d+)\)", block)
        if not m:
            continue
        read += 1
        title = re.sub(r"^.*?POSTS? OF |^\W+", "", m[2]).strip()
        places = " ".join(re.findall(r"(?i)domicile\W+(.{0,200})", re.sub(r"(?i)\(open merit\)", "", block)))  # "Punjab (Open Merit)" is still for Punjab only
        if int(m[3]) < 17 or skip(title):
            continue
        age = re.search(r"(?i)age[^.;]{0,40}?(\d\d ?(?:-|–|to) ?\d\d)", block)
        jobs.append(dict(key=f"fpsc-{m[1]}", sec="govt", title=f"{tidy(title)} (BS-{m[3]})", org="Federal Public Service Commission", place="Pakistan", url=url,
                         closes=when(f"{last[3]}-{last[2]}-{last[1]:0>2}") if last else None, text=block, age=f"{age[1]} years" if age else "",
                         domicile=["Khyber Pakhtunkhwa or merit"] if re.search(r"(?i)khyber|\bkpk?\b|\bmerit\b", places) else ["another province"], via="Federal Public Service Commission (official)"))
    return jobs if read else None


def fia():
    """Federal Investigation Agency: its careers page only shows how many positions are open."""
    url = "https://www.fia.gov.pk/fia-new/public/careers"
    count = re.search(r"Open positions\D{0,20}(\d+)", plain(fetch(url)))
    check(count)
    if int(count[1]):
        yield notice("fia-open", "Federal Investigation Agency (FIA)", url, f", {count[1]} open positions")


def etea(skip):
    """ETEA, the testing agency of the Khyber Pakhtunkhwa government. The adverts are pictures, so their text is read by OCR."""
    site = "https://etea.online/"
    rows = re.findall(r'(?s)<tr[^>]*data-title="([^"]*)" data-code="(\d+)" data-timestamp="(\d+)">(.*?)</tr>', page := fetch(site))
    check(rows, page)
    for title, code, last, row in rows:
        title, closes = re.sub(r" - 20\d\d.*", "", html.unescape(title)), datetime.fromtimestamp(int(last), timezone.utc)
        advert = re.search(r'href="([^"]+/advertisement/[^"]+)"', row)
        if not advert or closes < datetime.now(timezone.utc) - timedelta(days=1) or skip(title) or re.search(r"(?i)judge|court|police|medical|dental|hospital|health", title):
            continue
        try:
            text = re.sub(r"\s+", " ", read_file(advert[1]))
        except Exception as e:
            print(f"skipped {advert[1]}: {e}")
            continue
        post = re.search(r"(?i)\b(batch trainee officers?|management trainee officers?|(?:assistant|deputy) director|research officer|(?:assistant|deputy) manager|programme officer|project officer|planning officer|administrative officer|accounts officer)\b", text)
        senior = re.search(r"(?i)\b(?:bps|bs)[- (]*(?:1[7-9]|2[0-2])\b", text) or (post and "trainee" in post[1].lower())
        ages = re.search(r"(?i)\bmales?\b.{0,60}?(\d\d) years.{0,120}?\bfemales?\b.{0,60}?(\d\d) years", text)
        marks = re.search(r"(\d\d) ?% marks", text)
        if post and senior:
            yield dict(key=f"etea-{code}", sec="govt", title=tidy(post[1].upper()), org=title, place="Khyber Pakhtunkhwa", url=advert[1], age=f"{ages[1]} years for men, {ages[2]} years for women" if ages else "",
                       closes=when(closes.astimezone(PKT).date().isoformat()), text=text, note=(f"Needs {marks[1]}% marks. " if marks else "") + "Apply at etea.online. This was read automatically from the picture of the advert, so check the details there.", via="ETEA (official testing agency)")


def state_bank(skip):
    """State Bank of Pakistan. The degree table on its adverts does not load for programs, so an open scheme is shown as a notice."""
    page = fetch("https://www.sbp.org.pk/vacancies")
    rows = re.findall(r'(?s)<tr class="career-row".*?<a href="([^"]+)">(.*?)</a>.*?<small[^>]*>(.*?)</small>.*?</tr>', page)
    dates = re.findall(r'(?s)<tr class="career-row".*?</tr>', page)
    check(rows)
    for (u, title, kind), row in zip(rows, dates):
        last = re.search(r"([A-Z][a-z]{2})[a-z]* (\d{1,2}), (\d{4})", plain(row))
        closes = when(f"{last[2]} {last[1]} {last[3]}") if last else None
        if closes and closes > datetime.now(timezone.utc) and "closed" not in row and not re.search(r"(?i)cyber|information technology|\bIT\b|chief|raast|medical|engineer", title):
            yield dict(notice("sbp-" + u.rsplit("/", 1)[1], "State Bank of Pakistan", u), title=plain(title).strip(" ;"), closes=closes, via="State Bank of Pakistan (official)")


def pide(skip):
    """Pakistan Institute of Development Economics, the government's economics research institute."""
    page = fetch("https://pide.org.pk/jobs")
    parts = re.split(r"(?<=Last Date)\s*(?:<[^>]+>\s*)+", page)
    check(len(parts) > 1)
    for before, after in zip(parts, parts[1:]):
        closes, u = when(plain(after[:40]).strip(" ;")), re.findall(r'href="(https://(?:file\.)?pide\.org\.pk/[^"]+)"', before)
        if not closes or closes < datetime.now(timezone.utc) or not u:
            continue
        names = [plain(x).strip(" ;") for x in re.findall(r'(?s)elementor-icon-list-text">(.*?)</span>', before[-30000:])]
        page = "" if u[-1].endswith(".pdf") else fetch(u[-1])
        files = [u[-1]] if not page else list(dict.fromkeys(re.findall(r'href="(https://(?:file\.)?pide\.org\.pk/[^"]+\.pdf)"', page)))[:3]
        text = plain(page)
        for f in files:
            try:
                text += " " + read_file(f)
            except Exception as e:
                print(f"skipped {f}: {e}")
        for n, name in enumerate(names or ["one post"]):
            if skip(name):
                continue
            about = near(text, name)
            named = name if names and not re.match(r"[\W_]|(?i:project)", name) else f"Vacancy: {name}"
            yield dict(key="pide-" + re.sub(r"\W+", "-", u[-1].strip("/").rsplit("/", 1)[1]) + f"-{n}", sec="govt", title=named, org="Pakistan Institute of Development Economics (PIDE)", place="Islamabad, Pakistan", url=u[-1], closes=closes,
                       text=about, notice=not re.search(r"(?i)degree|bachelor|master", about), via="PIDE (official)")


def near(text, title, size=2500):
    """The part of an advert about one post. An advert often covers several, and each has its own rules."""
    text, words = re.sub(r"\s+", " ", text), re.findall(r"\w+", re.sub(r"\(.*?\)", "", title))
    parts = [text[m.start():m.start() + size] for m in re.finditer(r"\W+".join(map(re.escape, words)), text, re.I)] if words else []
    return next((p for p in parts if re.search(r"(?i)degree|bachelor|master|education", p)), "".join(parts[:1]))


def ots(skip):
    """Open Testing Service, which takes the applications for many public bodies. The adverts are pictures, read by OCR."""
    site = "https://ots.org.pk/"
    projects = re.findall(r'(?s)data-card-link="(project-view\.php\?pview=\d+)".*?<h3>(.*?)</h3>', fetch(site + "projects.php"))
    check(projects)
    for link, org in projects:
        time.sleep(1)
        for card, title, last in re.findall(r'(?s)data-card-link="(project-details\.php\?pid=\d+)".*?<h2>(.*?)</h2>.*?Last date</dt><dd>(.*?)</dd>', fetch(site + link)):
            closes, title = when(plain(last)), plain(title).strip(" ;")
            if not closes or closes < datetime.now(timezone.utc) or skip(title) or re.search(r"(?i)private sector|testing service", org):
                continue
            advert = re.search(r'href="(https://assets\.ots\.org\.pk/projectAds/[^"]+)"', fetch(site + card))
            try:
                text = near(read_file(html.unescape(advert[1])), title, 900) if advert else ""
            except Exception as e:
                print(f"skipped {site + card}: {e}")
                continue
            if text:
                yield dict(key="ots-" + card.rsplit("=", 1)[1], sec="govt", title=title, org=plain(org).strip(" ;"), place="Pakistan", url=site + card, closes=closes, text=text,
                           note="Read automatically from the picture of the advert, so check the details there.", via="Open Testing Service (official testing agency)")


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

COUNTRIES = dict(AT="Austria", BD="Bangladesh", BE="Belgium", CA="Canada", CH="Switzerland", CL="Chile", CM="Cameroon", CN="China", DE="Germany", DK="Denmark",
                 EG="Egypt", ES="Spain", ET="Ethiopia", FR="France", GB="United Kingdom", GH="Ghana", HU="Hungary", ID="Indonesia", IN="India", IT="Italy", JO="Jordan",
                 JP="Japan", KE="Kenya", KR="South Korea", LB="Lebanon", MY="Malaysia", NG="Nigeria", NL="Netherlands", NP="Nepal", PH="Philippines", PK="Pakistan",
                 QA="Qatar", SA="Saudi Arabia", SN="Senegal", TH="Thailand", TR="Türkiye", UG="Uganda", US="United States", ZA="South Africa")


def unvacancies(skip):
    """An index of UN agencies, development banks and international NGOs that links to each official advert. It is read for
    every job in Pakistan, and for the internships and junior posts (P-1 and P-2) of agencies without a feed of their own."""
    site, urls, listed = "https://unvacancies.org", {}, 0
    for part in ("location/pakistan", "grade/p-1", "grade/p-2", "grade/intern"):
        for link, inner in re.findall(r'(?s)<a [^>]*href="(/jobs/[a-z0-9-]+-[A-Za-z0-9-]*\d{4,})"[^>]*>(.*?)</a>', fetch(f"{site}/jobs/{part}")):
            listed += 1
            if not skip(plain(inner)):
                urls.setdefault(site + link, part)
        time.sleep(1)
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
            part = urls[u]
            country = "Pakistan" if part.endswith("pakistan") else COUNTRIES.get(country, country)
            place = ", ".join(x for x in (a.get("addressLocality"), country) if x)
            official = d.get("sameAs") or ""
            if not official.startswith("https://") or official.startswith(site):
                continue  # no link to the organisation's own advert, so the post cannot be checked
            months = (d.get("experienceRequirements") or {}).get("monthsOfExperience") if isinstance(d.get("experienceRequirements"), dict) else None
            text = plain(d.get("description"))
            yield dict(key="uv-" + u.rsplit("-", 1)[1], title=plain(d["title"]), org=(d.get("hiringOrganization") or {}).get("name", ""),
                       place=place, url=official, closes=when((d.get("validThrough") or "")[:25], timezone.utc),
                       text=f"{text} ; {months / 12:g} years of experience" if months else text, everyone=True, sec="intern" if part.endswith("intern") else None, via="unvacancies.org")


def reliefweb(skip):
    """ReliefWeb, the UN's humanitarian job board: every job in Pakistan, and the newest worldwide jobs for people with up to two years of
    experience. Its robots.txt closes the feeds and the later pages, so only the first page of each list is read."""
    found, listed = {}, 0
    for query in ("%28C182%29", "%28E258%29", "%28E258%29_%28CC6867%29", "%28TY265%29"):  # Pakistan; 0-2 years; 0-2 years in programme management; internships
        page = fetch(f"https://reliefweb.int/jobs?advanced-search={query}")
        for block in re.findall(r'(?s)<article class="[^"]*river-article--job.*?</article>', page):
            m = re.search(r'(?s)<a href="(https://reliefweb\.int/job/(\d+)/[^"]+)">(.*?)</a>', block)
            listed += bool(m)
            if m and not skip(plain(m[3])) and not re.search(r"(?i)volunt", m[3]):
                found[m[1]] = m[2]
        time.sleep(1)
    check(listed, page)
    for u, page in details(list(found), "rw-article__content"):
        info = {}
        for k, v in re.findall(r"(?s)<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", page):
            info.setdefault(plain(k), plain(v).strip(" ;"))
        text = plain(page[page.find("rw-article__content") + 21:]).split("; Job details", 1)[0]
        intern = "intern" in info.get("Type", "").lower()
        yield dict(key="rw-" + found[u], title=plain(re.search(r"(?s)<h1[^>]*>(.*?)</h1>", page)[1]).strip(" ;"), org=info.get("Source", info.get("Organization", "")), place=", ".join(x for x in (info.get("City", "").strip(" ;"), info.get("Country", "")) if x), url=u,
                   closes=when(info.get("Closing date"), timezone.utc), text=f"{text[:14000]} ; {info.get('Years of experience', '')} of experience", sec="intern" if intern else None, via="ReliefWeb")


def details(urls, needs, delay=1):
    """Opens job pages one at a time, with a pause between them. A page without the text in `needs` did not load properly."""
    missed = 0
    for u in urls:
        time.sleep(delay)
        try:
            page = fetch(u)
            if needs not in page:
                raise ValueError(f"no job on the page ({len(page)} characters): {plain(page)[:150]!r}")
        except Exception as e:
            missed += 1
            print(f"skipped {u}: {e}")
            continue
        yield u, page
    if missed > len(urls) / 5:  # say so, instead of treating the missing jobs as withdrawn
        raise RuntimeError(f"{missed} of {len(urls)} job pages did not load")


def unicef(skip):
    """UNICEF: international P-1 and P-2 posts and internships. It asks for 5 seconds between pages and stops answering after
    about six, so only the five newest with a fitting title are opened."""
    links = re.findall(r"<loc>(https://jobs\.unicef\.org/jobs/[^<]+)</loc>", fetch("https://jobs.unicef.org/sitemap.xml"))  # oldest first
    check(links)
    urls = [u for u in links if re.search(r"-p-?[12]-|intern-|internship", u) and not re.search(r"national-|locale?-", u.replace("international", "")) and not skip(u.rsplit("/", 1)[1].replace("-", " "))
            and re.search(r"polic|program|monitor|evaluat|econom|financ|grant|budget|climat|environment|sustainab|social|research|poverty|resilien", u)]
    for u, page in details(urls[:-6:-1], "ld+json", 5):
        block = re.search(r"(?s)<script[^>]*ld\+json[^>]*>(.*?)</script>", page)
        d = json.loads(block[1])
        text = plain(d.get("description"))
        last = re.search(r"Closing at: (\d{1,2} \w{3} \d{4})", plain(page))
        intern = "intern" in re.findall(r"\w+", d["title"].lower()) or "internship" in d["title"].lower()
        yield dict(key="unicef-" + d["identifier"]["value"][:12], title=d["title"], org="UNICEF", place=", ".join(x["address"]["addressLocality"] for x in d.get("jobLocation") or []), url=u,
                   closes=when(last[1], timezone.utc) if last else None, text=text,
                   everyone=True if intern or re.search(r"\bP-?[12]\b", d["title"]) else None, sec="intern" if intern else None, via="UNICEF careers")


def unops(skip):
    """UNOPS: international contracts only. "LICA" contracts are for local people."""
    site, found = "https://careers.unops.org/careersmarketplace/SearchJobs", {}
    for start in range(0, 120, 6):
        page = fetch(f"{site}/?jobRecordsPerPage=6&jobOffset={start}")
        rows = re.findall(r'(?s)<a class="link" href="(https://careers\.unops\.org/careersmarketplace/JobDetail/[^"]+)"[^>]*>(.*?)</a>(.*?)</article>', page)
        new = {u: (plain(name), plain(rest)) for u, name, rest in rows if u not in found}
        if not new:
            break
        found.update(new)
        time.sleep(1)
    check(found)
    for u, page in details([u for u, (name, rest) in found.items() if not skip(name) and "Senior Level" not in rest], "General Information"):
        text = plain(page[page.find("General Information"):])
        info = lambda n: (re.search(rf"{n} ; ([^;]*?) ;", text) or ["", ""])[1].strip()
        kind = info("Contract Type")
        special = re.search(r"Experience Requirements[ ;]+Required ; (?:Minimum|At least)(?: of)? ([^;]*?\byears?\b[^;]{5,}?) ;", text)
        special = special[1].strip() if special else ""
        special = special if len(special) < 130 else special[:130].rsplit(" ", 1)[0].rstrip(" (,") + " and similar"
        notes = [f"It also requires {special}." if special else "",
                 "It lists earlier UNOPS experience as a requirement." if re.search(r"(?i)\brequired[ :;]+(?:(?!desired).){0,400}previous unops", text) else ""]
        yield dict(key="unops-" + u.rsplit("/", 1)[1], title=found[u][0], org="UNOPS", place=info(r"Duty Station\(s\)"), url=u, closes=when(info("Posting End Date").replace("-", " "), timezone.utc),
                   text=text[:14000], everyone=not re.search(r"LICA|\bNO-|\bG-|National", kind + " " + info("Contract Level")), sec="intern" if "intern" in kind.lower() else None, via="UNOPS careers",
                   note=" ".join(n for n in notes if n))


def adamsmith(skip):
    """Adam Smith International, which runs several policy and economic programmes in Pakistan."""
    jobs = json.loads(fetch("https://adamsmithinternational1.recruitee.com/api/offers/"))["offers"]
    for d in jobs:
        if not skip(d["title"]):
            yield dict(key=f"asi-{d['id']}", title=d["title"], org="Adam Smith International", place=", ".join(x for x in (d.get("city"), d.get("country")) if x), url=d["careers_url"],
                       closes=when((d.get("close_at") or "")[:10], timezone.utc), text=plain(f"{d.get('description')} ; {d.get('requirements')}"), via="Adam Smith International careers")


def rspn(skip):
    """Rural Support Programmes Network: a table of open jobs, each with a PDF of its terms."""
    page = fetch("https://rspn.org/opportunity/")
    check("Closing Date" in page or "have any open positions" in page)
    for u, title, last, tor in re.findall(r'(?s)<th[^>]*id="\d+"><a href="(https://rspn\.org/opportunity/[^"]+)"[^>]*>(.*?)</a></th>.*?<td>.*?</td>\s*<td>(.*?)</td>\s*<td>(?:<a href="([^"]+\.pdf)")?', page):
        closes = when(plain(last))
        if tor and closes and closes > datetime.now(timezone.utc) and not skip(plain(title)):
            yield dict(key="rspn-" + u.strip("/").rsplit("/", 1)[1], title=plain(title), org="Rural Support Programmes Network (RSPN)", place="Pakistan", url=u, closes=closes, text=re.sub(r"\s+", " ", read_file(tor)), sec="local", via="RSPN careers")


def akrsp(skip):
    """Aga Khan Rural Support Programme. Closed jobs stay on its page, so the last date decides."""
    page = fetch("https://akrsp.org.pk/jobs/")
    cards = re.findall(r'(?s)<h1[^>]*><a href="(https://akrsp\.org\.pk/career/[^"]+)">(.*?)</a>.*?Location: *</b>(.*?)</span>.*?Last Date to Apply: *</b>\s*(\d+)/(\d+)/(\d{4})', page, re.I)
    check(cards)
    for u, title, place, day, month, year in cards:
        closes = when(f"{year}-{month:0>2}-{day:0>2}")
        if closes and closes > datetime.now(timezone.utc) and not skip(plain(title)):
            yield dict(key="akrsp-" + u.strip("/").rsplit("/", 1)[1], title=plain(title), org="Aga Khan Rural Support Programme (AKRSP)", place=f"{plain(place).strip()}, Pakistan", url=u, closes=closes, text=plain(fetch(u))[:14000], sec="local", via="AKRSP careers")


def karandaaz(skip):
    """Karandaaz Pakistan. The page has only links when a job is open."""
    page = fetch("https://www.karandaaz.com.pk/careers/open-positions/")
    check("OPEN POSITIONS" in page.upper())
    links = dict.fromkeys(u for u in re.findall(r'href="(https://(?:www\.)?karandaaz\.com\.pk/careers/open-positions/[^"/]+)/?"', page))
    for u, job in details(list(links), "<h1"):
        title, text = plain(re.search(r"(?s)<h1[^>]*>(.*?)</h1>", job)[1]).strip(" ;"), plain(job)
        last = re.search(r"(?i)(?:deadline|last date|closing date|apply by)[^;]{0,40}?[ :;]+(?:\w+day,? )?(\d{1,2})(?:st|nd|rd|th)? (\w{3})\w*,? (\d{4})", text)
        if title and not skip(title):
            yield dict(key="kdz-" + u.rsplit("/", 1)[1], title=title, org="Karandaaz Pakistan", place="Islamabad, Pakistan", url=u, closes=when(" ".join(last.groups())) if last else None, text=text[:14000], sec="local", via="Karandaaz careers")


def muslim_hands(skip):
    """Muslim Hands Pakistan: one table with the degree, the experience, the last date and a PDF of the full terms for each job."""
    site = "https://jobs.muslimhands.net.pk/"
    page = fetch(site)
    check("Job Openings" in page)
    for row in re.findall(r'(?s)<tr class="rg(?:Alt)?Row".*?</tr>', page):
        title, degree, experience, _, last = [plain(c).strip(" ;") for c in re.findall(r"(?s)<td>(.*?)</td>", row)[:5]]
        closes, terms = when(last), re.search(r'href="(TORs/[^"]+\.pdf)"', row)
        name, place = re.fullmatch(r"(.*?)(?: *\(([^()]*)\))?", title).groups()
        if skip(name) or closes and closes < datetime.now(timezone.utc):
            continue
        text = f"Education: {degree} ; Experience: {experience}"
        try:
            text += " ; " + re.sub(r"\s+", " ", read_file(site + "Applicant/" + html.unescape(terms[1]))) if terms else ""
        except Exception as e:  # the table already has the rules that matter
            print(f"no terms for {title}: {e}")
        yield dict(key="mh-" + re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") + f"-{last}", title=name, org="Muslim Hands", place=f"{place}, Pakistan" if place else "Pakistan",
                   url=site, closes=closes, text=text[:14000], sec="local", via="Muslim Hands careers")


def successfactors(host, org, prefix, skip):
    """ILO and AIIB use the same recruitment system. Their sitemap lists every open job."""
    links = [html.unescape(u) for u in re.findall(r"<loc>([^<]+/job/[^<]+)</loc>", fetch(f"https://{host}/sitemap.xml"))]
    check(links)
    names = {u: urllib.parse.unquote(u.split("/")[-3]).replace("-", " ") for u in links}
    for u, page in details([u for u in links if not skip(names[u])], "joblayouttoken"):
        title = html.unescape((re.search(r'og:title" content="([^"]*)"', page) or ["", names[u]])[1])
        text = plain(page)
        last = re.search(r"(?i)application deadline[^;]*?:\s*(\d{1,2} \w+ \d{4})", text)
        yield dict(key=f"{prefix}-" + u.rstrip("/").rsplit("/", 1)[1], title=title.replace("[", "").replace("]", ":"), org=org, url=u, text=text[:14000],
                   place=(re.search(r"Location: ([^;]+?) ;", text) or ["", "Beijing, China" if org == "AIIB" else ""])[1], closes=when(last[1], timezone.utc) if last else None,
                   everyone=org == "AIIB" or bool(re.search(r"\bP\.?-?[12]\b", title)) or None, via=f"{org} careers")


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
