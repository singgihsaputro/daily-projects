import base64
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
import push_doctor as pd  # noqa: E402

FX = os.path.join(HERE, "fixtures")


def fx(*parts):
    return os.path.join(FX, *parts)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = pd.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, (json.loads(out) if out.strip() else None), err


def error_ids(res):
    return {e["id"]: e for e in res["errors"]}


def finding_ids(res):
    return [f["id"] for f in res["findings"]]


class Temp(object):
    def __enter__(self):
        self.dir = tempfile.mkdtemp()
        return self

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def __exit__(self, *a):
        shutil.rmtree(self.dir)


def b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


class SendLogTests(unittest.TestCase):
    def test_fcm_v1_log_grouped_by_cause(self):
        code, res, _ = run_json([fx("fcm", "push-worker.log"), fx("fcm", "google-services.json")])
        self.assertEqual(code, 1)
        errs = error_ids(res)
        self.assertEqual(errs["token-unregistered"]["count"], 3)
        self.assertEqual(errs["token-unregistered"]["tokens"], 1)
        for cid in ("token-invalid", "sender-mismatch", "apns-auth-in-firebase", "fcm-quota", "fcm-unavailable"):
            self.assertIn(cid, errs)
        self.assertEqual(errs["token-invalid"]["action"], "fix token storage")
        self.assertEqual(res["sends"], {"succeeded": 2, "failed": 9})

    def test_staging_project_vs_app_project(self):
        _, res, _ = run_json([fx("fcm", "push-worker.log"), fx("fcm", "google-services.json")])
        f = next(f for f in res["findings"] if f["id"] == "project-mismatch")
        self.assertIn("kopi-senja-staging", f["title"])
        self.assertIn("kopi-senja-prod", f["title"])

    def test_apns_tokens_sent_to_fcm_and_dead_tokens_resent(self):
        _, res, _ = run_json([fx("fcm", "push-worker.log")])
        ids = finding_ids(res)
        self.assertIn("token-kind", ids)
        self.assertIn("dead-token-resend", ids)
        resend = next(f for f in res["findings"] if f["id"] == "dead-token-resend")
        self.assertIn("x3", resend["evidence"][0])

    def test_apns_provider_log(self):
        code, res, _ = run_json([fx("apns", "apns-sender.log")])
        self.assertEqual(code, 1)
        errs = error_ids(res)
        self.assertEqual(set(errs["apns-provider-token"]["codes"]), {"ExpiredProviderToken",
                                                                     "TooManyProviderTokenUpdates"})
        self.assertEqual(errs["token-unregistered"]["count"], 2)
        self.assertIn("apns-topic", errs)
        self.assertIn("apns-bad-device-token", errs)
        self.assertEqual(res["sends"]["succeeded"], 1)

    def test_legacy_api_response(self):
        code, res, _ = run_json([fx("legacy", "fcm-send-response.json")])
        self.assertEqual(code, 1)
        self.assertIn("fcm-legacy-api", finding_ids(res))
        errs = error_ids(res)
        self.assertEqual(errs["token-unregistered"]["codes"], {"NotRegistered": 1})
        self.assertEqual(errs["sender-mismatch"]["codes"], {"MismatchSenderId": 1})

    def test_admin_sdk_codes(self):
        _, res, _ = run_json([fx("admin", "notify-service.log")])
        errs = error_ids(res)
        self.assertEqual(set(errs), {"token-unregistered", "sender-mismatch", "apns-auth-in-firebase"})
        self.assertEqual(res["sends"]["failed"], 3)


