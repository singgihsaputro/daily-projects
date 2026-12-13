import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import ssh_doctor as sd  # noqa: E402

FX = os.path.join(HERE, "fixtures")
ED25519 = "SHA256:Ouw5+adXdQfgIO4+SyXa0NvRylyN6ImQukBKp2QOcZ4"


def fx(*parts):
    p = os.path.join(FX, *parts)
    return sorted(os.path.join(p, f) for f in os.listdir(p)) if os.path.isdir(p) else [p]


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sd.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, (json.loads(out) if out.strip() else None), err


def ids(res):
    return [f["id"] for f in res["findings"]]


def finding(res, fid):
    return next(f for f in res["findings"] if f["id"] == fid)


class Temp(object):
    def __enter__(self):
        self.dir = tempfile.mkdtemp()
        return self

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w", newline="") as fh:
            fh.write(text)
        return p

    def __exit__(self, *a):
        shutil.rmtree(self.dir)


class RealOutputTests(unittest.TestCase):
    """Fixtures captured from OpenSSH 9.6 runs against a test sshd, with names and addresses replaced."""

    def test_denied_by_home_directory_modes(self):
        code, res, _ = run_json(fx("denied_modes"))
        self.assertEqual(code, 1)
        self.assertTrue(res["verdict"].startswith("Login refused: sshd refuses the keys: bad ownership or modes for "
                                                  "/home/deploy"), res["verdict"])
        self.assertEqual(res["stages"]["hostkey"], "ok")
        self.assertTrue(res["stages"]["auth"].startswith("FAILED"))
        self.assertEqual(res["stages"]["session"], "not reached")
        modes = finding(res, "srv_modes")
        self.assertIn("775 deploy:www-data /home/deploy", modes["evidence"])
        self.assertIn("sudo chmod go-w /home/deploy", modes["fixes"])
        self.assertNotIn("modes", ids(res))
        self.assertIn("wrapped", ids(res))
        self.assertEqual(finding(res, "sshd_include_first")["severity"], "warning")
        key = next(k for k in res["keys"] if k["fingerprint"] == ED25519)
        self.assertTrue(key["offered"])
        self.assertEqual(key["in_authorized_keys"], ["authorized_keys:1"])
        self.assertTrue(key["server"].startswith("refused"))
        self.assertEqual(len(res["keys"]), 2)

    def test_successful_login(self):
        code, res, _ = run_json(fx("ok"))
        self.assertEqual(code, 0)
        self.assertTrue(res["verdict"].startswith("Connection and login worked"))
        self.assertTrue(all(v.startswith("ok") for v in res["stages"].values()), res["stages"])
        self.assertEqual(res["keys"][0]["server"], "accepted (logged in)")

    def test_host_key_changed_on_other_port(self):
        code, res, _ = run_json(fx("host_changed.txt"))
        self.assertEqual(code, 1)
        f = finding(res, "host_key_changed")
        self.assertTrue(any("ssh-keygen -R '[db.example.com]:2222'" in x for x in f["fixes"]))
        self.assertTrue(res["stages"]["hostkey"].startswith("FAILED"))

    def test_unknown_host_in_ci(self):
        code, res, _ = run_json(fx("client", "unknown_host.txt"))
        self.assertEqual(ids(res), ["host_unknown"])
        self.assertIn("ssh-keyscan -p 2222 -t ed25519 git.example.com", finding(res, "host_unknown")["fixes"][0])

    def test_too_many_keys_merges_client_and_server(self):
        code, res, _ = run_json(fx("too_many"))
        f = finding(res, "too_many")
        self.assertIn("3 keys", f["explanation"])
        self.assertTrue(any("maximum authentication attempts exceeded" in e for e in f["evidence"]))
        self.assertTrue(any("IdentitiesOnly=yes" in x for x in f["fixes"]))
        self.assertEqual(ids(res).count("too_many"), 1)

    def test_sftp_broken_by_startup_output(self):
        code, res, _ = run_json(fx("sftp_too_long.txt"))
        f = finding(res, "msg_too_long")
        self.assertIn("\"Sela\"", f["explanation"])
        self.assertTrue(res["verdict"].startswith("Logged in, then the session failed"))

    def test_rsa_key_skipped_without_false_no_keys(self):
        code, res, _ = run_json(fx("rsa_sha1.txt"))
        self.assertEqual(ids(res), ["rsa_sha1"])
        self.assertTrue(any("PubkeyAcceptedAlgorithms +ssh-rsa" in x for x in finding(res, "rsa_sha1")["fixes"]))

    def test_client_key_file_errors(self):
        code, res, _ = run_json(fx("client", "bad_perms.txt"))
        self.assertEqual(ids(res), ["key_perms"])
        self.assertEqual(finding(res, "key_perms")["fixes"], ["chmod 600 '/home/budi/.ssh/id_ed25519'"])
        code, res, _ = run_json(fx("client", "libcrypto.txt"))
        self.assertEqual(ids(res), ["key_format"])
        self.assertTrue(any("printf" in x for x in finding(res, "key_format")["fixes"]))

    def test_server_log_reasons(self):
        code, res, _ = run_json(fx("server", "locked.log"))
        self.assertTrue(any("usermod -p '*' deploy" in x for x in finding(res, "srv_not_allowed")["fixes"]))
        code, res, _ = run_json(fx("server", "allowusers.log"))
        self.assertIn("AllowUsers", finding(res, "srv_not_allowed")["title"])
        code, res, _ = run_json(fx("server", "root.log"))
        self.assertIn("srv_root", ids(res))

    def test_stage_failures_before_login(self):
        code, res, _ = run_json(fx("client", "negotiate.txt"))
        self.assertIn("HostKeyAlgorithms override", finding(res, "negotiate")["fixes"][0])
        self.assertTrue(res["stages"]["handshake"].startswith("FAILED"))
        code, res, _ = run_json(fx("client", "nologin.txt"))
        self.assertIn("nologin", ids(res))


