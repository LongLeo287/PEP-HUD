# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Focused unit tests for GitHub OAuth Device Flow config in issue_reporter."""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from fishing_intelligence import issue_reporter as ir
from fishing_intelligence.issue_reporter import (
    DEFAULT_GITHUB_OAUTH_CLIENT_ID,
    GITHUB_ISSUES_NEW_URL,
    GITHUB_OAUTH_BASE,
    GITHUB_OAUTH_CLIENT_ID_ENV,
    GITHUB_OAUTH_SCOPE,
    AuthRequiredError,
    DeviceAuthChallenge,
    DpapiTokenStore,
    GitHubIssueReporter,
    build_redacted_diagnostic_preview,
    redact_issue_text,
    resolve_github_oauth_client_id,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
ISSUE_REPORTER_PATH = REPO_ROOT / "fishing_intelligence" / "issue_reporter.py"


class _MemoryTokenStore:
    """In-memory token store stub for deterministic offline OAuth tests."""

    def __init__(self, initial: str | None = None) -> None:
        self._token = initial

    def has_token(self) -> bool:
        return bool(self._token)

    def load(self) -> str | None:
        return self._token

    def save(self, token: str) -> None:
        clean = str(token or "").strip()
        self._token = clean or None

    def clear(self) -> None:
        self._token = None


class IssueReporterOAuthConfigTests(unittest.TestCase):
    """Verify public OAuth Device Flow Client ID resolution and zero-secret posture."""

    def test_default_client_id_when_env_unset(self) -> None:
        self.assertEqual(DEFAULT_GITHUB_OAUTH_CLIENT_ID, "Ov23lioAM0zvadFhE1qw")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(GITHUB_OAUTH_CLIENT_ID_ENV, None)
            self.assertEqual(resolve_github_oauth_client_id(), "Ov23lioAM0zvadFhE1qw")
            with tempfile.TemporaryDirectory() as td:
                reporter = GitHubIssueReporter(
                    data_dir=Path(td),
                    token_store=_MemoryTokenStore(),
                )
                self.assertEqual(reporter.oauth_client_id, "Ov23lioAM0zvadFhE1qw")

    def test_default_client_id_when_env_blank(self) -> None:
        with mock.patch.dict(os.environ, {GITHUB_OAUTH_CLIENT_ID_ENV: "   "}, clear=False):
            self.assertEqual(resolve_github_oauth_client_id(), DEFAULT_GITHUB_OAUTH_CLIENT_ID)
            with tempfile.TemporaryDirectory() as td:
                reporter = GitHubIssueReporter(
                    data_dir=Path(td),
                    token_store=_MemoryTokenStore(),
                )
                self.assertEqual(reporter.oauth_client_id, DEFAULT_GITHUB_OAUTH_CLIENT_ID)

    def test_env_var_overrides_default_client_id(self) -> None:
        custom_env_id = "Ov23EnvOverrideClientId"
        with mock.patch.dict(
            os.environ,
            {GITHUB_OAUTH_CLIENT_ID_ENV: f"  {custom_env_id}  "},
            clear=False,
        ):
            self.assertEqual(resolve_github_oauth_client_id(), custom_env_id)
            with tempfile.TemporaryDirectory() as td:
                reporter = GitHubIssueReporter(
                    data_dir=Path(td),
                    token_store=_MemoryTokenStore(),
                )
                self.assertEqual(reporter.oauth_client_id, custom_env_id)

    def test_explicit_non_empty_client_id_overrides_env_and_default(self) -> None:
        with mock.patch.dict(
            os.environ,
            {GITHUB_OAUTH_CLIENT_ID_ENV: "Ov23EnvOverrideClientId"},
            clear=False,
        ):
            self.assertEqual(
                resolve_github_oauth_client_id("  Ov23ExplicitId  "),
                "Ov23ExplicitId",
            )
            with tempfile.TemporaryDirectory() as td:
                reporter = GitHubIssueReporter(
                    data_dir=Path(td),
                    token_store=_MemoryTokenStore(),
                    oauth_client_id="Ov23ExplicitId",
                )
                self.assertEqual(reporter.oauth_client_id, "Ov23ExplicitId")

    def test_explicit_empty_client_id_fails_closed_without_network(self) -> None:
        calls: list[tuple[str, dict[str, object]]] = []

        def fake_post(url, payload, headers, timeout):
            calls.append((url, dict(payload)))
            return 200, {}

        with mock.patch.dict(
            os.environ,
            {GITHUB_OAUTH_CLIENT_ID_ENV: "Ov23ShouldBeIgnored"},
            clear=False,
        ):
            for empty_val in ("", "   "):
                with tempfile.TemporaryDirectory() as td:
                    reporter = GitHubIssueReporter(
                        data_dir=Path(td),
                        token_store=_MemoryTokenStore(),
                        oauth_client_id=empty_val,
                        http_post_fn=fake_post,
                    )
                    self.assertEqual(reporter.oauth_client_id, "")
                    with self.assertRaises(AuthRequiredError):
                        reporter.start_device_flow()
                    challenge = DeviceAuthChallenge(
                        device_code="dc_unused",
                        user_code="ABCD-1234",
                        verification_uri="https://github.com/login/device",
                        expires_in=900,
                        interval=5,
                    )
                    with self.assertRaises(AuthRequiredError):
                        reporter.poll_device_token(challenge)

        self.assertEqual(calls, [], "Network must never be called when oauth_client_id is empty")

    def test_device_flow_start_payload_uses_only_client_id_and_minimal_scope(self) -> None:
        captured: list[tuple[str, dict[str, object], dict[str, str], float]] = []

        def fake_post(url, payload, headers, timeout):
            captured.append((url, dict(payload), dict(headers), float(timeout)))
            return 200, {
                "device_code": "dc_mock_value",
                "user_code": "WXYZ-5678",
                "verification_uri": "https://github.com/login/device",
                "expires_in": 900,
                "interval": 5,
            }

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(GITHUB_OAUTH_CLIENT_ID_ENV, None)
            with tempfile.TemporaryDirectory() as td:
                reporter = GitHubIssueReporter(
                    data_dir=Path(td),
                    token_store=_MemoryTokenStore(),
                    http_post_fn=fake_post,
                )
                challenge = reporter.start_device_flow()

        self.assertEqual(len(captured), 1)
        url, payload, headers, _timeout = captured[0]
        self.assertEqual(url, f"{GITHUB_OAUTH_BASE}/login/device/code")
        self.assertEqual(set(payload.keys()), {"client_id", "scope"})
        self.assertNotIn("client_secret", payload)
        self.assertEqual(payload["client_id"], "Ov23lioAM0zvadFhE1qw")
        self.assertEqual(payload["scope"], "public_repo")
        self.assertEqual(GITHUB_OAUTH_SCOPE, "public_repo")
        self.assertEqual(headers, {})
        self.assertEqual(challenge.user_code, "WXYZ-5678")
        self.assertEqual(challenge.verification_uri, "https://github.com/login/device")

    def test_device_flow_poll_payload_never_sends_client_secret(self) -> None:
        captured: list[tuple[str, dict[str, object]]] = []

        def fake_post(url, payload, headers, timeout):
            captured.append((url, dict(payload)))
            return 200, {"access_token": "gho_synthetic_test_token_0001"}

        token_store = _MemoryTokenStore()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(GITHUB_OAUTH_CLIENT_ID_ENV, None)
            with tempfile.TemporaryDirectory() as td:
                reporter = GitHubIssueReporter(
                    data_dir=Path(td),
                    token_store=token_store,
                    http_post_fn=fake_post,
                )
                challenge = DeviceAuthChallenge(
                    device_code="dc_mock_poll",
                    user_code="ABCD-EFGH",
                    verification_uri="https://github.com/login/device",
                    expires_in=900,
                    interval=5,
                )
                token = reporter.poll_device_token(challenge)

        self.assertEqual(token, "gho_synthetic_test_token_0001")
        self.assertEqual(token_store.load(), "gho_synthetic_test_token_0001")
        self.assertEqual(len(captured), 1)
        url, payload = captured[0]
        self.assertEqual(url, f"{GITHUB_OAUTH_BASE}/login/oauth/access_token")
        self.assertEqual(
            set(payload.keys()),
            {"client_id", "device_code", "grant_type"},
        )
        self.assertNotIn("client_secret", payload)
        self.assertEqual(payload["client_id"], "Ov23lioAM0zvadFhE1qw")
        self.assertEqual(
            payload["grant_type"],
            "urn:ietf:params:oauth:grant-type:device_code",
        )

    def test_source_contains_no_client_secret_or_hardcoded_tokens(self) -> None:
        source = ISSUE_REPORTER_PATH.read_text(encoding="utf-8")
        self.assertNotIn("client_secret", source)
        self.assertIsNone(
            re.search(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{10,}\b", source),
            "Hardcoded GitHub token prefix found in issue_reporter.py",
        )
        self.assertIsNone(
            re.search(r"\bgithub_pat_[A-Za-z0-9_]{10,}\b", source),
            "Hardcoded GitHub fine-grained PAT found in issue_reporter.py",
        )
        self.assertEqual(ir.GITHUB_OAUTH_SCOPE, "public_repo")

    def test_redaction_and_offline_fallback_remain_intact(self) -> None:
        sample = (
            "UID=123456789 account 987654321 player=DemoStar path=C:\\Users\\DemoUser\\secret.txt "
            "tok=ghp_SyntheticFakeToken1234567890 "
            "img=data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA"
        )
        redacted, counts = redact_issue_text(
            sample,
            sensitive_terms=("DemoStar", "123456789", "987654321"),
        )
        self.assertNotIn("123456789", redacted)
        self.assertNotIn("987654321", redacted)
        self.assertNotIn("DemoStar", redacted)
        self.assertNotIn("DemoUser", redacted)
        self.assertNotIn("ghp_SyntheticFakeToken", redacted)
        self.assertNotIn("iVBORw0KGgo", redacted)
        self.assertIn("UID:[REDACTED]", redacted)
        self.assertGreaterEqual(counts["tokens"], 1)
        self.assertGreaterEqual(counts["paths"], 1)
        self.assertGreaterEqual(counts["sensitive_terms"], 1)
        self.assertGreaterEqual(counts["raw_frames"], 1)

        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            preview = build_redacted_diagnostic_preview(
                category="ocr",
                user_summary="OCR issue for UID=123456789",
                user_details="Occurred at C:\\Users\\DemoUser\\AppData\\Local\\file.txt",
                data_dir=data_dir,
            )
            self.assertNotIn("123456789", preview.title)
            self.assertNotIn("123456789", preview.body_markdown)
            self.assertNotIn("DemoUser", preview.body_markdown)

            reporter = GitHubIssueReporter(
                data_dir=data_dir,
                token_store=_MemoryTokenStore(),
                oauth_client_id="",
            )
            with self.assertRaises(PermissionError):
                reporter.create_offline_fallback(preview, consent_confirmed=False)

            result = reporter.create_offline_fallback(preview, consent_confirmed=True)
            self.assertEqual(result.mode, "offline_fallback")
            self.assertTrue(result.issue_url.startswith(GITHUB_ISSUES_NEW_URL + "?"))
            self.assertIsNotNone(result.zip_path)
            assert result.zip_path is not None
            self.assertTrue(result.zip_path.is_file())
            with zipfile.ZipFile(result.zip_path, "r") as zf:
                self.assertEqual(
                    set(zf.namelist()),
                    {"issue-preview.md", "diagnostic-summary.json", "redacted-error-logs.txt"},
                )

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI test")
    def test_dpapi_token_store_roundtrip_is_encrypted_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = DpapiTokenStore(Path(td))
            self.assertFalse(store.has_token())
            sample_token = "gho_dpapi_roundtrip_synthetic_token"
            store.save(sample_token)
            self.assertTrue(store.has_token())
            raw_disk = store.path.read_bytes()
            self.assertNotIn(sample_token.encode("utf-8"), raw_disk)
            self.assertEqual(store.load(), sample_token)
            store.clear()
            self.assertFalse(store.has_token())

    def test_settings_diagnostics_detects_default_oauth_client_id(self) -> None:
        from fishing_intelligence.settings_ia import collect_settings_diagnostics

        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(GITHUB_OAUTH_CLIENT_ID_ENV, None)
            snap = collect_settings_diagnostics(data_dir=Path(td))
            self.assertTrue(snap.oauth_client_configured)


if __name__ == "__main__":
    unittest.main()
