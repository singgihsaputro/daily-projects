import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "tombstone.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import tombstone  # noqa: E402


def run(*args):
    argv = [a if a.startswith("-") or os.path.isabs(a) else os.path.join(FIX, a) for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout


def report(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


class TombstoneTests(unittest.TestCase):
    def test_null_deref_in_app_library(self):
        code, res = report("tombstone_null.txt")
        self.assertEqual(code, 1)
        g = res["groups"][0]
        self.assertEqual(g["kind"], "null_deref")
        self.assertEqual(g["culprit"]["lib"], "libkasirprinter.so")
        self.assertEqual(g["culprit"]["where"], "app")
        self.assertEqual(g["crash"]["device"], "google husky")
        self.assertEqual(g["crash"]["android"], "14")
        self.assertEqual(len(g["crash"]["unsymbolized"]), 2)
        steps = " ".join(g["next_steps"])
        self.assertIn("ndk-stack", steps)
        self.assertIn("7c1e9a2b4d6f8e0a1c3b5d7f9e2a4c6b", steps)
        self.assertIn("0x23e54 0x24f10", steps)

    def test_only_crashing_thread_is_read(self):
        _, res = report("tombstone_null.txt")
        funcs = [f["func"] or "" for f in res["groups"][0]["crash"]["frames"]]
        self.assertFalse(any("epoll" in f or "Looper" in f for f in funcs))

    def test_scudo_double_free_in_finalizer(self):
        _, res = report("tombstone_scudo.txt")
        g = res["groups"][0]
        self.assertEqual(g["kind"], "double_free")
        self.assertEqual(g["culprit"]["func"], "nota::ImageBuffer::~ImageBuffer()+44")
        steps = " ".join(g["next_steps"])
        self.assertIn("gwpAsanMode", steps)
        self.assertIn("finalizer", steps)

    def test_logcat_jni_error_multiline_abort(self):
        code, res = report("logcat_jni.txt")
        self.assertEqual(code, 1)
        self.assertEqual(res["crashes"], 1)
        g = res["groups"][0]
        self.assertEqual(g["kind"], "jni_error")
        self.assertIn("in call to CallVoidMethodV", g["crash"]["abort"])
        self.assertIn("NativeScanner.onFrame", g["crash"]["abort"])
        self.assertEqual(g["culprit"]["lib"], "libscanbarcode.so")
        self.assertIn("deleted global reference", g["crash"]["why"])

    def test_play_console_flutter(self):
        _, res = report("playconsole_flutter.txt")
        g = res["groups"][0]
        self.assertEqual(g["culprit"]["lib"], "libflutter.so")
        self.assertEqual(g["culprit"]["where"], "engine")
        steps = " ".join(g["next_steps"])
        self.assertIn("flutter symbolize", steps)
        self.assertNotIn("ndk-stack", steps)

    def test_webview_crash_points_away_from_app(self):
        _, res = report("tombstone_webview.txt")
        g = res["groups"][0]
        self.assertEqual(g["kind"], "trap")
        self.assertEqual(g["culprit"]["where"], "system")
        self.assertIn("WebView", g["next_steps"][0])

    def test_multi_groups_and_counts(self):
        _, res = report("tombstones_multi.txt")
        self.assertEqual(res["crashes"], 4)
        kinds = [(g["kind"], g["count"]) for g in res["groups"]]
        self.assertEqual(kinds[0], ("null_deref", 2))
        self.assertIn(("stack_overflow", 1), kinds)
        self.assertEqual(len(res["groups"][0]["devices"]), 2)
        self.assertIn("2 times", res["verdict"])
        gpu = [g for g in res["groups"] if g["culprit"]["lib"] == "libGLESv2_adreno.so"][0]
        self.assertIn("GPU", gpu["next_steps"][0])
        self.assertFalse(any("HWASan" in s for s in gpu["next_steps"]))
        so = [g for g in res["groups"] if g["kind"] == "stack_overflow"][0]
        self.assertIn("sync::Tree::walk", so["next_steps"][0])

    def test_brief_logcat_sigbus(self):
        _, res = report("logcat_brief_sigbus.txt")
        g = res["groups"][0]
        self.assertEqual(g["kind"], "bus_error")
        self.assertEqual(g["crash"]["thread"], "Thread-3")

    def test_backtrace_only(self):
        _, res = report("backtrace_only.txt")
        g = res["groups"][0]
        self.assertEqual(g["kind"], "abort")
        self.assertEqual(g["culprit"]["lib"], "libkasirprinter.so")
        self.assertNotIn("?", res["verdict"])

    def test_java_only_log(self):
        code, res = report("logcat_java_only.txt")
        self.assertEqual(code, 0)
        self.assertEqual(res["groups"], [])
        self.assertIn("Printer belum terhubung", res["java_crash"])

    def test_not_a_crash_and_binary(self):
        code, out = run("not_crash.txt")
        self.assertEqual(code, 2)
        self.assertIn("No tombstone", out)
        d = tempfile.mkdtemp()
        try:
            pb = os.path.join(d, "tombstone_03.pb")
            with open(pb, "wb") as fh:
                fh.write(b"\x08\x96\x01\x12\x07test\x00\x00\xff")
            code, out = run(pb)
            self.assertEqual(code, 2)
            self.assertIn("binary", out)
            self.assertNotIn("Traceback", out)
        finally:
            shutil.rmtree(d)

    def test_gzip_and_markdown(self):
        d = tempfile.mkdtemp()
        try:
            gz = os.path.join(d, "tomb.txt.gz")
            with open(os.path.join(FIX, "tombstone_scudo.txt"), "rb") as src, gzip.open(gz, "wb") as dst:
                dst.write(src.read())
            code, out = run(gz)
            self.assertEqual(code, 1)
            self.assertIn("**Verdict:** Heap: double free", out)
            self.assertIn("| Frame | Library | Function | Owner |", out)
        finally:
            shutil.rmtree(d)

    def test_classify_units(self):
        base = {"abort": "", "causes": [], "signame": "SIGSEGV", "fault": "0x8", "frames": [], "code": 1,
                "codename": "SEGV_MAPERR"}
        self.assertEqual(tombstone.classify(dict(base))[0], "null_deref")
        c = dict(base, signame="SIGABRT", fault="--------",
                 abort="FORTIFY: pthread_mutex_lock called on a destroyed mutex (0x7b1c)")
        self.assertEqual(tombstone.classify(c)[0], "use_after_free")
        c = dict(base, signame="SIGABRT", fault="--------",
                 abort="fdsan: attempted to close file descriptor 42, expected to be unowned, actually owned by "
                       "FILE* 0x7a1c")
        self.assertEqual(tombstone.classify(c)[0], "fd_double_close")
        self.assertEqual(tombstone.device_of(
            "samsung/a54xnsxx/a54x:14/UP1A.231005.007/A546EXXS8CXH2:user/release-keys"), ("samsung a54x", "14"))


if __name__ == "__main__":
    unittest.main()
