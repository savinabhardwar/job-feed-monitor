"""Cloud monitor: stdlib only, no LLM.
Public ATS feeds -> title/location rules -> job-description score -> alert (Telegram and/or GitHub issue).

State (public job ids only) lives in state.json and is committed back by the workflow.
companies.json entries: {"name": slug, "ats": "greenhouse"|"lever"|"ashby"|"workable"|"auto"}.
"auto" probes Greenhouse, Lever and Ashby once and remembers which board exists.
Boards that answer 404 three runs in a row are parked and listed in the run summary.

Alerts:
  - Telegram, when secrets TELEGRAM_TOKEN and TELEGRAM_CHAT are set.
  - A GitHub issue per run with matches, when repo variable ALERT_ISSUES is "1" (uses the built-in GITHUB_TOKEN).
  - Always: the run's summary page in the Actions tab.
Usage: python monitor.py [--dry]   (--dry: no alerts, no state write)"""
import html, json, os, re, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scan import ENDPOINTS, SKIP_COMPANY, get, job_id, loc_kind, parse, title_ok

HERE = os.path.dirname(os.path.abspath(__file__))
TAG = re.compile(r"<[^>]+>")
YRS = re.compile(r"(\d{1,2})\s*(?:\+|-|to|–)?\s*(\d{1,2})?\s*\+?\s*years?", re.I)
CS_HARD = re.compile(r"(bachelor|b\.?tech|b\.?e\b|degree|bs|ms|m\.?tech)[^.]{0,60}(computer science|engineering|cs\b)|"
                     r"(computer science|engineering)[^.]{0,40}(degree|required|mandatory)", re.I)
CODE_HARD = re.compile(r"hands[- ]on (coding|programming|engineering)|proficien\w+ in (python|java|go|c\+\+)|"
                       r"(write|review) (production )?code|software engineering (background|experience)", re.I)
NO_SPONSOR = re.compile(r"(not|unable to|cannot|can't|won't|will not)\s+(provide|offer|support|sponsor)\w*\s+(visa|sponsorship|work (permit|authori[sz]ation))|"
                        r"without (the need for )?(visa )?sponsorship|must (be|have) (legally )?(authori[sz]ed|eligible|the right) to work|"
                        r"(us|u\.s\.) citizen(ship)? (is )?required|security clearance", re.I)
SPONSOR = re.compile(r"(visa|relocation) (sponsorship|support|assistance) (is )?(available|provided|offered)|we (sponsor|offer) visas?|"
                     r"relocation (package|support)", re.I)
INDUSTRY_JD = re.compile(r"\b(lending|loan origination|nbfc|neobank|credit card issuing|edtech|online learning platform|"
                         r"travel booking|online travel)\b", re.I)
TITLE_PTS = [(r"associate product manager|\bapm\b", 25), (r"product owner", 22), (r"technical (program|project) manager", 22),
             (r"implementation|solutions? consultant|functional consultant|onboarding", 20),
             (r"delivery manager|release manager|scrum master", 18),
             (r"business analyst|product analyst", 16), (r"customer success|technical account", 14),
             (r"product manager", 14), (r"program(me)? manager|project manager", 12), (r"product operations|chief of staff", 10)]
ALERT_MIN = int(os.environ.get("ALERT_MIN") or "65")
HIGH = 80
PARK_AFTER = 3  # consecutive 404s before a board is parked


def jd_text(ats, slug, j, data_by_url):
    if ats == "greenhouse":
        m = re.search(r"(?:jobs/|gh_jid=)(\d+)", j["url"])
        d, _ = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{m.group(1)}") if m else (None, 0)
        return TAG.sub(" ", html.unescape(d.get("content", ""))) if d else ""
    return data_by_url.get(j["url"], "")


