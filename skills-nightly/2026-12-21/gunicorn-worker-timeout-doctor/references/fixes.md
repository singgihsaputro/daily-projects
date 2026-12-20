# Fixes by cause

## How a Gunicorn timeout works

The master expects each worker to touch its heartbeat file at least every `timeout` seconds (default 30). A sync
worker only does that between requests, so a single request longer than `timeout` gets the worker aborted:

1. `[CRITICAL] WORKER TIMEOUT (pid:N)`: the master sends SIGABRT.
2. Gunicorn 20.1+: the worker logs `[ERROR] Error handling request /path` and the traceback of where it was,
   ending in `handle_abort` and `SystemExit: 1`. The frame just above the library frames is the app line to fix.
3. `Worker (pid:N) was sent SIGABRT!`, then `Booting worker with pid: M`.
4. If the worker does not exit (blocked in C code), the master sends SIGKILL on the next check:
   `Worker (pid:N) was sent SIGKILL! Perhaps out of memory?` - here not OOM, but a stuck worker.

A SIGKILL with no `WORKER TIMEOUT` for that pid is the kernel OOM killer (or a container memory limit). Confirm with
`dmesg -T | grep -i "killed process"` or `kubectl describe pod` (Last State: OOMKilled).

nginx in front shows it as `upstream prematurely closed connection` (502) when Gunicorn kills first, and
`upstream timed out (110)` (504) when nginx's `proxy_read_timeout` (default 60s) runs out first.

## Outbound HTTP

```python
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

session = requests.Session()
session.mount("https://", HTTPAdapter(max_retries=Retry(total=2, backoff_factor=0.5, status_forcelist=[502, 503, 504])))
resp = session.get(url, timeout=(3.05, 10))   # (connect, read) seconds; requests has no default timeout
```

httpx defaults to 5 seconds, but `timeout=None` turns it off: `httpx.Client(timeout=httpx.Timeout(10.0, connect=3.0))`.
`urllib.request.urlopen(url, timeout=10)`.

## Database

- PostgreSQL / psycopg2: `psycopg2.connect(dsn, connect_timeout=5, options="-c statement_timeout=20000")`.
- Django (PostgreSQL): `DATABASES["default"]["OPTIONS"] = {"connect_timeout": 5, "options": "-c statement_timeout=20000"}`.
- SQLAlchemy: `create_engine(url, pool_timeout=10, connect_args={"options": "-c statement_timeout=20000"})`.
- MySQL: `SET SESSION max_execution_time = 20000` (SELECT only); PyMySQL `read_timeout=20`.
- Find the query: `EXPLAIN (ANALYZE, BUFFERS)` in PostgreSQL, `EXPLAIN ANALYZE` in MySQL 8; Django
  `connection.queries` or django-debug-toolbar for N+1 loops.

## Redis

`redis.Redis(host=..., socket_connect_timeout=2, socket_timeout=5)`; django-redis:
`"OPTIONS": {"SOCKET_CONNECT_TIMEOUT": 2, "SOCKET_TIMEOUT": 5}`. Avoid `KEYS *` and blocking pops in requests.

## AWS and other cloud SDKs

```python
from botocore.config import Config
s3 = boto3.client("s3", config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3}))
```

For large files, hand the browser a presigned URL instead of streaming through the worker.

## Long work: move it out of the request

Exports, reports, emails, image processing and third-party syncs belong in a queue:

```python
# tasks.py (Celery)
@app.task
def export_invoices(month, user_id): ...

# view
task = export_invoices.delay(month, request.user.id)
return JsonResponse({"task_id": task.id}, status=202)   # the page polls for the result
```

RQ (`queue.enqueue(fn, ...)`) and Dramatiq work the same way.

## Worker settings

| Situation | Setting |
|---|---|
| I/O-bound app (waits on APIs and DB) | `worker_class = "gthread"`, `threads = 4`, `workers = 2 * CPUs + 1` or fewer if memory is tight |
| gevent/eventlet worker timing out | something blocks the loop: psycopg2 needs `psycogreen`, mysqlclient needs PyMySQL; CPU work blocks all requests on that worker |
| Behind nginx | `proxy_read_timeout` a few seconds longer than Gunicorn `timeout`, so Gunicorn logs the traceback |
| Docker | `--worker-tmp-dir /dev/shm` keeps the heartbeat off the overlay filesystem |
| Memory grows over time | `max_requests = 1000`, `max_requests_jitter = 100` |
| OOM kills | fewer workers, threads instead of processes, `preload_app = True`, stream large responses |
| One endpoint is legitimately slow | give it its own Gunicorn service with a longer timeout rather than raising it for every route |

Memory needed is roughly `workers x RSS of one worker` (plus the master). Check RSS with
`ps -o pid,rss,cmd -C gunicorn`.

## uWSGI

- `harakiri = 30` is the request time limit; `harakiri-verbose = true` and `py-tracebacker = /tmp/tbsocket.`
  (then `uwsgi --connect-and-read /tmp/tbsocket.1`) show where a worker is stuck.
- `DAMN ! worker N died, killed by signal 9` right after a HARAKIRI for the same pid is the harakiri kill itself;
  without one it is usually the OOM killer.
- `listen queue ... full` means all workers were busy: fix the slow requests, then raise `listen` together with
  `net.core.somaxconn`.
- `reload-on-rss = 512` recycles workers above 512 MB.
- Keep nginx `uwsgi_read_timeout` above `harakiri`.

## Boot failures

`Worker failed to boot` follows an exception in `Exception in worker process`; the last line of that traceback is
the cause. Usual ones: `ModuleNotFoundError` (package not installed in the image or venv Gunicorn runs from, or wrong
`--chdir`), `Failed to find attribute 'app' in 'main'` (the part after the colon in `module:variable` is wrong),
`ImproperlyConfigured` or `KeyError` on an environment variable read at import time. Reproduce outside Gunicorn with
`python -c "import myproject.wsgi"` in the same environment.
