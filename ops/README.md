# 06:00 launcher

`launch_apt_watch.py` is a reference copy. The live copy sits outside OneDrive and outside AppData at
`%USERPROFILE%\.apt-watch\launch_apt_watch.py`. The Task Scheduler job `APT_WATCH_Daily_Collection` runs

    pythonw.exe "%USERPROFILE%\.apt-watch\launch_apt_watch.py" -- --manifest "<project>\data\fixed-110-panel.json" --workers 2 --timeout 10800

with working directory `%USERPROFILE%\.apt-watch`. It logs to `%USERPROFILE%\.apt-watch\heartbeat.log`, waits for the
OneDrive project files (15 min) and the network (10 min), then runs `scripts/run_daily_unattended.py`.

Why not AppData: files written under AppData from a packaged (MSIX) app, such as the Claude desktop app, are redirected
into that app's private storage. Task Scheduler cannot see them (0x8007010B / exit 2 on 2026-11-20). The same applies
to `playwright install`: browsers installed from such a session are invisible to the scheduled run, so the collector
uses the system Chrome (`--channel chrome`) and retries its launch up to 3 times with a 60 s timeout.

Morning check: `heartbeat.log` -> `data/logs/unattended_<day>_*.summary.json` -> `data/logs/collector/<day>/worker_*.log`.

The launcher starts children with `CREATE_NO_WINDOW`, UTF-8 and unbuffered output. Bootstrap failures
are recorded in `%USERPROFILE%\.apt-watch\child_bootstrap.log`; collector progress is streamed into
the unattended log. A nonzero abnormal child exit is reconciled immediately when the launcher survives.
After a full reboot, the next run reconciles dead RUNNING summaries; live PIDs are left untouched.
The OS lock `data/logs/unattended.lock` rejects overlapping unattended runs (exit 4), and is released
by Windows even after a forced shutdown. Keep Scheduler's `IgnoreNew` policy as a second guard.

An interrupted parallel run leaves committed data in `data/staging/<day>/<stamp>/worker_*.sqlite3`
(including WAL files). Resume recovers these before selecting pending targets, verifies integrity,
keeps the original day, and never overwrites a successful main batch with an older staging attempt.
Back up the main DB with SQLite's online backup API and preserve staging DB/WAL files before manual
recovery. With no collectors running, `parallel_collector.recover_staging(day, db_path)` can recover
an older interrupted day without making any network request; run `observation_quality.assess_day`
afterwards. Never run today's collector with a past `--day` to fill a historical gap.

The pool, sequential retry and quality recheck stop their own process trees on timeout, including
browser descendants. They do not kill other Chrome instances. Raw staging data is retained and
collection/publication quality thresholds are unchanged. Exit 0 alone does not prove publication:
check the summary's gate, push, Pages status and source dates in the public payload.

On this 8 GB PC, the Scheduler priority was changed from 7 (BelowNormal) to 4 (Normal)
after observing 100% CPU load, about 160 MB available RAM, and four-minute driver startup
on 2026-12-07. The task XML is backed up before local settings changes; the 06:00 trigger,
IgnoreNew policy, wake behavior and six-hour limit are preserved. This does not prevent
an explicit user restart, which Windows event 1074 confirmed caused the 2026-12-06 exit.

Recovered partial days are also excluded from public asking-price transitions and series:
days must meet the existing 95% VALID-panel gate, and only their VALID complexes are used.
The raw batches and listings remain in SQLite for audit and later inspection.

The launcher records the actual child code but returns Scheduler success for a completed
quality hold (child 1) or a rejected overlapping run (child 4). These outcomes must not
trigger Scheduler's three whole-pipeline retries. Infrastructure failures retain their
nonzero status and the existing restart policy.

Each collection attempt budgets five minutes for page loading and group expansion;
individual expansion clicks wait at most five seconds, with progress logged every ten
buttons. Exhausting the budget fails the attempt rather than accepting a truncated result.
HTTP 403 retains its existing bounded backoff. HTTP 429 stops all Naver requests for the
run, including the pool, sequential fallback and quality recheck. The launcher uses DNS
for network readiness and skips that check during a hold. Browser requests use Chrome's
default identity. Already committed rows can still be assessed offline.

`data/logs/naver_rate_limits.sqlite3` stores the source response time, Retry-After and
earliest eligible time separately from listing observations. A new run honors either
form of Retry-After (delta seconds or an HTTP date). With no usable header, the next
scheduled 06:00 KST is the local retry opportunity. Source recovery remains unconfirmed.
The unattended summary records SOURCE_RATE_LIMITED and child code 76. The launcher
maps it to Scheduler code 0 to avoid whole-run retries. The existing 95% publication
gate still applies, and a source-limited run withholds publication.

The 06:00 KST fallback is an eligibility floor. The Windows task sets the actual start time.
For 24 hours after a previous hold expires, the pool uses one staged worker to avoid a
simultaneous browser restart. No extra run is scheduled. Another 429 stops the run and
renews the hold. The original worker count applies outside this window. A single worker
can still receive a 429. Recovery requires actual source and publication checks.

Article readiness waits up to sixty seconds within that same attempt budget. A temporary
`매물 0개 / 로딩중` placeholder is not a confirmed empty result; incomplete sale cards
also fail the attempt rather than being labeled as zero sale listings.
