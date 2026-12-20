import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "gunicorn_doctor.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import gunicorn_doctor  # noqa: E402


def fx(*names):
    return [os.path.join(FIX, n) for n in names]


def run_json(*args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = gunicorn_doctor.main(list(args) + ["--json"])
    return code, json.loads(buf.getvalue())


def causes(report):
    return [f["cause"] for f in report["findings"]]


class TimeoutTests(unittest.TestCase):
    def test_timeouts_grouped_by_what_the_worker_waited_on(self):
        code, r = run_json(*fx("timeouts.log", "gunicorn.conf.py", "nginx_site.conf", "nginx_error.log"))
        self.assertEqual(code, 1)
        reqs = {(t["request"], t["waiting_on"]): t for t in r["timed_out_requests"]}
        http = reqs[("/api/invoices/export", "http")]
        self.assertEqual(http["count"], 2)
        self.assertIn("billing/views.py:88 in export_invoices()", http["app_frame"])
        self.assertIn("requests.get", http["code"])
        db = reqs[("/reports/monthly", "db")]
        self.assertIn("psycopg2", db["library_frame"])
        self.assertEqual(r["summary"]["worker_timeouts"], 4)
        self.assertEqual(causes(r)[0], "timeout-http")

    def test_sigkill_after_timeout_is_stuck_worker_not_oom(self):
        _code, r = run_json(*fx("timeouts.log"))
        c = causes(r)
        self.assertIn("stuck-in-c", c)
        self.assertNotIn("oom", c)
        # pid 22 was SIGKILLed, so it is not also reported as an untraced timeout
        self.assertNotIn("timeout-unknown", c)

    def test_settings_checks(self):
        _code, r = run_json(*fx("timeouts.log", "gunicorn.conf.py", "nginx_site.conf"))
        c = causes(r)
        self.assertIn("setting-concurrency", c)
        self.assertIn("setting-jitter", c)
        self.assertNotIn("setting-mismatch", c)  # timeout 30 < nginx 60

    def test_gunicorn_timeout_longer_than_nginx_and_gevent(self):
        _code, r = run_json(*fx("timeouts.log", "nginx_site.conf"),
                            "--cmd", "gunicorn kopiloka.app:app --timeout 120 -k gevent -w 3")
        c = causes(r)
        self.assertIn("setting-mismatch", c)
        self.assertIn("setting-async", c)
        mismatch = [f for f in r["findings"] if f["cause"] == "setting-mismatch"][0]
        self.assertIn("proxy_read_timeout 125s", mismatch["fix"])

    def test_old_gunicorn_timeout_without_traceback(self):
        log = ("[2026-11-09 10:00:00 +0000] [5] [INFO] Starting gunicorn 19.9.0\n"
               "[2026-11-09 10:01:00 +0000] [5] [CRITICAL] WORKER TIMEOUT (pid:9)\n"
               "[2026-11-09 10:01:00 +0000] [9] [INFO] Worker exiting (pid: 9)\n")
        d = gunicorn_doctor.Doctor()
        d.parse_text(log, "old.log")
        d.analyse()
        f = [f for f in d.findings if f["cause"] == "timeout-unknown"][0]
        self.assertIn("before 20.1", f["detail"])
        self.assertIn("/dev/shm", f["fix"])


class OtherCauseTests(unittest.TestCase):
    def test_oom_confirmed_by_kernel_with_journal_prefix(self):
        code, r = run_json(*fx("oom_journal.log", "dmesg.txt", "Dockerfile"), "--cpus", "2")
        self.assertEqual(code, 1)
        oom = [f for f in r["findings"] if f["cause"] == "oom"][0]
        self.assertEqual(oom["count"], 2)
        self.assertIn("1.7 GB", oom["evidence"][0])
        self.assertIn("setting-workers", causes(r))
        self.assertEqual(r["summary"]["settings"]["workers"], "9 (%s)" % fx("Dockerfile")[0])

    def test_boot_failure_through_docker_compose_prefix(self):
        _code, r = run_json(*fx("boot_failure.log"))
        boot = [f for f in r["findings"] if f["cause"] == "boot"][0]
        self.assertIn("ModuleNotFoundError: No module named 'environ'", boot["evidence"][0])
        self.assertIn("missing", boot["fix"])

    def test_uwsgi_harakiri_signal9_is_not_oom(self):
        _code, r = run_json(*fx("uwsgi.log"))
        c = causes(r)
        self.assertIn("harakiri", c)
        self.assertIn("queue-full", c)
        self.assertNotIn("oom", c)
        h = [f for f in r["findings"] if f["cause"] == "harakiri"][0]
        self.assertEqual(h["evidence"], ["2x /laporan/stok"])

    def test_healthy_log_has_nothing(self):
        code, r = run_json(*fx("healthy.log"))
        self.assertEqual(code, 0)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["verdict"], "No worker problems found.")


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def test_exit_codes_and_markdown(self):
        p = self.run_cli(*fx("timeouts.log", "gunicorn.conf.py"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("## Timed-out requests", p.stdout)
        self.assertIn("| 2 | /api/invoices/export | an outbound HTTP call |", p.stdout)
        self.assertEqual(self.run_cli(*fx("healthy.log")).returncode, 0)

    def test_unrecognised_input(self):
        p = self.run_cli(*fx("notes.txt"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("no Gunicorn", p.stderr)
        self.assertNotIn("Traceback", p.stderr)

    def test_missing_file(self):
        p = self.run_cli(os.path.join(FIX, "does-not-exist.log"))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("cannot read", p.stderr)


if __name__ == "__main__":
    unittest.main()