class RequestTests(unittest.TestCase):
    def test_fcm_message_checks(self):
        code, res, _ = run_json([fx("fcm", "order-ready-message.json")])
        self.assertEqual(code, 1)
        ids = finding_ids(res)
        for fid in ("data-types", "data-reserved", "ttl", "background-priority", "android-priority"):
            self.assertIn(fid, ids)
        types = next(f for f in res["findings"] if f["id"] == "data-types")
        self.assertIn("order_id", types["explanation"])

    def test_apns_curl_development_build_on_production_host(self):
        code, res, _ = run_json([fx("apns", "send-test-curl.txt"), fx("ios", "KopiSenja.entitlements"),
                                 fx("ios", "Info.plist"), "--bundle-id", "com.kopisenja.app"])
        self.assertEqual(code, 1)
        ids = finding_ids(res)
        self.assertIn("env-mismatch", ids)
        self.assertIn("topic", ids)
        self.assertIn("badge", ids)
        self.assertIn("jwt-ok", ids)
        self.assertIn("swizzling-off", ids)
        self.assertEqual(error_ids(res)["apns-bad-device-token"]["tokens"], 1)

    def test_bad_jwt_and_silent_push_without_background_mode(self):
        jwt = b64({"alg": "HS256", "kid": "short"}) + "." + b64({"iss": "KS9TEAM123"}) + ".c2ln"
        req = {"host": "https://api.sandbox.push.apple.com", "headers": {
            "apns-topic": "com.kopisenja.app", "apns-push-type": "background", "apns-priority": "5",
            "authorization": "bearer " + jwt}, "payload": {"aps": {"content-available": 1}, "sync": "menu"}}
        with Temp() as t:
            p = t.write("silent.json", json.dumps(req))
            code, res, _ = run_json([p, fx("ios", "Info.plist")])
        ids = finding_ids(res)
        self.assertEqual(code, 1)
        self.assertIn("jwt", ids)
        self.assertIn("background-mode", ids)
        jwt_f = next(f for f in res["findings"] if f["id"] == "jwt")
        self.assertIn("ES256", jwt_f["title"])

    def test_payload_over_limit(self):
        msg = {"message": {"topic": "promo", "notification": {"title": "Promo", "body": "x" * 4200},
                           "android": {"notification": {"channel_id": "promo"}}}}
        with Temp() as t:
            p = t.write("big.json", json.dumps(msg))
            _, res, _ = run_json([p])
        self.assertIn("payload-size", finding_ids(res))


class SetupTests(unittest.TestCase):
    def test_manifest_targeting_34_without_post_notifications(self):
        _, res, _ = run_json([fx("android", "AndroidManifest.xml")])
        f = next(f for f in res["findings"] if f["id"] == "post-notifications")
        self.assertEqual(f["severity"], "error")
        self.assertIn("service-exported", finding_ids(res))

    def test_manifest_without_target_sdk_is_a_warning(self):
        with open(fx("android", "AndroidManifest.xml")) as fh:
            text = fh.read().replace('android:targetSdkVersion="34"', "")
        with Temp() as t:
            p = t.write("AndroidManifest.xml", text)
            _, res, _ = run_json([p])
            _, res34, _ = run_json([p, "--target-sdk", "34"])
        self.assertEqual(next(f for f in res["findings"] if f["id"] == "post-notifications")["severity"], "warning")
        self.assertEqual(next(f for f in res34["findings"] if f["id"] == "post-notifications")["severity"], "error")


class CliTests(unittest.TestCase):
    def test_clean_input_exits_zero(self):
        code, out, _ = run([fx("clean", "order-ready-message.json"), fx("clean", "push-worker.log")])
        self.assertEqual(code, 0)
        self.assertIn("No problem found", out)

    def test_unrecognised_input_exits_two(self):
        code, out, err = run([fx("not-push.txt")])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("not recognised", err)
        self.assertNotIn("Traceback", err)

    def test_tokens_are_masked_in_report(self):
        with open(fx("fcm", "push-worker.log")) as fh:
            tokens = [w.split("=", 1)[1] for line in fh for w in line.split() if w.startswith("token=")]
        _, out, _ = run([fx("fcm", "push-worker.log")])
        self.assertTrue(tokens)
        for tok in tokens:
            self.assertNotIn(tok, out)


if __name__ == "__main__":
    unittest.main()
