"""Shared helpers for the job monitor: fetching public ATS feeds and the deterministic filters.
Stdlib only, no LLM. Edit the patterns below to change what counts as a match."""
import hashlib, json, re, time, urllib.error, urllib.request

_STOP = re.compile(r"\b(pvt|ltd|llp|inc|limited|private|technologies|technology|solutions|india|the)\b")


def norm(x):
    x = re.sub(r"\(.*?\)", " ", (x or "").lower())
    x = _STOP.sub(" ", x)
    return re.sub(r"[^a-z0-9]+", " ", x).strip()


def canon_id(company, role):
    return hashlib.sha1(f"{norm(company)}|{norm(role)}".encode()).hexdigest()[:16]


def job_id(company, job):
    """One id per posting (its link), so a new opening that reuses an old title still counts as new."""
    key = re.sub(r"[?&](utm_[^&]*|source=[^&]*)", "", job.get("url") or "") or f"{company}|{job.get('title')}"
    return hashlib.sha1(f"{norm(company)}|{key}".encode()).hexdigest()[:16]


UA = {"User-Agent": "Mozilla/5.0 (job-feed-monitor; personal use)"}
ENDPOINTS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{s}",
}

# ---- Role filter (title). Must match INCLUDE and not EXCLUDE.
INCLUDE = re.compile(
    r"product (manager|owner|analyst|operations|specialist)|\bapm\b|associate product|"
    r"program(me)? manager|project manager|technical (program|project)|delivery (manager|lead)|"
    r"release manager|scrum master|business analyst|"
    r"implementation (consultant|manager|specialist|lead|engineer)|onboarding (manager|specialist|consultant)|"
    r"solutions? consultant|functional consultant|customer success|technical account manager|"
    r"chief of staff|product ops", re.I)
EXCLUDE = re.compile(
    r"\b(senior|sr\.?|staff|principal|director|vp|vice president|head of|lead(?! generation)|group product|"
    r"intern(ship)?|manager,? (sales|marketing)|sales|recruit\w*|talent|hr|hris|human resources|people (ops|operations|partner)|"
    r"payroll|benefits|finance|accounting|legal|"
    r"security|devops|data scientist|(ai|ml|software|data|platform|backend|frontend|forward deployed|solutions?) engineer|"
    r"developer|designer|engineering manager|public sector|pubsec|federal|government|clearance|tax|treasury|"
    # industries she is avoiding, when the role itself names them
    r"payments?|lending|loans?|credit|banking|fintech|insurance|travel|edtech|education|"
    # languages she does not list
    r"german|french|spanish|italian|dutch|nordic|portuguese|japanese|korean|mandarin|cantonese|arabic|speaker)\b|"
    r"^manager\b", re.I)

# ---- Location filter: Bangalore, remote, or onsite in Europe / US / UK / Australia / New Zealand.
LOC_BLR = re.compile(r"bengaluru|bangalore", re.I)
LOC_REMOTE = re.compile(r"remote|anywhere|worldwide|work from home|distributed", re.I)
LOC_ABROAD = re.compile(
    r"\b(us|usa|u\.s\.|united states|uk|u\.k\.|united kingdom|england|scotland|london|manchester|edinburgh|"
    r"europe|emea|eu|ireland|dublin|germany|berlin|munich|hamburg|france|paris|netherlands|amsterdam|"
    r"spain|madrid|barcelona|portugal|lisbon|poland|warsaw|krakow|sweden|stockholm|denmark|copenhagen|"
    r"norway|oslo|finland|helsinki|switzerland|zurich|austria|vienna|belgium|brussels|italy|milan|"
    r"czech|prague|estonia|tallinn|lithuania|romania|greece|"
    r"australia|sydney|melbourne|brisbane|perth|new zealand|auckland|wellington|"
    r"new york|nyc|san francisco|bay area|seattle|austin|boston|chicago|denver|los angeles|atlanta|"
    r"miami|washington|texas|california|colorado|massachusetts|illinois|georgia|"
    r"[A-Z][a-z]+, (CA|NY|WA|TX|MA|IL|CO|GA|FL|NC|VA|UT|OR|PA|NJ|AZ|MN|OH|MI))\b", re.I)
