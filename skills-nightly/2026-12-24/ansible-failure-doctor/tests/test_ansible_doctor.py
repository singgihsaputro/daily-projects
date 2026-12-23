import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "ansible_doctor.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import ansible_doctor as doc  # noqa: E402

VERSIONS = ("2.16", "2.21")


def fx(name):
    return os.path.join(FIX, name)


def run(*args, **kw):
    return subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          input=kw.get("stdin"))


def report(*args):
    p = run(*(list(args) + ["--json"]))
    return json.loads(p.stdout.decode("utf-8"))["runs"], p.returncode


def by_key(r, bucket=None):
    return dict((g["key"], g) for g in r["groups"] if bucket in (None, g["bucket"]))


def one(msg, unreachable=False, **data):
    data["msg"] = msg
    line = "fatal: [web01]: %s => %s" % ("UNREACHABLE!" if unreachable else "FAILED!", json.dumps(data))
    runs = doc.parse("PLAY [x] ***\n\nTASK [t] ***\n" + line + "\n")
    return doc.analyze(runs, None)[0]["groups"][0]


class Outcomes(unittest.TestCase):
    def test_rescued_and_ignored_are_not_the_cause(self):
        for v in VERSIONS:
            runs, code = report(fx("deploy-%s.log" % v))
            self.assertEqual(code, 1)
            self.assertEqual(sorted(by_key(runs[0], "stopped")), ["ssh-refused", "undefined"])
            soft = sorted((g["bucket"], g["tasks"][0]) for g in runs[0]["groups"] if g["bucket"] != "stopped")
            self.assertEqual(soft, [("ignored", "Clean old cache"), ("rescued", "Read current release")])

    def test_hosts_and_next_steps(self):
        runs, _ = report(fx("deploy-2.21.log"))
        self.assertEqual(runs[0]["hosts"]["web03"]["state"], "unreachable")
        self.assertEqual(runs[0]["hosts"]["web01"]["stopped_at"], "Write database config")
        self.assertTrue(runs[0]["last_play_lost"])  # the database play never ran
        text = run(fx("deploy-2.21.log")).stdout.decode()
        self.assertIn("--limit 'web01,web02,web03'", text)
        self.assertIn("**Handlers:** web01, web02 changed", text)
        self.assertIn("Later plays may be skipped", text)

    def test_cut_log_still_separates_rescued(self):
        runs, code = report(fx("cut-2.21.log"))
        self.assertEqual(code, 1)
        self.assertFalse(runs[0]["complete"])
        self.assertEqual(by_key(runs[0])["undefined"]["bucket"], "stopped")
        self.assertEqual([g["bucket"] for g in runs[0]["groups"] if "Read current release" in g["tasks"] and g["key"] == "command-rc"], ["rescued"])

    def test_clean_run(self):
        for v in VERSIONS:
            runs, code = report(fx("ok-%s.log" % v))
            self.assertEqual((code, runs[0]["groups"]), (0, []))

    def test_no_hosts_matched_is_a_problem(self):
        for v in VERSIONS:
            runs, code = report(fx("nohosts-%s.log" % v), "--project", fx("project"))
            self.assertEqual(code, 1)
            self.assertIn("Probably `web` was meant", by_key(runs[0])["no-hosts"]["fix"])

    def test_two_runs_in_one_log(self):
        with open(fx("ok-2.16.log")) as a, open(fx("deploy-2.16.log")) as b:
            both = a.read() + b.read()
        runs = doc.analyze(doc.parse(both), None)
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0]["groups"], [])
        self.assertIn("undefined", by_key(runs[1]))


