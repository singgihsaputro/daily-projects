import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import xcode_build_doctor as xbd  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fixture(name):
    return os.path.join(FIX, name)


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = xbd.main(list(args))
    return code, out.getvalue(), err.getvalue()


def analyse_text(text, name="build.log"):
    p = xbd.Parser()
    p.feed(text, name)
    return xbd.build(p, 8)


def codes(res):
    return [f["code"] for f in res["findings"]]


class RealLogs(unittest.TestCase):
    def test_cocoapods_out_of_sync_in_github_actions_log(self):
        res = xbd.analyse([fixture("gha_pods_out_of_sync.log")])
        root = res["findings"][0]
        self.assertTrue(root.get("root"))
        self.assertEqual(root["code"], "pods_out_of_sync")
        self.assertEqual(root["targets"], ["KasirPintar"])
        self.assertIn("Podfile.lock: No such file or directory", " ".join(root["evidence"]))
        self.assertEqual(res["context"]["action"], "archive")
        self.assertEqual(res["context"]["workspace"], "KasirPintar.xcworkspace")
        self.assertEqual(res["context"]["xcode"], "16.1")
        self.assertEqual(res["outcome"], "** ARCHIVE FAILED **")
        self.assertEqual(res["failed_commands"][0]["what"], "[CP] Check Pods Manifest.lock")
        repeats = [r["message"] for r in res["repeats"]]
        self.assertIn("Command PhaseScriptExecution failed with a nonzero exit code", repeats)
        self.assertIn("Process completed with exit code 65.", repeats)
        old = [f for f in res["findings"] if f["code"] == "old_deployment_target"][0]
        self.assertEqual(old["severity"], "info")
        self.assertEqual(old["targets"], ["SVProgressHUD", "SnapKit"])

    def test_fastlane_xcpretty_undefined_objc_symbols(self):
        res = xbd.analyse([fixture("fastlane_undefined_symbols.log")])
        root = res["findings"][0]
        self.assertEqual(root["code"], "undefined_symbols")
        self.assertEqual(root["title"], "Undefined symbols when linking: 2 symbols")
        ev = " ".join(root["evidence"])
        self.assertIn("`_OBJC_CLASS_$_FIRApp` (Objective-C class FIRApp), referenced from AppDelegate.o", ev)
        self.assertTrue(root["fixes"][0].startswith("Objective-C classes (FIRApp, FIRMessaging)"))
        self.assertEqual(res["context"]["scheme"], "Laundryku")
        self.assertEqual(res["context"]["action"], "clean archive")
        self.assertIn("fastlane", res["tools"])
        repeats = " ".join(r["message"] for r in res["repeats"])
        self.assertIn("linker command failed", repeats)
        self.assertIn("Error building the application", repeats)
        self.assertEqual(len(res["findings"]), 1)

    def test_flutter_plugin_module_not_found(self):
        res = xbd.analyse([fixture("flutter_module_not_found.log")])
        root = res["findings"][0]
        self.assertEqual(root["code"], "no_such_module")
        self.assertEqual(root["title"], "Module or header not found: mobile_scanner")
        self.assertIn("GeneratedPluginRegistrant.m:30:9", root["evidence"][0])
        self.assertTrue(root["fixes"][0].startswith("Flutter: run `flutter pub get`"))
        self.assertIn("Flutter", res["tools"])
        self.assertEqual(res["warnings"], 1)

    def test_react_native_node_not_found_with_script_output(self):
        code, out, err = run(fixture("rn_node_missing.log"))
        self.assertEqual(code, 1)
        self.assertIn("**Verdict:** React Native: the build script cannot find node (target MitraKurir)", out)
        self.assertIn("Output of 'Bundle React Native code and images' before the error:", out)
        self.assertIn("ios/.xcode.env.local", out)
        self.assertIn('"xcodebuild" exited with error code', out)

    def test_gzipped_xcbeautify_swift6_errors_before_compile_errors(self):
        res = xbd.analyse([fixture("gha_xcbeautify_swift6.log.gz")])
        self.assertEqual(codes(res)[:2], ["swift_concurrency", "compile"])
        self.assertEqual(res["findings"][0]["count"], 3)
        compile_f = res["findings"][1]
        self.assertEqual(compile_f["title"], "Compile errors: 1 in LaporanView.swift (target KasirPintar)")
        self.assertTrue(any("in scope" in x for x in compile_f["fixes"]))
        self.assertEqual(res["errors"], 4)
        self.assertEqual(len(res["failed_commands"]), 4)
        self.assertEqual(res["context"]["project"], "KasirPintar.xcodeproj")

    def test_destination_lists_available_simulators(self):
        res = xbd.analyse([fixture("destination_not_found.log")])
        root = res["findings"][0]
        self.assertEqual(root["code"], "destination")
        ev = " ".join(root["evidence"])
        self.assertIn("Requested: platform iOS Simulator, OS 17.5, name iPhone 15", ev)
        self.assertIn("iPhone 16 Pro (iOS 18.1)", ev)
        self.assertIn("name=iPhone 16,OS=latest", root["fixes"][0])
        self.assertEqual(res["context"]["destination"], "platform=iOS Simulator,name=iPhone 15,OS=17.5")
        self.assertEqual(res["outcome"], "failed")

    def test_succeeded_build_exits_zero(self):
        code, out, err = run(fixture("build_succeeded.log"))
        self.assertEqual(code, 0)
        self.assertIn("**Verdict:** Build succeeded: no errors, nothing to fix.", out)
        self.assertNotIn("## Findings", out)

    def test_not_an_xcode_log_or_missing_file_exits_2(self):
        for f in (fixture("gradle_failure.log"), fixture("missing.log")):
            code, out, err = run(f)
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertTrue(err.strip())
        code, out, err = run(fixture("gradle_failure.log"))
        self.assertIn("nothing from an Xcode build", err)

    def test_json_output(self):
        code, out, err = run(fixture("rn_node_missing.log"), "--json")
        self.assertEqual(code, 1)
        import json
        data = json.loads(out)
        self.assertEqual(data["findings"][0]["code"], "node_missing")
        self.assertEqual(data["findings"][0]["first"]["line"], 29)