LOC_OTHER_IN = re.compile(r"india|mumbai|pune|hyderabad|delhi|gurgaon|gurugram|noida|chennai|kolkata|ahmedabad", re.I)
SKIP_COMPANY = re.compile(r"\b(adp|adpcx|cc33|callcare)\b", re.I)


LOC_NOT = re.compile(r"latam|latin america|canada|toronto|vancouver|brazil|mexico|argentina|colombia|chile|"
                     r"singapore|japan|tokyo|korea|seoul|china|hong kong|taiwan|philippines|indonesia|vietnam|"
                     r"malaysia|thailand|dubai|uae|saudi|israel|tel aviv|south africa|nigeria|kenya|egypt", re.I)


def loc_kind(loc):
    """-> 'bangalore' | 'remote' | 'abroad' | 'india' (no city given) | None (not wanted)."""
    loc = loc or ""
    if LOC_BLR.search(loc):
        return "bangalore"
    if LOC_NOT.search(loc) and not (LOC_ABROAD.search(loc) or re.search(r"\bindia\b", loc, re.I)):
        return None  # only regions she is not targeting
    if LOC_REMOTE.search(loc):
        return "remote"
    if LOC_ABROAD.search(loc) and not LOC_OTHER_IN.search(loc):
        return "abroad"
    if re.fullmatch(r"\W*india\W*", loc, re.I):
        return "india"  # city not given; may be Bangalore
    return None


def loc_ok(loc):
    return loc_kind(loc) is not None


def title_ok(title):
    return bool(INCLUDE.search(title or "")) and not EXCLUDE.search(title or "")


def get(url, timeout=15):
    """-> (data or None, http status or 0 for network error)."""
    req = urllib.request.Request(url, headers=UA)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace")), r.status
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return None, e.code
            status = e.code
        except Exception:
            status = 0
        time.sleep(1.5)
    return None, status


def parse(ats, data):
    """-> list of dict(title, location, url, posted)"""
    out = []
    if ats == "greenhouse" and isinstance(data, dict):
        for j in data.get("jobs", []):
            out.append(dict(title=j.get("title", ""), location=(j.get("location") or {}).get("name", ""),
                            url=j.get("absolute_url", ""), posted=(j.get("first_published") or j.get("updated_at") or "")[:10]))
    elif ats == "lever" and isinstance(data, list):
        for j in data:
            cat = j.get("categories") or {}
            loc = " / ".join(filter(None, [cat.get("location", "")] + (cat.get("allLocations") or [])))
            if (j.get("workplaceType") or "").lower() == "remote":
                loc += " Remote"
            out.append(dict(title=j.get("text", ""), location=loc, url=j.get("hostedUrl", ""),
                            posted=time.strftime("%Y-%m-%d", time.gmtime(j.get("createdAt", 0) / 1000)) if j.get("createdAt") else ""))
    elif ats == "ashby" and isinstance(data, dict):
        for j in data.get("jobs", []):
            locs = [j.get("location", "") or ""] + [(s.get("location") or "") for s in (j.get("secondaryLocations") or [])
                                                     if isinstance(s, dict)]
            loc = " / ".join(filter(None, locs))
            if j.get("isRemote") or (j.get("workplaceType") or "").lower() == "remote":
                loc += " Remote"
            out.append(dict(title=j.get("title", ""), location=loc, url=j.get("jobUrl", ""),
                            posted=(j.get("publishedAt") or "")[:10]))
    elif ats == "workable" and isinstance(data, dict):
        for j in data.get("jobs", []):
            loc = ", ".join(filter(None, [j.get("city"), j.get("state"), j.get("country")]))
            if j.get("telecommuting"):
                loc += " Remote"
            out.append(dict(title=j.get("title", ""), location=loc, url=j.get("url", ""),
                            posted=(j.get("published_on") or "")[:10]))
    return out