class CrossCheckTests(unittest.TestCase):
    def test_refused_and_sshd_port(self):
        with Temp() as t:
            cfg = t.write("sshd_config", "Port 2200\nPermitRootLogin no\nPasswordAuthentication no\n")
            code, res, _ = run_json(fx("client", "refused.txt") + [cfg])
        self.assertEqual(ids(res)[:2], ["port_mismatch", "refused"])
        self.assertIn("ssh -p 2200", finding(res, "port_mismatch")["fixes"][0])
        self.assertTrue(res["verdict"].startswith("Stopped at the TCP connection"))

    def test_legacy_algorithm_and_handshake_reset(self):
        with Temp() as t:
            a = t.write("old.txt", "Unable to negotiate with 192.0.2.5 port 22: no matching key exchange method found. "
                                   "Their offer: diffie-hellman-group1-sha1,diffie-hellman-group14-sha1\n")
            code, res, _ = run_json([a])
            self.assertIn("KexAlgorithms +diffie-hellman-group1-sha1", finding(res, "negotiate")["fixes"][0])
            b = t.write("reset.txt", "kex_exchange_identification: read: Connection reset by peer\n"
                                     "Connection reset by 203.0.113.10 port 22\n")
            c = t.write("auth.log", "Dec 13 21:30:01 app sshd[900]: error: beginning MaxStartups throttling\n"
                                    "Dec 13 21:30:02 app sshd[900]: drop connection #10 from [198.51.100.9]:40000 on "
                                    "[10.0.0.5]:22 past MaxStartups\n")
            code, res, _ = run_json([b, c])
        self.assertEqual(sorted(ids(res)), ["kex_reset", "srv_maxstartups"])
        self.assertIn("MaxStartups", res["verdict"])

    def test_authorized_keys_checks(self):
        with open(fx("ok", "id_ed25519.pub")[0]) as fh:
            ed = fh.read().strip()
        with Temp() as t:
            ak = t.write("authorized_keys", 'from="10.0.0.0/8" ' + ed + "\n-----BEGIN OPENSSH PRIVATE KEY-----\n"
                         "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
                         "-----END OPENSSH PRIVATE KEY-----\nssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAbc sari@kantor\n")
            code, res, _ = run_json(fx("denied_modes", "client.txt") + [ak, "--client-ip", "198.51.100.7"])
            got = ids(res)
            self.assertIn("key_from", got)
            self.assertIn("private_key_pasted", got)
            self.assertIn("damaged", got)
            other = t.write("authorized_keys2", "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBNDGNJ40Do6r5qGePavjymlgsqEGWZD"
                            "/VAx0cJ94hCk sari@kantor\n")
            code, res, _ = run_json(fx("denied_modes", "client.txt") + ["authorized:" + other])
        self.assertIn("key_not_authorized", ids(res))

    def test_listing_formats(self):
        with Temp() as t:
            st = t.write("stat.txt", "755 deploy deploy /home/deploy\n700 deploy deploy /home/deploy/.ssh\n"
                                     "600 root root /home/deploy/.ssh/authorized_keys\n")
            code, res, _ = run_json([st, "--user", "deploy"])
            self.assertEqual(ids(res), ["modes_unreadable"])
            ls = t.write("ls.txt", "total 16\ndrwx------  2 budi budi 4096 Dec 13 19:47 .\n"
                                   "drwxr-x---  9 budi budi 4096 Dec 13 19:40 ..\n"
                                   "-rw-r--r--  1 budi budi  411 Dec 13 19:47 id_ed25519\n"
                                   "-rw-r--r--  1 budi budi  101 Dec 13 19:47 id_ed25519.pub\n"
                                   "-rw-rw-r--  1 budi budi  101 Dec 13 19:47 authorized_keys\n")
            code, res, _ = run_json([ls])
        self.assertEqual(finding(res, "key_perms")["fixes"], ["chmod 600 ~/.ssh/id_ed25519"])
        self.assertEqual(finding(res, "modes")["severity"], "warning")

    def test_sshd_config_checks(self):
        with Temp() as t:
            cfg = t.write("sshd_config", "PasswordAuthentication no\nPasswordAuthentication yes\n"
                                         "Match User sftpuser\n  ChrootDirectory /srv/sftp\n  Port 2222\n")
            code, res, _ = run_json([cfg])
            self.assertEqual(finding(res, "sshd_match_directive")["severity"], "error")
            self.assertIn("sshd_first_wins", ids(res))
            code, res, _ = run_json(fx("sshd_T.txt") + fx("ok", "client.txt"))
        self.assertIn("sshd_allowusers", ids(res))
        self.assertEqual(res["files"][0]["type"], "sshd_config")

    def test_client_config_and_git(self):
        with Temp() as t:
            cfg = t.write("config", "Host *\n  User root\n  ServerAliveInterval 30\n\nHost app\n  HostName "
                                    "app.example.com\n  User deploy\n\nHost deploy@app\n  Port 2222\n")
            code, res, _ = run_json([cfg])
            self.assertEqual(sorted(ids(res)), ["client_first_wins", "client_host_pattern"])
            g = t.write("git.txt", "git@github.com: Permission denied (publickey).\n"
                                   "fatal: Could not read from remote repository.\n")
            code, res, _ = run_json([g])
            self.assertIn("ssh -vT git@github.com", finding(res, "denied")["fixes"][0])
            g2 = t.write("git2.txt", "ssh: connect to host github.com port 22: Connection timed out\n")
            code, res, _ = run_json([g2])
        self.assertIn("ssh.github.com", finding(res, "timeout")["fixes"][0])


class CliTests(unittest.TestCase):
    def test_unrecognised_and_missing(self):
        code, out, err = run(fx("not_ssh.txt"))
        self.assertEqual(code, 2)
        self.assertIn("not recognised", err)
        code, out, err = run([os.path.join(FX, "does-not-exist.txt")])
        self.assertEqual(code, 2)

    def test_markdown_report(self):
        code, out, _ = run(fx("denied_modes"))
        self.assertIn("**Verdict:** Login refused", out)
        self.assertIn("| Login | FAILED:", out)
        self.assertIn("## Keys", out)
        self.assertIn(ED25519, out)
        out.encode("ascii")


if __name__ == "__main__":
    unittest.main()