def score(j, desc, kind):
    sc, notes = 50, []
    for pat, pts in TITLE_PTS:
        if re.search(pat, j["title"], re.I):
            sc += pts
            break
    sc += {"bangalore": 6, "remote": 4, "abroad": 2, "india": -4}.get(kind, 0)
    if kind == "india": notes.append("city not given (India)")
    ys = [int(m.group(1)) for m in YRS.finditer(desc) if 1 <= int(m.group(1)) <= 20]
    mn = min(ys) if ys else None
    if mn is not None:
        if mn > 6: sc -= 40; notes.append(f"asks {mn}+ yrs")
        elif mn >= 5: sc -= 12; notes.append(f"asks {mn}+ yrs")
        elif mn == 4: sc -= 4; notes.append("asks 4+ yrs")
        else: sc += 10; notes.append(f"asks {mn} yrs")
    if CS_HARD.search(desc): sc -= 8; notes.append("CS/eng degree mentioned")
    if CODE_HARD.search(desc): sc -= 20; notes.append("hands-on coding")
    if INDUSTRY_JD.search(desc): sc -= 15; notes.append("fintech/edtech/travel product")
    remote_region = kind == "remote" and not re.search(r"india|anywhere|worldwide|global", j["location"], re.I) and \
        re.search(r"\b(us|usa|united states|north america|uk|united kingdom|europe|emea|eu|germany|australia)\b|"
                  r"-\s*(ca|tx|ny|wa)\b|chicago|seattle|houston|boston|san francisco", j["location"], re.I)
    if remote_region:
        sc -= 10; notes.append("remote but country-limited")
    if kind == "abroad" or remote_region:
        if NO_SPONSOR.search(desc): sc -= 25; notes.append("no visa sponsorship")
        elif SPONSOR.search(desc): sc += 5; notes.append("mentions visa/relocation support")
    if not desc: notes.append("no JD text")
    return sc, notes


def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT")
    if not (tok and chat):
        return False
    ok = True
    for chunk in [text[i:i + 3900] for i in range(0, len(text), 3900)]:
        data = urllib.parse.urlencode({"chat_id": chat, "text": chunk, "disable_web_page_preview": "true"}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=15)
        except Exception as e:
            print("telegram failed:", type(e).__name__)
            ok = False
    return ok


def github_issue(title, body):
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if os.environ.get("ALERT_ISSUES") != "1" or not (tok and repo):
        return False
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues", method="POST",
                                 data=json.dumps({"title": title, "body": body, "labels": ["job-alert"]}).encode(),
                                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
    try:
        urllib.request.urlopen(req, timeout=15)
        return True
    except Exception as e:
        print("issue failed:", type(e).__name__)
        return False


def summary(md):
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        with open(p, "a") as f:
            f.write(md + "\n")


def resolve(c, st):
    """-> list of (ats, url) to try for this company."""
    ats = c.get("ats", "auto")
    if ats != "auto":
        return [(ats, c.get("endpoint") or ENDPOINTS[ats].format(s=c["name"]))]
    known = st["boards"].get(c["name"], {}).get("ats")
    if known:
        return [(known, ENDPOINTS[known].format(s=c["name"]))]
    return [(a, ENDPOINTS[a].format(s=c["name"])) for a in ("greenhouse", "lever", "ashby")]


