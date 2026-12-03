"""Cloud monitor: stdlib only, no LLM. Public ATS feeds -> stage-1 rules -> stage-2 JD score -> Telegram alert.
State (public job ids only) lives in state.json and is committed back by the workflow. Secrets: TELEGRAM_TOKEN, TELEGRAM_CHAT.
Usage: python monitor.py [--dry]   (--dry: no Telegram, no state write)"""
import html, json, os, re, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scan import get, parse, INCLUDE, EXCLUDE, loc_ok, canon_id

HERE = os.path.dirname(os.path.abspath(__file__))
TAG = re.compile(r"<[^>]+>")
YRS = re.compile(r"(\d{1,2})\s*(?:\+|-|to|–)?\s*(\d{1,2})?\s*\+?\s*years?", re.I)
CS_HARD = re.compile(r"(bachelor|b\.?tech|b\.?e\b|degree|bs|ms|m\.?tech)[^.]{0,60}(computer science|engineering|cs\b)|"
                     r"(computer science|engineering)[^.]{0,40}(degree|required|mandatory)", re.I)
CODE_HARD = re.compile(r"hands[- ]on (coding|programming|engineering)|proficien\w+ in (python|java|go|c\+\+)|"
                       r"(write|review) (production )?code|software engineering (background|experience)", re.I)
TITLE_PTS = [(r"associate product manager|\bapm\b", 25), (r"product owner", 22), (r"technical (program|project) manager", 22),
             (r"implementation|solutions? consultant|functional consultant", 20), (r"delivery manager|release manager|scrum master", 18),
             (r"business analyst|product analyst", 16), (r"customer success|technical account", 14),
             (r"product manager", 14), (r"program manager|project manager", 12), (r"product operations|chief of staff", 10),
             (r"solutions? (engineer|architect)", 4), (r"engineering manager", -15)]
ALERT_MIN = int(os.environ.get("ALERT_MIN", "65"))
HIGH = 80


def jd_text(ats, slug, j, data_by_url):
    if ats == "greenhouse":
        m = re.search(r"(?:jobs/|gh_jid=)(\d+)", j["url"])
        d = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{m.group(1)}") if m else None
        return TAG.sub(" ", html.unescape(d.get("content", ""))) if d else ""
    return data_by_url.get(j["url"], "")


def score(j, desc):
    sc, notes = 50, []
    for pat, pts in TITLE_PTS:
        if re.search(pat, j["title"], re.I):
            sc += pts
            break
    loc = j["location"] or ""
    sc += 6 if re.search(r"bengaluru|bangalore", loc, re.I) else 4 if re.search(r"global|anywhere|worldwide", loc, re.I) else 0
    ys = [int(m.group(1)) for m in YRS.finditer(desc) if 1 <= int(m.group(1)) <= 20]
    mn = min(ys) if ys else None
    if mn is not None:
        if mn > 5: sc -= 40; notes.append(f"asks {mn}+ yrs")
        elif mn >= 4: sc -= 12; notes.append(f"asks {mn}+ yrs")
        elif mn <= 3: sc += 10; notes.append(f"asks {mn} yrs")
    if CS_HARD.search(desc): sc -= 8; notes.append("CS/eng degree mentioned")
    if CODE_HARD.search(desc): sc -= 20; notes.append("hands-on coding")
    if not desc: notes.append("no JD text")
    return sc, notes


def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT")
    if not (tok and chat):
        print("[no telegram creds] " + text.replace("\n", " | "))
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=15)
        return True
    except Exception as e:
        print("telegram failed", e)
        return False


def main(dry):
    st = json.load(open(os.path.join(HERE, "state.json")))
    if st.get("paused") or os.path.exists(os.path.join(HERE, "PAUSE")):
        print("paused"); return
    cos = json.load(open(os.path.join(HERE, "companies.json")))
    now = time.time()
    fails = []

    def fetch(c):
        return c, get(c["endpoint"])
    found = []
    with ThreadPoolExecutor(12) as ex:
        for c, data in ex.map(fetch, cos):
            if data is None:
                fails.append(c["name"]); continue
            jobs = parse(c["ats"], data)
            by_url = {}
            if c["ats"] == "lever" and isinstance(data, list):
                for j in data:
                    by_url[j.get("hostedUrl", "")] = j.get("descriptionPlain", "") + " " + " ".join(
                        (l.get("text", "") + " " + TAG.sub(" ", l.get("content", ""))) for l in j.get("lists", []))
            elif c["ats"] == "ashby" and isinstance(data, dict):
                for j in data.get("jobs", []):
                    by_url[j.get("jobUrl", "")] = j.get("descriptionPlain") or TAG.sub(" ", j.get("descriptionHtml", ""))
            for j in jobs:
                t = j["title"]
                if not INCLUDE.search(t) or EXCLUDE.search(t) or not loc_ok(j["location"]):
                    continue
                cid = canon_id(c["name"], t)
                if cid in st["seen"]:
                    continue
                found.append((c, j, cid, by_url))
    alerts = []
    for c, j, cid, by_url in found:
        sc, notes = score(j, jd_text(c["ats"], c["name"], j, by_url))
        st["seen"][cid] = now
        if sc >= ALERT_MIN:
            alerts.append((sc, c["name"], j, notes))
    alerts.sort(key=lambda a: -a[0])
    print(f"{len(cos)} feeds ({len(fails)} failed), {len(found)} new relevant, {len(alerts)} alerts")
    for sc, name, j, notes in alerts:
        pub = j["posted"] or "unknown"  # ATS publish/update date; detection time = now
        tag = "HIGH" if sc >= HIGH else "FIT"
        telegram(f"[{tag} {sc}] {name}: {j['title']}\n{j['location']} | posted {pub} | detected {time.strftime('%H:%M UTC', time.gmtime(now))}\n"
                 f"{'; '.join(notes)}\n{j['url']}")
    if not dry:
        json.dump(st, open(os.path.join(HERE, "state.json"), "w"))


if __name__ == "__main__":
    main("--dry" in sys.argv)