class Snippets(unittest.TestCase):
    def test_multiple_commands_produce_info_plist(self):
        res = analyse_text(
            "error: Multiple commands produce '/Users/runner/Library/Developer/Xcode/DerivedData/KasirPintar-abc/Build/"
            "Products/Release-iphoneos/KasirPintar.app/Info.plist'\n"
            "    note: Target 'KasirPintar' (project 'KasirPintar') has copy command from '/Users/runner/work/kp/"
            "KasirPintar/Info.plist' to '/Users/runner/Library/Developer/Xcode/DerivedData/KasirPintar-abc/Build/"
            "Products/Release-iphoneos/KasirPintar.app/Info.plist'\n"
            "    note: Target 'KasirPintar' (project 'KasirPintar') has process command with output '/Users/runner/"
            "Library/Developer/Xcode/DerivedData/KasirPintar-abc/Build/Products/Release-iphoneos/KasirPintar.app/"
            "Info.plist'\n\n** BUILD FAILED **\n")
        root = res["findings"][0]
        self.assertEqual(root["code"], "multiple_commands")
        self.assertEqual(root["evidence"][0], "`KasirPintar.app/Info.plist` (log line 1)")
        self.assertIn("copy command from 'KasirPintar/Info.plist'", root["evidence"][1])
        self.assertTrue(root["fixes"][0].startswith("`Info.plist`: remove it from the target's Copy Bundle"))

    def test_duplicate_symbols_and_libarclite(self):
        res = analyse_text(
            "Ld /tmp/x/KasirPintar normal (in target 'KasirPintar' from project 'KasirPintar')\n"
            "duplicate symbol '_OBJC_CLASS_$_GTMSessionFetcher' in:\n"
            "    /dd/libGTMSessionFetcher.a[3](GTMSessionFetcher.o)\n"
            "    /dd/GTMSessionFetcherCore.o\n"
            "ld: 1 duplicate symbols\n** BUILD FAILED **\n")
        self.assertEqual(codes(res), ["duplicate_symbols"])
        self.assertIn("libGTMSessionFetcher.a[3](GTMSessionFetcher.o) and GTMSessionFetcherCore.o",
                      res["findings"][0]["evidence"][0])
        res = analyse_text(
            "/w/ios/Pods/Pods.xcodeproj: warning: The iOS deployment target 'IPHONEOS_DEPLOYMENT_TARGET' is set to 9.0, "
            "but the range of supported deployment target versions is 12.0 to 18.1.99. (in target 'FMDB' from project "
            "'Pods')\n"
            "ld: file not found: /Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/"
            "arc/libarclite_iphoneos.a\n** ARCHIVE FAILED **\n")
        self.assertEqual(codes(res), ["deployment_target"])
        self.assertIn("Targets below the supported minimum: FMDB (9.0)", res["findings"][0]["evidence"])

    def test_signing_keychain_spm_and_sandbox(self):
        res = analyse_text("CodeSign /dd/Laundryku.app (in target 'Laundryku' from project 'Laundryku')\n"
                           "/dd/Laundryku.app: errSecInternalComponent\n"
                           "Command CodeSign failed with a nonzero exit code\n** ARCHIVE FAILED **\n")
        self.assertEqual(codes(res), ["signing_keychain"])
        self.assertIn("set-key-partition-list", res["findings"][0]["fixes"][1])
        res = analyse_text("xcodebuild: error: Could not resolve package dependencies:\n"
                           "  Failed to clone repository git@github.com:contoh-dev/kasir-core.git:\n"
                           "    git@github.com: Permission denied (publickey).\n")
        self.assertEqual(codes(res), ["spm_resolution"])
        self.assertEqual(res["findings"][0]["count"], 3)
        res = analyse_text("PhaseScriptExecution [CP]\\ Embed\\ Pods\\ Frameworks /dd/Script-9A.sh (in target "
                           "'MitraKurir' from project 'MitraKurir')\n"
                           "error: Sandbox: rsync.samba(41172) deny(1) file-write-create /Users/bayu/Library/Developer/"
                           "Xcode/DerivedData/MitraKurir-abc/Build/Products/Debug-iphonesimulator/MitraKurir.app/"
                           "Frameworks/hermes.framework/.hermes.Xk2fQa\n"
                           "Command PhaseScriptExecution failed with a nonzero exit code\n** BUILD FAILED **\n")
        self.assertEqual(codes(res), ["sandbox"])
        self.assertIn("`rsync.samba` was denied file-write-create on `DerivedData/.../MitraKurir.app/Frameworks/",
                      res["findings"][0]["evidence"][0])

    def test_compiler_crash_names_the_file(self):
        res = analyse_text(
            "SwiftCompile normal arm64 Compiling\\ LaporanBulanan.swift /w/LaporanBulanan.swift (in target "
            "'KasirPintar' from project 'KasirPintar')\nStack dump:\n"
            "3.\tWhile evaluating request TypeCheckSourceFileRequest(source_file \"/w/Laporan/LaporanBulanan.swift\")\n"
            "4.\tWhile type-checking statement at [/w/Laporan/LaporanBulanan.swift:41:9 - line:58:9]\n"
            "Command SwiftCompile failed due to signal: Segmentation fault: 11\n** BUILD FAILED **\n")
        root = res["findings"][0]
        self.assertEqual(root["code"], "compiler_crash")
        self.assertEqual(root["evidence"][0], "The compiler was working on `LaporanBulanan.swift:41`")

    def test_test_failures_and_github_annotations(self):
        res = analyse_text(
            "/w/KasirPintarTests/KeranjangTests.swift:31: error: -[KasirPintarTests.KeranjangTests testTotalDenganPPN]"
            " : XCTAssertEqual failed: (\"111000\") is not equal to (\"110000\") - total harus termasuk PPN 11%\n"
            "** TEST FAILED **\n")
        self.assertEqual(codes(res), ["test_failures"])
        self.assertTrue(res["findings"][0]["evidence"][0].startswith(
            "`KeranjangTests.testTotalDenganPPN` `KeranjangTests.swift:31`: XCTAssertEqual failed"))
        res = analyse_text("::error file=/w/KasirPintar/LaporanView.swift,line=22,col=14::cannot find 'formatRupiah' "
                           "in scope\n/w/KasirPintar/LaporanView.swift:22:14: error: cannot find 'formatRupiah' in "
                           "scope\n** BUILD FAILED **\n")
        self.assertEqual(codes(res), ["compile"])
        self.assertEqual(res["errors"], 1)

    def test_formatter_hid_the_error(self):
        res = analyse_text("[10:02:11]: ▸ Compiling KasirPintarApp.swift\n"
                           "[10:02:16]: ▸ ** ARCHIVE FAILED **\n[10:02:16]: Exit status: 65\n"
                           "[10:02:16]: \U0001f4cb  /Users/runner/Library/Logs/gym/KasirPintar-KasirPintar.log\n")
        root = res["findings"][0]
        self.assertEqual(root["code"], "no_error_found")
        self.assertIn("/Users/runner/Library/Logs/gym/KasirPintar-KasirPintar.log", root["fixes"][1])

    def test_stdin(self):
        old = sys.stdin
        try:
            sys.stdin = io.TextIOWrapper(io.BytesIO(b"xcodebuild: error: The workspace named \"KasirPintar\" does "
                                                    b"not contain a scheme named \"KasirPintar-Staging\".\n"))
            code, out, err = run("-")
        finally:
            sys.stdin = old
        self.assertEqual(code, 1)
        self.assertIn("The scheme does not exist for xcodebuild", out)


if __name__ == "__main__":
    unittest.main()
