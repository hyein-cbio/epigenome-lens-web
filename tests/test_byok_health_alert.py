"""Test health diagnostics and Slack notifications without opening network sockets."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


OPS = Path(__file__).resolve().parents[1] / "deploy/byok_ops"


def load(name):
    spec = importlib.util.spec_from_file_location(name, OPS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


alert = load("slack-alert")
verify = load("verify-public")


class SlackHealthAlertTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.member = "U000TEST1"
        self.token = "xoxb-offline-test-only"
        for name, value in (("member-id", self.member), ("bot-token", self.token)):
            path = self.directory / name
            path.write_text(value + "\n")
            path.chmod(0o600)

    def test_explicit_test_sends_to_bot_dm_not_member_or_public_channel(self):
        with patch.object(alert, "slack", side_effect=[{"channel": {"id": "D000TEST1"}}, {"ok": True}]) as call:
            alert.send(self.directory, "test")
        opener, method, data, token = call.call_args_list[0].args
        self.assertEqual((method, data, token), ("conversations.open", {"users": self.member, "return_im": True}, self.token))
        self.assertTrue(any(isinstance(handler, alert.NoRedirect) for handler in opener.handlers))
        _, method, data, _ = call.call_args_list[1].args
        self.assertEqual((method, data["channel"]), ("chat.postMessage", "D000TEST1"))
        self.assertIn("[TEST]", data["text"])
        self.assertNotIn(self.token, data["text"])

    def test_credentials_require_private_files_and_refuse_symlink(self):
        token = self.directory / "bot-token"
        token.chmod(0o644)
        with self.assertRaises(alert.AlertFailure):
            alert.credentials(self.directory)
        token.chmod(0o600)
        token.rename(token.with_suffix(".real"))
        token.symlink_to(token.with_suffix(".real"))
        with self.assertRaises(alert.AlertFailure):
            alert.credentials(self.directory)

    def test_unexpected_slack_reason_is_redacted(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def read(self, _):
                return json.dumps({"ok": False, "error": "untrusted provider output"}).encode()

        class Opener:
            def open(self, request, timeout):
                return Response()

        with self.assertRaises(alert.AlertFailure) as failure:
            alert.slack(Opener(), "conversations.open", {}, self.token)
        self.assertEqual((failure.exception.status, failure.exception.reason), (200, "slack_rejected"))

    def test_only_a_dm_channel_id_is_accepted(self):
        with patch.object(alert, "slack", return_value={"channel": {"id": "C000TEST1"}}) as call:
            with self.assertRaises(alert.AlertFailure) as failure:
                alert.send(self.directory, "test")
        self.assertEqual(failure.exception.reason, "invalid_channel")
        self.assertEqual(call.call_count, 1)


class HealthProbeDiagnosticsTests(unittest.TestCase):
    def test_preflight_accepts_only_allowlisted_gateway_failures(self):
        state = Path(self.enterContext(TemporaryDirectory()))
        (state / "canary-code").write_text("a" * 64)
        for supplied, expected in (("service_auth", "service_auth"), ("arbitrary upstream error", "unexpected_http")):
            with self.subTest(supplied=supplied), patch.object(verify, "STATE", state), \
                    patch.object(verify, "addresses", return_value=["192.0.2.1"]), \
                    patch.object(verify, "request", return_value=(502, {}, {"reason": supplied})):
                with self.assertRaises(verify.ProbeFailure) as failure:
                    verify.check("ready", "on")
                self.assertEqual((failure.exception.step, failure.exception.status, failure.exception.reason),
                                 ("preflight", 502, expected))

    def test_challenge_and_invalid_json_keep_http_status_without_response_body(self):
        for extra, expected in (("cf-mitigated: challenge\r\n", "cloudflare_challenge"), ("", "response_format")):
            with self.subTest(extra=extra):
                def curl(argv, **_):
                    Path(argv[argv.index("-D") + 1]).write_text("HTTP/2 403\r\n" + extra)
                    Path(argv[argv.index("-o") + 1]).write_text("<html>untrusted response</html>")
                    return "403"

                with patch.object(verify.subprocess, "check_output", side_effect=curl):
                    with self.assertRaises(verify.ProbeFailure) as failure:
                        verify.request(verify.SITE, "/api/byok/status", step="public_status")
                self.assertEqual((failure.exception.status, failure.exception.reason), (403, expected))
