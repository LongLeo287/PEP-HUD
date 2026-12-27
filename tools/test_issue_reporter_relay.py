# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for 1-click anonymous GitHub Issue Relay (NEVER hits live production endpoint)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest import mock
from urllib import error as urllib_error

from fishing_intelligence.crash_guard import build_redacted_crash_record, show_standalone_crash_dialog
from fishing_intelligence.i18n import APP_VERSION
from fishing_intelligence.issue_reporter import (
    DEFAULT_ISSUE_RELAY_URL,
    ISSUE_RELAY_URL_ENV,
    GitHubIssueReporter,
    IssueRelayError,
    build_redacted_diagnostic_preview,
    resolve_issue_relay_url,
    submit_issue_via_relay,
)
from fishing_intelligence.launcher_profiles import ProfileStore
from fishing_intelligence.manager_window import PepHudManagerWindow


class _FakeHttpResponse:
    def __init__(self, status: int, body: dict):
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class IssueReporterRelayTests(unittest.TestCase):
    """Verify payload, headers, client-side redaction, status handling, and 1-click UI wiring."""

    def test_resolve_relay_url_default_and_env_override(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ISSUE_RELAY_URL_ENV, None)
            self.assertEqual(resolve_issue_relay_url(), DEFAULT_ISSUE_RELAY_URL)
            self.assertEqual(DEFAULT_ISSUE_RELAY_URL, "https://pep-hud.vercel.app/api/report")
        with mock.patch.dict(os.environ, {ISSUE_RELAY_URL_ENV: "https://example.test/api/report"}, clear=False):
            self.assertEqual(resolve_issue_relay_url(), "https://example.test/api/report")
            self.assertEqual(resolve_issue_relay_url("https://explicit.test/report"), "https://explicit.test/report")

    def test_submit_via_relay_urlopen_payload_header_redaction_and_201(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            ProfileStore(data_dir / "profiles.sqlite3").save("SecretFisher", "987654321", star_code="STAR-XYZ-99")
            preview = build_redacted_diagnostic_preview(
                category="overlay",
                user_summary=r"Overlay bug for SecretFisher 987654321 in C:\Users\Alice\Desktop\pep.log",
                user_details="Token ghp_abcdefghijklmnopqrstuvwxyz123456 star STAR-XYZ-99",
                data_dir=data_dir,
            )
            captured: dict[str, object] = {}

            def fake_urlopen(req, timeout=None):
                captured["url"] = req.full_url
                captured["method"] = req.get_method()
                captured["headers"] = {k.lower(): v for k, v in req.header_items()}
                captured["body"] = json.loads(req.data.decode("utf-8"))
                captured["timeout"] = timeout
                return _FakeHttpResponse(
                    201,
                    {
                        "ok": True,
                        "issue_number": 42,
                        "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/42",
                    },
                )

            with mock.patch("fishing_intelligence.issue_reporter.urllib_request.urlopen", side_effect=fake_urlopen):
                res = submit_issue_via_relay(
                    preview,
                    consent_confirmed=True,
                    is_crash=False,
                    data_dir=data_dir,
                    locale="en",
                )

            self.assertEqual(res.mode, "relay")
            self.assertEqual(res.issue_number, 42)
            self.assertEqual(res.issue_url, "https://github.com/LongLeo287/PEP-HUD/issues/42")
            self.assertEqual(captured["url"], DEFAULT_ISSUE_RELAY_URL)
            self.assertEqual(captured["method"], "POST")
            self.assertEqual(captured["timeout"], 15.0)

            headers = captured["headers"]
            self.assertEqual(headers.get("x-pep-hud-client"), f"pep-hud/{APP_VERSION}")
            self.assertIn("application/json", headers.get("content-type", ""))

            body = captured["body"]
            self.assertEqual(set(body.keys()), {"title", "body", "category", "app_version", "is_crash"})
            self.assertEqual(body["category"], "overlay")
            self.assertEqual(body["app_version"], APP_VERSION)
            self.assertFalse(body["is_crash"])
            serialized = json.dumps(body)
            self.assertNotIn("987654321", serialized)
            self.assertNotIn("SecretFisher", serialized)
            self.assertNotIn("STAR-XYZ-99", serialized)
            self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", serialized)
            self.assertNotIn(r"C:\Users\Alice", serialized)

    def test_relay_error_codes_429_503_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            preview = build_redacted_diagnostic_preview(
                category="general",
                user_summary="Test error",
                user_details="Details",
                data_dir=data_dir,
            )

            # 429 rate-limit
            def _http_429(req, timeout=None):
                raise urllib_error.HTTPError(
                    req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b'{"error":"rate_limited"}')
                )

            with mock.patch("fishing_intelligence.issue_reporter.urllib_request.urlopen", side_effect=_http_429):
                with self.assertRaises(IssueRelayError) as ctx429:
                    submit_issue_via_relay(preview, consent_confirmed=True, locale="vi")
                self.assertEqual(ctx429.exception.status_code, 429)
                self.assertEqual(ctx429.exception.code, "rate_limited")
                self.assertIn(".zip", str(ctx429.exception))

            # 503 relay unavailable
            def _http_503(req, timeout=None):
                raise urllib_error.HTTPError(
                    req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b'{"error":"maintenance"}')
                )

            with mock.patch("fishing_intelligence.issue_reporter.urllib_request.urlopen", side_effect=_http_503):
                with self.assertRaises(IssueRelayError) as ctx503:
                    submit_issue_via_relay(preview, consent_confirmed=True, locale="en")
                self.assertEqual(ctx503.exception.status_code, 503)
                self.assertEqual(ctx503.exception.code, "relay_unavailable")
                self.assertIn(".zip", str(ctx503.exception))

            # Network timeout
            with mock.patch(
                "fishing_intelligence.issue_reporter.urllib_request.urlopen",
                side_effect=TimeoutError("timed out"),
            ):
                with self.assertRaises(IssueRelayError) as ctx_to:
                    submit_issue_via_relay(preview, consent_confirmed=True, locale="en")
                self.assertEqual(ctx_to.exception.code, "network_error")
                self.assertIn(".zip", str(ctx_to.exception))

    def test_crash_guard_standalone_dialog_sends_is_crash_true_without_oauth(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            posts: list[tuple[str, dict, dict]] = []

            def fake_post(url, payload, headers, timeout):
                posts.append((url, dict(payload), dict(headers)))
                return 201, {
                    "ok": True,
                    "issue_number": 99,
                    "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/99",
                }

            reporter = GitHubIssueReporter(data_dir=data_dir, http_post_fn=fake_post)
            rec = build_redacted_crash_record(
                data_dir=data_dir,
                component="manager",
                reason="startup_crash",
                exception_type="RuntimeError",
                summary="Synthetic crash test",
                traceback_text="Traceback (most recent call last):\nRuntimeError: boom",
                startup_crash=True,
            )
            opened_urls: list[str] = []
            root = tk.Tk()
            root.withdraw()
            root.geometry("+20000+20000")
            try:
                win = show_standalone_crash_dialog(
                    rec,
                    data_dir=data_dir,
                    language="en",
                    open_url_fn=lambda u: (opened_urls.append(u), True)[1],
                    reporter=reporter,
                    run_mainloop=False,
                    master=root,
                )
                win.withdraw()
                win._consent_var.set(True)
                win._on_submit()
                # Wait briefly for worker thread + UI queue pump
                import time
                deadline = time.monotonic() + 3.0
                while not win._issue_link_url and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.03)
                self.assertEqual(len(posts), 1)
                self.assertEqual(posts[0][0], DEFAULT_ISSUE_RELAY_URL)
                self.assertTrue(posts[0][1]["is_crash"])
                self.assertEqual(posts[0][1]["category"], "crash")
                self.assertEqual(win._issue_link_url, "https://github.com/LongLeo287/PEP-HUD/issues/99")
                self.assertIn("https://github.com/LongLeo287/PEP-HUD/issues/99", opened_urls)
                win._close()
            finally:
                root.destroy()

    def test_manager_report_issue_dialog_1click_relay_without_oauth_wall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            posts: list[tuple[str, dict, dict]] = []

            def fake_post(url, payload, headers, timeout):
                posts.append((url, dict(payload), dict(headers)))
                return 201, {
                    "ok": True,
                    "issue_number": 77,
                    "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/77",
                }

            opened_urls: list[str] = []
            root = tk.Tk()
            root.withdraw()
            root.geometry("+20000+20000")
            app = PepHudManagerWindow(
                data_dir=data_dir,
                master=root,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                open_url_fn=lambda u: (opened_urls.append(u), True)[1],
            )
            try:
                app.window.withdraw()
                app._issue_reporter = GitHubIssueReporter(data_dir=data_dir, http_post_fn=fake_post)
                dlg = app.open_report_issue_dialog(initial_category="overlay", initial_summary="Dock test")
                dlg.withdraw()
                dlg._consent_var.set(True)
                dlg._on_submit()
                import time
                deadline = time.monotonic() + 3.0
                while not dlg._issue_link_url and time.monotonic() < deadline:
                    app._drain_ui_queue()
                    root.update()
                    time.sleep(0.03)
                self.assertEqual(len(posts), 1)
                self.assertEqual(posts[0][0], DEFAULT_ISSUE_RELAY_URL)
                self.assertFalse(posts[0][1]["is_crash"])
                self.assertEqual(dlg._issue_link_url, "https://github.com/LongLeo287/PEP-HUD/issues/77")
                app._close_report_issue_dialog()
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
