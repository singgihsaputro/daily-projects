---
name: gunicorn-worker-timeout-doctor
description: Explains Gunicorn "[CRITICAL] WORKER TIMEOUT", "was sent SIGKILL! Perhaps out of memory?", "Worker failed to boot" and uWSGI HARAKIRI from the logs you already have. Groups timed-out requests by URL and by what the worker was waiting on (an outbound HTTP call without a timeout, a database query, Redis, a cloud SDK, SMTP, a subprocess, a lock, time.sleep or CPU work in the app's own code), with the app file, line and code that was stuck. Tells OOM kills (confirmed by dmesg) apart from timed-out workers that ignored the abort, finds the import error behind boot failures, and checks the settings - Gunicorn timeout longer than nginx proxy_read_timeout, too few sync workers, gevent workers blocked by C drivers, timeout 0 or 300+, max_requests without jitter, too many workers for the CPUs. Reads plain, journalctl, docker compose and kubectl logs, gunicorn.conf.py, Dockerfile CMD, Procfile and nginx error logs. Use when a Django, Flask or FastAPI app on Gunicorn or uWSGI returns 502/504 or workers keep restarting.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Gunicorn Worker Timeout Doctor

`scripts/gunicorn_doctor.py` reads Gunicorn and uWSGI logs, kernel OOM lines, nginx error logs and the Gunicorn
settings, and reports each cause with the change to make. Python 3.8+, standard library only, no network calls.
It does not connect to the server or run the app.

## What to collect

Each item is optional; give what you have. The type of each file is detected from its content.

| Item | How to get it |
|---|---|
| Gunicorn error log | `--error-logfile` path, `journalctl -u <service> --since "2 hours ago" > gunicorn.log`, `docker compose logs web > gunicorn.log`, `kubectl logs <pod> --previous > gunicorn.log` |
| Settings | `gunicorn.conf.py`, the Dockerfile, Procfile, systemd unit or compose file with the `gunicorn ...` command, or pass it with `--cmd "gunicorn app:app -w 4 --timeout 60"` |
| Kernel OOM lines | `dmesg -T \| grep -i -E "killed process\|oom" > dmesg.txt` (on Kubernetes: `kubectl describe pod`, look for OOMKilled) |
| nginx | the error log (`/var/log/nginx/error.log`) and the site config with `proxy_read_timeout` |
| uWSGI | its log file or `journalctl -u uwsgi` output |

Use the log from the time of the failure and keep the lines after each `WORKER TIMEOUT`: Gunicorn 20.1+ prints the
traceback of where the worker was stuck there. Tracebacks show file paths and code lines but no request data.

## Steps

1. Run it on everything collected:
   ```bash
   python3 scripts/gunicorn_doctor.py gunicorn.log gunicorn.conf.py dmesg.txt /etc/nginx/sites-enabled/app.conf nginx-error.log
   ```
   Options: `--cmd "gunicorn ..."` (repeatable), `--cpus N` (CPUs of the host or container limit, for the
   workers check), `--json`. A log can be piped on stdin with `-`. `.gz` files are read directly.
   Exit codes: `0` nothing to fix, `1` problems found, `2` input not recognised.
2. Read the **Verdict** and the **Timed-out requests** table: each row is a URL, what the worker was waiting on
   and the line of app code that started the wait.
3. Read the findings, errors first. Each one has the evidence (pids, timestamps, URLs) and a **Fix**.
4. Fix the code, not the timeout. Open the file and line from the table and apply the fix for its category
   (`references/fixes.md` has code for requests, httpx, psycopg2, Django, SQLAlchemy, redis-py, boto3 and
   Celery). Raise `timeout` only for an endpoint that is legitimately slow, and then line it up with nginx.
5. Apply the settings changes the report lists (worker class, threads, workers, jitter, nginx timeout) and
   restart Gunicorn (`kill -HUP <master pid>` reloads the config and workers).
6. Verify: call the slow endpoint again, then run the script on the new log; the timeouts for that URL should be gone.

## What to output

The verdict, then the timed-out requests table, then each finding with its evidence and the exact change: the
code edit at the file and line shown (for example `requests.get(url, timeout=(3.05, 10))`), the setting with its
new value, or the command to run. Say which causes are confirmed by the log (a traceback, a kernel OOM line) and
which are likely (SIGKILL without dmesg lines).

## Limits

- Needs Gunicorn's own log format (`[time] [pid] [LEVEL] message`); a custom `logconfig` that changes it is not
  read. Access logs are not used: the request URL comes from the timeout traceback.
- Gunicorn before 20.1 logs no traceback for a timeout, so the report can say that workers timed out but not where;
  the fix lists how to capture it (py-spy, faulthandler).
- "Waiting on" is decided from the library frames in the traceback; code that wraps a client in its own module
  shows as the wrapper's category or as CPU work.
- Settings computed at runtime in gunicorn.conf.py (other than `multiprocessing.cpu_count() * 2 + 1` and
  `int(os.environ.get(..., default))`) are not evaluated; pass the real values with `--cmd`.
- uWSGI support covers harakiri, worker deaths, a full listen queue, a missing app and SIGPIPE lines, not its settings.
- It explains and suggests; it does not edit code or restart services.
