import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "postfix_analyzer.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import postfix_analyzer  # noqa: E402


def run(*args):
    argv = [os.path.join(FIX, a) if os.path.exists(os.path.join(FIX, a)) else a for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout, p.stderr


def report(*args):
    code, out, _ = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def by_kind(res):
    return {f["kind"]: f for f in res["findings"]}


class OutboundTests(unittest.TestCase):
    def test_port25_blocked_with_queue(self):
        code, res = report("vps_port25.log", "mailq_port25.txt", "--year", "2026")
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual(f["kind"], "port25_blocked")
        self.assertEqual(f["severity"], "error")
        self.assertEqual(f["recipients"], 12)
        self.assertEqual(res["summary"]["status"], {"deferred": 12})
        self.assertIn("ipv6_unreachable", by_kind(res))
        self.assertEqual(res["queue"]["messages"], 12)
        self.assertEqual(res["queue"]["causes"][0], ["port25_blocked", 12])
        self.assertTrue(res["verdict"].startswith("12 of 12 recipients not delivered"))

    def test_shop_log_groups_causes(self):
        code, res = report("shop_mail.log")
        self.assertEqual(code, 1)
        k = by_kind(res)
        self.assertEqual(res["findings"][0]["kind"], "auth_dmarc")
        self.assertEqual(k["auth_dmarc"]["recipients"], 6)
        self.assertEqual(k["auth_dmarc"]["foreign_sender_domains"], [["gmail.com", 6]])
        self.assertEqual(k["blocklisted"]["recipients"], 5)
        self.assertEqual(k["no_ptr"]["recipients"], 4)
        self.assertEqual(k["user_unknown"]["recipients"], 3)
        self.assertEqual(k["rate_limited"]["recipients"], 2)
        self.assertEqual(k["mailbox_full"]["severity"], "info")
        self.assertEqual(sorted(k["domain_not_found"]["suggestions"]),
                         ["gmial.com -> gmail.com", "yaho.co.id -> yahoo.co.id"])
        self.assertEqual(res["summary"]["own_domains"], ["toko-sinar.example"])
        self.assertEqual(res["summary"]["delayed_then_delivered"], 7)
        self.assertNotIn("greylisted", k)

    def test_sasl_guessing_and_inbound_rejects(self):
        _, res = report("shop_mail.log")
        k = by_kind(res)
        self.assertEqual(k["sasl_bruteforce"]["severity"], "warning")
        self.assertIn("203.0.113.77 (40)", k["sasl_bruteforce"]["why"])
        self.assertNotIn("192.0.2.150", k["sasl_bruteforce"]["why"])
        self.assertEqual(k["inbound_rejects"]["severity"], "info")
        self.assertIn("5 relay attempts", k["inbound_rejects"]["why"])


class CompromiseTests(unittest.TestCase):
    def test_compromised_mailbox_is_main_problem(self):
        code, res = report("compromised_mailbox.log")
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual(f["kind"], "compromised_sender")
        self.assertIn("kasir2@toko-sinar.example", f["title"])
        self.assertEqual(f["recipients"], 150)
        self.assertIn("8 different IPs", f["why"])
        k = by_kind(res)
        self.assertEqual(k["sasl_bruteforce"]["severity"], "error")
        self.assertIn("198.51.100.233 (as kasir2@toko-sinar.example)", k["sasl_bruteforce"]["why"])
        self.assertIn("rate_limited", k)
        self.assertNotIn("spam_content", k)

    def test_normal_staff_not_flagged(self):
        _, res = report("compromised_mailbox.log")
        titles = " ".join(f["title"] for f in res["findings"])
        self.assertNotIn("sari@toko-sinar.example", titles)


class ConfigTests(unittest.TestCase):
    def test_config_errors_from_gzip(self):
        code, res = report("config_errors.log.gz")
        self.assertEqual(code, 1)
        k = by_kind(res)
        self.assertEqual(res["findings"][0]["kind"], "dns_failure")
        self.assertEqual(k["dns_failure"]["recipients"], 4)
        self.assertNotIn("domain_not_found", k)
        for kind in ("loops_back", "rbl_query_blocked", "auth_socket", "fatal", "map_outdated"):
            self.assertIn(kind, k)
        self.assertIn("/etc/postfix/sasl_passwd.db", k["map_outdated"]["why"])
        self.assertNotIn("inbound_rejects", k)

    def test_markdown_report(self):
        code, out, _ = run("config_errors.log.gz")
        self.assertEqual(code, 1)
        self.assertIn("**Verdict:** 5 of 5 recipients not delivered. Main problem: DNS lookups fail", out)
        self.assertIn("Spamhaus DNS lookups are refused", out)
        self.assertIn("cp /etc/resolv.conf /var/spool/postfix/etc/resolv.conf", out)
        self.assertNotIn("1 recipients", out)


class InputTests(unittest.TestCase):
    def test_quiet_log_exit_0(self):
        code, out, _ = run("quiet.log")
        self.assertEqual(code, 0)
        self.assertIn("All 20 recipients delivered. Nothing wrong found.", out)

    def test_not_a_mail_log(self):
        code, out, err = run("not_mail.txt")
        self.assertEqual(code, 2)
        self.assertIn("Not recognised as a Postfix log", err)

    def test_missing_file(self):
        code, _, err = run("does-not-exist.log")
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", err)
        self.assertNotIn("Traceback", err)

    def test_journal_and_docker_formats(self):
        lines = [
            "2026-12-10T08:00:01+0700 mail postfix/smtp[12]: ABC123DEF45: to=<a@gmail.com>, relay=none, delay=30, "
            "delays=0/0/30/0, dsn=4.4.1, status=deferred (connect to gmail-smtp-in.l.google.com[192.0.2.26]:25: "
            "Connection timed out)",
            "mailserver  | Dec 10 08:00:01 mail postfix/smtp[12]: 4Ywq2B0YJXz9vJq: to=<b@yahoo.com>, relay=none, "
            "delay=30, delays=0/0/30/0, dsn=4.4.1, status=deferred (connect to mta5.am0.yahoodns.net[192.0.2.71]:25: "
            "Connection timed out)",
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "mail.log")
            with open(path, "w") as fh:
                fh.write("\n".join(lines) + "\n")
            code, res = report(path, "--year", "2026")
        self.assertEqual(code, 1)
        self.assertEqual(res["summary"]["recipients"], 2)
        self.assertEqual(res["findings"][0]["kind"], "port25_blocked")


class ClassifyTests(unittest.TestCase):
    def test_reply_classification(self):
        c = postfix_analyzer.classify
        self.assertEqual(c("host x said: 550 5.7.1 ... part of their network is on our block list (S3150)", "5.7.1"),
                         "blocklisted")
        self.assertEqual(c("host x said: 421-4.7.28 Gmail has detected an unusual rate of unsolicited mail ... "
                           "from spam", "4.7.28"), "rate_limited")
        self.assertEqual(c("Recipient address rejected: Greylisted, please try again in 300 seconds", "4.2.0"),
                         "greylisted")
        self.assertEqual(c("Host or domain name not found. Name service error for name=gmial.com type=AAAA: Host "
                           "not found", "5.4.4"), "domain_not_found")
        self.assertEqual(c("Host or domain name not found. Name service error for name=gmail.com type=MX: Host "
                           "not found, try again", "4.4.3"), "dns_failure")
        self.assertEqual(c("host x said: 552 5.2.2 Mailbox full", "5.2.2"), "mailbox_full")
        self.assertEqual(c("host x said: 554 something unusual happened", "5.0.0"), "other_5xx")


if __name__ == "__main__":
    unittest.main()