class Causes(unittest.TestCase):
    EXPECTED = {
        "undefined template": "undefined", "template syntax": "template-syntax", "undefined attr": "attribute",
        "when undefined": "undefined", "service missing": "service-missing", "systemd missing": "no-systemd",
        "command missing": "command-missing", "command rc": "command-rc", "copy missing src": "src-missing",
        "copy missing dir": "path-missing", "owner missing": "user-missing", "git fail": "git-access",
        "get_url": "net-refused", "bad param": "params-unsupported", "missing param": "params-missing",
        "bad choice": "params-value", "wait for": "wait-timeout", "uri": "net-refused", "assert it": "assert",
        "fail it": "other", "secret": "no-log", "loop": "command-rc", "async": "async-timeout",
        "filter missing": "filter", "lookup file": "lookup-file", "lineinfile": "path-missing",
        "unarchive": "path-missing", "pip": "pip", "last": "command-rc"}

    def test_module_failures_in_both_message_styles(self):
        for v in VERSIONS:
            with open(fx("modules-%s.log" % v)) as fh:
                got = dict((f["task"], doc.classify(f, None)["key"]) for f in doc.parse(fh.read())[0]["failures"])
            apt = got.pop("apt missing package")
            self.assertEqual(apt, {"2.16": "apt-lock", "2.21": "python-library"}[v])
            self.assertEqual(got, self.EXPECTED)

    def test_connection_yaml_format_and_ci_prefix(self):
        for name in ("connection-2.16.log", "connection-2.21.log", "connection-ci.log"):
            runs, _ = report(fx(name))
            keys = by_key(runs[0])
            self.assertEqual(sorted(keys), ["ssh-auth", "ssh-refused", "sudo-missing-password"], name)
            self.assertEqual(sorted(keys["sudo-missing-password"]["hosts"]), ["web01", "web02"])
            self.assertIn("ssh -i KEY nobodyhere@db01", keys["ssh-auth"]["fix"])

    def test_playbook_errors(self):
        for v in VERSIONS:
            for name, key, word in (("yaml", "yaml", "needs quotes"), ("indent", "yaml", "indentation"),
                                    ("attr", "task-keys", "misspelled `when`"), ("role", "role-missing", "geerlingguy.nginx"),
                                    ("vault", "vault-none", "--ask-vault-pass"), ("vault2", "vault-wrong", "wrong for this file")):
                runs, code = report(fx("%s-%s.log" % (name, v)))
                self.assertEqual((code, len(runs[0]["groups"]), runs[0]["groups"][0]["key"]), (1, 1, key), name + v)
                self.assertIn(word, runs[0]["groups"][0]["fix"])
            self.assertTrue(report(fx("yaml-%s.log" % v))[0][0]["groups"][0]["origins"][0].endswith("yaml.yml:5"))

    def test_missing_handler(self):
        runs, _ = report(fx("handler-2.16.log"))
        self.assertEqual(by_key(runs[0], "stopped")["handler-missing"]["subject"], "restart missing")

    def test_messages_that_need_a_special_host(self):
        ssh = "Failed to connect to the host via ssh: "
        for msg, unreachable, key in (
                (ssh + "@@@@\r\n@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\r\nHost key verification failed.", True, "hostkey-changed"),
                (ssh + "ssh: connect to host 10.0.0.9 port 22: Connection timed out", True, "ssh-timeout"),
                ("deploy is not in the sudoers file.  This incident will be reported.", False, "sudo-denied"),
                ("Timeout (12s) waiting for privilege escalation prompt: ", False, "sudo-prompt-timeout"),
                ("Unable to start service nginx: Job for nginx.service failed because the control process exited with error code.", False, "service-start"),
                ("Failed to import the required Python library (psycopg2) on web01's Python /usr/bin/python3.", False, "python-library"),
                ("Status code was 503 and not [200]: HTTP Error 503: Service Unavailable", False, "http-status"),
                ("[Errno 28] No space left on device", False, "disk-full")):
            self.assertEqual(one(msg, unreachable)["key"], key)
        # a refused database port inside a task is not an SSH problem
        self.assertEqual(one("non-zero return code", rc=2, cmd="psql", stderr="psql: error: Connection refused")["key"], "net-refused")


class Project(unittest.TestCase):
    def test_variable_defined_for_another_group(self):
        runs, _ = report(fx("deploy-2.16.log"), "--project", fx("project"))
        g = by_key(runs[0])["undefined"]
        self.assertIn("group_vars/staging.yml", g["fix"])
        self.assertEqual(g["origins"], ["site.yml:21"])

    def test_typo(self):
        hints = doc.scan_project(fx("project"))
        fix, _ = doc.fix_undefined("app_prot", None, {"host": "web01"}, hints)
        self.assertIn("does define `app_port`", fix)
        self.assertNotIn("8080", json.dumps(hints["vars"]))

    def test_collection_listed_but_not_installed(self):
        for v in VERSIONS:
            runs, _ = report(fx("module-%s.log" % v), "--project", fx("project"))
            self.assertIn("listed in requirements.yml", by_key(runs[0])["module-missing"]["fix"])


class Cli(unittest.TestCase):
    def test_secrets_are_masked(self):
        for v in VERSIONS:
            for extra in ([], ["--json"]):
                out = run(fx("secret-%s.log" % v), *extra).stdout.decode()
                self.assertIn("mysql -u root -p****", out)
                self.assertNotIn("Rahasia123", out)
        self.assertEqual(doc.mask("{'db_password': 'two words'}"), "{'db_password': '****'}")
        self.assertEqual(doc.mask("the vault password does not"), "the vault password does not")

    def test_unrecognised_input(self):
        p = run(fx("unrelated.log"))
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"not ansible-playbook output", p.stderr)
        self.assertEqual(run(fx("nope.log")).returncode, 2)

    def test_stdin_and_cut_json(self):
        with open(fx("deploy-2.16.log"), "rb") as fh:
            self.assertEqual(run("-", stdin=fh.read()).returncode, 1)
        cut = 'TASK [t] ***\nfatal: [a]: FAILED! => {"changed": false, "msg": "No package matching \'nginxx\' is avail'
        self.assertEqual(run("-", stdin=cut.encode()).returncode, 1)


if __name__ == "__main__":
    unittest.main()
