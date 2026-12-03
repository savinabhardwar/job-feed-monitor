"""Deterministic job discovery over public ATS APIs. Stdlib only, no LLM.
  python -I engine/scan.py discover [slugs.txt]   # probe slugs against Greenhouse/Lever/Ashby/Workable, store hits in companies
  python -I engine/scan.py scan [--tier N]        # fetch feeds of monitored companies, store NEW relevant jobs
  python -I engine/scan.py new                    # list jobs discovered and not yet evaluated (stage1='pass')
"""
import json, os, re, sys, time, urllib.request, hashlib
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_STOP = re.compile(r"\b(pvt|ltd|llp|inc|limited|private|technologies|technology|solutions|india|the)\b")


def norm(x):
    x = re.sub(r"\(.*?\)", " ", (x or "").lower())
    x = _STOP.sub(" ", x)
    return re.sub(r"[^a-z0-9]+", " ", x).strip()


def canon_id(company, role):
    return hashlib.sha1(f"{norm(company)}|{norm(role)}".encode()).hexdigest()[:16]


UA = {"User-Agent": "Mozilla/5.0 (job-engine; personal use)"}
ENDPOINTS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{s}",
}
# Stage-1 rule filter (deterministic). Role must match INCLUDE and not EXCLUDE.
INCLUDE = re.compile(r"product (manager|owner|analyst|operations|specialist)|program(me)? manager|project manager|"
                     r"delivery (manager|lead)|release manager|scrum master|business analyst|implementation|"
                     r"solutions? (consultant|engineer|architect)|technical account|customer success|"
                     r"engineering manager|chief of staff|product ops|apm\b|functional consultant", re.I)
EXCLUDE = re.compile(r"\b(senior|sr\.?|staff|principal|director|vp|vice president|head of|lead(?! generation)|"
                     r"intern(ship)?|manager,? (sales|marketing)|sales|recruit|talent|hr |finance|legal|"
                     r"security engineer|devops|data scientist|software engineer|designer)\b", re.I)
LOC_IN = re.compile(r"bengaluru|bangalore|india", re.I)
LOC_GLOBAL = re.compile(r"anywhere|worldwide|global|apac|asia", re.I)
LOC_OTHER = re.compile(r"(us|usa|u\.s\.|united states|canada|toronto|uk|united kingdom|london|germany|de-|france|poland|spain|"
                       r"netherlands|ireland|colombia|mexico|brazil|singapore|australia|japan|emea|latam|europe|new york|"
                       r"san francisco|seattle|austin|boston|chicago|texas|california|washington|ontario|dublin|paris|berlin)", re.I)


def loc_ok(loc):
    loc = loc or ""
    if LOC_IN.search(loc):
        return True
    return bool(LOC_GLOBAL.search(loc)) and not LOC_OTHER.search(loc)


def get(url, timeout=12):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def parse(ats, data):
    """-> list of dict(title, location, url, posted)"""
    out = []
    if ats == "greenhouse" and isinstance(data, dict):
        for j in data.get("jobs", []):
            out.append(dict(title=j.get("title", ""), location=(j.get("location") or {}).get("name", ""),
                            url=j.get("absolute_url", ""), posted=(j.get("updated_at") or "")[:10]))
    elif ats == "lever" and isinstance(data, list):
        for j in data:
            out.append(dict(title=j.get("text", ""), location=(j.get("categories") or {}).get("location", "") or "",
                            url=j.get("hostedUrl", ""),
                            posted=time.strftime("%Y-%m-%d", time.gmtime(j.get("createdAt", 0) / 1000)) if j.get("createdAt") else ""))
    elif ats == "ashby" and isinstance(data, dict):
        for j in data.get("jobs", []):
            loc = j.get("location", "") or ""
            if j.get("isRemote"):
                loc += " Remote"
            out.append(dict(title=j.get("title", ""), location=loc, url=j.get("jobUrl", ""),
                            posted=(j.get("publishedAt") or "")[:10]))
    elif ats == "workable" and isinstance(data, dict):
        for j in data.get("jobs", []):
            out.append(dict(title=j.get("title", ""), location=", ".join(filter(None, [j.get("city"), j.get("country")])),
                            url=j.get("url", ""), posted=(j.get("published_on") or "")[:10]))
    return out


