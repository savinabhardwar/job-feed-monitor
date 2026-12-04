Public ATS job monitor (stdlib Python, no LLM, no AI cost). Contains only public company feed URLs and public job ids.
Never commit secrets, resumes or candidate data here.

Every 10 minutes GitHub Actions reads the public Greenhouse, Lever, Ashby and Workable job boards of the companies in
`companies.json`, keeps roles that match the title and location rules in `scan.py`, scores them in `monitor.py`, and alerts
on new ones.

Alerts go to:
- Telegram, once repo secrets `TELEGRAM_TOKEN` and `TELEGRAM_CHAT` are set.
- A GitHub issue per run with matches, once repo variable `ALERT_ISSUES` is `1` (GitHub emails you about new issues).
- Always: the run's summary in the Actions tab.

Add a company: append `{"name": "<board slug>", "ats": "auto"}` to `companies.json`. Boards that are not found 3 runs in a
row are parked and named in the run summary. Raise or lower the alert bar with repo variable `ALERT_MIN` (default 65).
GitHub's own timer fires rarely for short intervals, so each run scans 5 times, 10 minutes apart, then starts the
next run; an hourly schedule restarts the chain if it breaks.
Pause: set `"paused": true` in `state.json`; the chain stops after the current run.