def main(dry):
    st = json.load(open(os.path.join(HERE, "state.json")))
    if st.get("paused") or os.path.exists(os.path.join(HERE, "PAUSE")):
        print("paused"); return
    st.setdefault("seen", {}); st.setdefault("boards", {})
    migrating = st.get("key") != "posting"
    if migrating:  # ids used to be company+title, which hid new openings that reuse a title; re-learn by posting link
        st["seen"] = {}
    seen_before = len(st["seen"]); boards_before = json.dumps(st["boards"], sort_keys=True)
    cos = [c for c in json.load(open(os.path.join(HERE, "companies.json")))
           if not SKIP_COMPANY.search(c["name"]) and not st["boards"].get(c["name"], {}).get("parked")]
    now = time.time()
    fails, parked_now = [], []

    def fetch(c):
        last = 0
        for ats, url in resolve(c, st):
            data, status = get(url)
            # Lever answers [] and Ashby {"jobs": []} for unknown slugs on some boards; accept only boards with content
            if data is not None and (c.get("ats", "auto") != "auto" or parse(ats, data)):
                return c, ats, data, status
            last = status if data is None else 404
        return c, None, None, last

    found, ok_boards, run_ids = [], [], set()
    with ThreadPoolExecutor(12) as ex:
        for c, ats, data, status in ex.map(fetch, cos):
            b = st["boards"].setdefault(c["name"], {})
            if data is None:
                if status in (404, 410):
                    b["misses"] = b.get("misses", 0) + 1
                    if b["misses"] >= PARK_AFTER:
                        b["parked"] = True; parked_now.append(c["name"])
                else:
                    fails.append(c["name"])
                continue
            b.pop("misses", None)
            ok_boards.append(c["name"])
            if c.get("ats", "auto") == "auto":
                b["ats"] = ats
            by_url = {}
            if ats == "lever" and isinstance(data, list):
                for j in data:
                    by_url[j.get("hostedUrl", "")] = (j.get("descriptionPlain") or "") + " " + " ".join(
                        (l.get("text", "") + " " + TAG.sub(" ", l.get("content", ""))) for l in j.get("lists", []))
            elif ats == "ashby" and isinstance(data, dict):
                for j in data.get("jobs", []):
                    by_url[j.get("jobUrl", "")] = j.get("descriptionPlain") or TAG.sub(" ", j.get("descriptionHtml", "") or "")
            for j in parse(ats, data):
                kind = loc_kind(j["location"])
                if not title_ok(j["title"]) or not kind:
                    continue
                cid = job_id(c["name"], j)
                if cid in st["seen"] or cid in run_ids:
                    continue
                run_ids.add(cid)
                found.append((c, ats, j, kind, cid, by_url))

    fresh_cut = time.strftime("%Y-%m-%d", time.gmtime(now - 2 * 86400))
    alerts = []
    for c, ats, j, kind, cid, by_url in found:
        st["seen"][cid] = now
        if (migrating or not st["boards"].get(c["name"], {}).get("first_seen")) and (j["posted"] or "0") < fresh_cut:
            continue  # first scan of a board (or of the wider filters): only alert on postings from the last 2 days
        sc, notes = score(j, jd_text(ats, c["name"], j, by_url), kind)
        if sc >= ALERT_MIN:
            alerts.append((sc, c["name"], j, notes))
    if ok_boards:
        st["key"] = "posting"
    for name in ok_boards:
        st["boards"].setdefault(name, {}).setdefault("first_seen", int(now))
    alerts.sort(key=lambda a: -a[0])

    # forget ids older than 120 days so a long-running posting can come back if it is re-posted
    cutoff = now - 120 * 86400
    st["seen"] = {k: v for k, v in st["seen"].items() if v >= cutoff}

    stamp = time.strftime("%d %b %H:%M UTC", time.gmtime(now))
    line = f"{len(cos)} boards ({len(fails)} unreachable), {len(found)} new relevant, {len(alerts)} alerts"
    print(line)
    md = [f"### Job scan {stamp}", line, ""]
    if fails: md.append(f"Unreachable this run: {', '.join(sorted(fails))}")
    if parked_now: md.append(f"Parked (board not found {PARK_AFTER} runs in a row): {', '.join(sorted(parked_now))}")

    if alerts:
        rows, plain = [], []
        for sc, name, j, notes in alerts:
            tag = "HIGH" if sc >= HIGH else "FIT"
            rows.append(f"| {tag} {sc} | {name} | [{j['title']}]({j['url']}) | {j['location'] or '-'} | {j['posted'] or '-'} | {'; '.join(notes)} |")
            plain.append(f"[{tag} {sc}] {name}: {j['title']}\n{j['location']} | posted {j['posted'] or 'unknown'}\n"
                         f"{'; '.join(notes)}\n{j['url']}")
        table = "| Fit | Company | Role | Location | Posted | Notes |\n|---|---|---|---|---|---|\n" + "\n".join(rows)
        md += ["", table]
        print("\n\n".join(plain))
        if not dry:
            sent = telegram(f"{len(alerts)} new job match(es), {stamp}\n\n" + "\n\n".join(plain))
            filed = github_issue(f"{len(alerts)} new job match(es) - {stamp}", table)
            if not (sent or filed):
                print("No alert channel set: add Telegram secrets or set repo variable ALERT_ISSUES=1. Matches are in this run's summary.")
    summary("\n".join(md))

    if not dry:
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        changed = (len(found) or st.get("heartbeat") != today or seen_before != len(st["seen"])
                   or boards_before != json.dumps(st["boards"], sort_keys=True))
        st["heartbeat"] = today  # one commit a day keeps GitHub from switching off the schedule after 60 quiet days
        if changed:
            json.dump(st, open(os.path.join(HERE, "state.json"), "w"), indent=0, sort_keys=True)


if __name__ == "__main__":
    main("--dry" in sys.argv)
