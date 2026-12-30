# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Local anonymous Report Replies Inbox storage and ETag-cached GitHub poller."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Mapping
from urllib import error as urllib_error
from urllib import request as urllib_request

from .i18n import APP_VERSION


SUBMITTED_ISSUES_FILENAME = "submitted_issues.json"
MAX_STORED_ISSUES = 20
DEFAULT_GITHUB_OWNER = "LongLeo287"
DEFAULT_GITHUB_REPO = "PEP-HUD"
DEFAULT_GITHUB_API_BASE = "https://api.github.com"
DEFAULT_AUTO_POLL_COOLDOWN_SECONDS = 600.0
ACTIVE_WINDOW_DAYS = 30
TRUSTED_MAINTAINER_LOGINS: frozenset[str] = frozenset({"longleo287"})
TRUSTED_AUTHOR_ASSOCIATIONS: frozenset[str] = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

_MD_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\n?|```")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_MD_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_MD_QUOTE_RE = re.compile(r"^\s*>\s?", re.MULTILINE)
_MD_MULTI_NL_RE = re.compile(r"\n{3,}")
_UID_SCRUB_RE = re.compile(r"\b\d{8,12}\b")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime | None = None) -> str:
    val = dt if dt is not None else _utc_now()
    return val.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_utc(text: str | None) -> datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _sanitize_public_text(text: str | None, *, max_len: int = 1600) -> str:
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    s = _WIN_PATH_RE.sub("<path>", s)
    s = _UID_SCRUB_RE.sub("<id>", s)
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def format_owner_reply_plain_text(markdown_body: str | None) -> str:
    """Strip raw markdown clutter cleanly for crisp plain-text display inside the app."""
    raw = str(markdown_body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    text = _MD_CODE_FENCE_RE.sub("", raw)
    text = _MD_LINK_RE.sub(r"\1 (\2)", text)
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_QUOTE_RE.sub("", text)
    text = _MD_BOLD_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)
    text = _MD_ITALIC_RE.sub(r"\1", text)
    text = text.replace("`", "")
    text = _MD_MULTI_NL_RE.sub("\n\n", text)
    return text.strip()


def is_trusted_maintainer_comment(comment: Mapping[str, Any]) -> bool:
    """Strictly allow ONLY comments authored by LongLeo287 or official repo maintainers."""
    if not isinstance(comment, Mapping):
        return False
    user = comment.get("user")
    login = str(user.get("login") or "").strip().lower() if isinstance(user, Mapping) else ""
    assoc = str(comment.get("author_association") or "").strip().upper()
    return (login in TRUSTED_MAINTAINER_LOGINS) or (assoc in TRUSTED_AUTHOR_ASSOCIATIONS)


@dataclass(frozen=True, slots=True)
class SubmittedIssueRecord:
    issue_number: int
    url: str
    title: str
    category: str
    submitted_at_utc: str
    state: str = "open"
    comments_count: int = 0
    issue_etag: str = ""
    comments_etag: str = ""
    last_owner_comment_id: int = 0
    last_owner_comment_at: str = ""
    last_owner_comment_body: str = ""
    last_seen_comment_id: int = 0
    last_seen_state: str = "open"
    last_checked_at_utc: str = ""

    @property
    def is_unread(self) -> bool:
        if int(self.last_owner_comment_id) > int(self.last_seen_comment_id):
            return True
        if str(self.state).lower() == "closed" and str(self.last_seen_state).lower() != "closed":
            return True
        return False

    def to_mapping(self) -> dict[str, Any]:
        return {
            "issue_number": int(self.issue_number),
            "url": str(self.url),
            "title": str(self.title),
            "category": str(self.category),
            "submitted_at_utc": str(self.submitted_at_utc),
            "state": "closed" if str(self.state).lower() == "closed" else "open",
            "comments_count": max(0, int(self.comments_count)),
            "issue_etag": str(self.issue_etag),
            "comments_etag": str(self.comments_etag),
            "last_owner_comment_id": max(0, int(self.last_owner_comment_id)),
            "last_owner_comment_at": str(self.last_owner_comment_at),
            "last_owner_comment_body": str(self.last_owner_comment_body),
            "last_seen_comment_id": max(0, int(self.last_seen_comment_id)),
            "last_seen_state": "closed" if str(self.last_seen_state).lower() == "closed" else "open",
            "last_checked_at_utc": str(self.last_checked_at_utc),
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "SubmittedIssueRecord | None":
        if not isinstance(raw, Mapping):
            return None
        try:
            num = int(raw.get("issue_number") or 0)
        except (TypeError, ValueError):
            return None
        if num <= 0:
            return None
        url = str(raw.get("url") or "").strip()
        if not url:
            url = f"https://github.com/{DEFAULT_GITHUB_OWNER}/{DEFAULT_GITHUB_REPO}/issues/{num}"
        state_val = "closed" if str(raw.get("state") or "").strip().lower() == "closed" else "open"
        seen_state_val = "closed" if str(raw.get("last_seen_state") or "open").strip().lower() == "closed" else "open"
        return cls(
            issue_number=num,
            url=url,
            title=_sanitize_public_text(raw.get("title") or f"Issue #{num}", max_len=180),
            category=str(raw.get("category") or "general").strip().lower() or "general",
            submitted_at_utc=str(raw.get("submitted_at_utc") or ""),
            state=state_val,
            comments_count=max(0, int(raw.get("comments_count") or 0)),
            issue_etag=str(raw.get("issue_etag") or ""),
            comments_etag=str(raw.get("comments_etag") or ""),
            last_owner_comment_id=max(0, int(raw.get("last_owner_comment_id") or 0)),
            last_owner_comment_at=str(raw.get("last_owner_comment_at") or ""),
            last_owner_comment_body=_sanitize_public_text(raw.get("last_owner_comment_body") or "", max_len=2400),
            last_seen_comment_id=max(0, int(raw.get("last_seen_comment_id") or 0)),
            last_seen_state=seen_state_val,
            last_checked_at_utc=str(raw.get("last_checked_at_utc") or ""),
        )


@dataclass(frozen=True, slots=True)
class InboxPollResult:
    checked: int = 0
    updated: int = 0
    not_modified: int = 0
    unread_count: int = 0
    skipped_cooldown: bool = False
    skipped_empty: bool = False
    errors: int = 0


def _default_http_get_json(
    url: str,
    *,
    etag: str = "",
    timeout: float = 8.0,
) -> tuple[int, Any, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"PEP-HUD/{APP_VERSION}",
    }
    if etag:
        headers["If-None-Match"] = etag
    req = urllib_request.Request(url, headers=headers, method="GET")
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            resp_etag = str(resp.headers.get("ETag") or "")
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else None
            return status, payload, resp_etag
    except urllib_error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        resp_etag = str(exc.headers.get("ETag") or "") if getattr(exc, "headers", None) else etag
        if code == 304:
            return 304, None, resp_etag
        return code, None, etag


class ReportInboxStore:
    """Thread-safe local JSON store and zero-rate-limit ETag poller for submitted reports."""

    def __init__(
        self,
        data_dir: Path,
        *,
        api_base: str = DEFAULT_GITHUB_API_BASE,
        owner: str = DEFAULT_GITHUB_OWNER,
        repo: str = DEFAULT_GITHUB_REPO,
        cooldown_seconds: float = DEFAULT_AUTO_POLL_COOLDOWN_SECONDS,
        http_get_fn: Callable[..., tuple[int, Any, str]] | None = None,
        clock_fn: Callable[[], float] | None = None,
        now_utc_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / SUBMITTED_ISSUES_FILENAME
        self.api_base = str(api_base or DEFAULT_GITHUB_API_BASE).rstrip("/")
        self.owner = str(owner or DEFAULT_GITHUB_OWNER).strip()
        self.repo = str(repo or DEFAULT_GITHUB_REPO).strip()
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._http_get = http_get_fn or _default_http_get_json
        self._clock = clock_fn or time.monotonic
        self._now_utc = now_utc_fn or _utc_now
        self._lock = threading.RLock()
        self._last_poll_mono: float = -1e9

    def list_records(self) -> list[SubmittedIssueRecord]:
        with self._lock:
            return self._load_locked()

    def _load_locked(self) -> list[SubmittedIssueRecord]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = raw.get("issues") if isinstance(raw, Mapping) else raw
        if not isinstance(items, list):
            return []
        out: list[SubmittedIssueRecord] = []
        seen: set[int] = set()
        for entry in items:
            rec = SubmittedIssueRecord.from_mapping(entry)
            if rec is not None and rec.issue_number not in seen:
                seen.add(rec.issue_number)
                out.append(rec)
        return out[:MAX_STORED_ISSUES]

    def _save_locked(self, records: list[SubmittedIssueRecord]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "issues": [r.to_mapping() for r in records[:MAX_STORED_ISSUES]],
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def record_submitted_issue(
        self,
        *,
        issue_number: int,
        url: str,
        title: str,
        category: str = "general",
        submitted_at_utc: str | None = None,
    ) -> SubmittedIssueRecord:
        num = int(issue_number)
        if num <= 0:
            raise ValueError("issue_number must be positive")
        clean_url = str(url or "").strip() or f"https://github.com/{self.owner}/{self.repo}/issues/{num}"
        clean_title = _sanitize_public_text(title or f"Issue #{num}", max_len=180)
        clean_cat = str(category or "general").strip().lower() or "general"
        stamp = str(submitted_at_utc or _iso_utc(self._now_utc()))
        rec = SubmittedIssueRecord(
            issue_number=num,
            url=clean_url,
            title=clean_title,
            category=clean_cat,
            submitted_at_utc=stamp,
            state="open",
            comments_count=0,
            last_seen_comment_id=0,
            last_seen_state="open",
        )
        with self._lock:
            existing = [r for r in self._load_locked() if r.issue_number != num]
            updated = [rec, *existing][:MAX_STORED_ISSUES]
            self._save_locked(updated)
        return rec

    def get_unread_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._load_locked() if r.is_unread)

    def mark_issue_seen(self, issue_number: int) -> bool:
        num = int(issue_number)
        with self._lock:
            records = self._load_locked()
            changed = False
            out: list[SubmittedIssueRecord] = []
            for r in records:
                if r.issue_number == num and r.is_unread:
                    out.append(
                        replace(
                            r,
                            last_seen_comment_id=max(r.last_seen_comment_id, r.last_owner_comment_id),
                            last_seen_state=r.state,
                        )
                    )
                    changed = True
                else:
                    out.append(r)
            if changed:
                self._save_locked(out)
            return changed

    def mark_all_seen(self) -> int:
        with self._lock:
            records = self._load_locked()
            marked = 0
            out: list[SubmittedIssueRecord] = []
            for r in records:
                if r.is_unread:
                    out.append(
                        replace(
                            r,
                            last_seen_comment_id=max(r.last_seen_comment_id, r.last_owner_comment_id),
                            last_seen_state=r.state,
                        )
                    )
                    marked += 1
                else:
                    out.append(r)
            if marked > 0:
                self._save_locked(out)
            return marked

    def _is_poll_eligible(self, rec: SubmittedIssueRecord, now_dt: datetime) -> bool:
        if rec.state != "closed":
            return True
        sub_dt = _parse_iso_utc(rec.submitted_at_utc)
        if sub_dt is None:
            return False
        return (now_dt - sub_dt) <= timedelta(days=ACTIVE_WINDOW_DAYS)

    def poll_updates(self, *, force: bool = False, timeout: float = 8.0) -> InboxPollResult:
        with self._lock:
            records = self._load_locked()
            if not records:
                return InboxPollResult(skipped_empty=True, unread_count=0)
            now_mono = float(self._clock())
            if not force and (now_mono - self._last_poll_mono) < self.cooldown_seconds:
                return InboxPollResult(
                    skipped_cooldown=True,
                    unread_count=sum(1 for r in records if r.is_unread),
                )
            now_dt = self._now_utc()
            eligible_nums = {r.issue_number for r in records if force or self._is_poll_eligible(r, now_dt)}
            if not eligible_nums:
                return InboxPollResult(
                    skipped_empty=True,
                    unread_count=sum(1 for r in records if r.is_unread),
                )
            snapshot = list(records)
            self._last_poll_mono = now_mono

        checked = 0
        updated = 0
        not_modified = 0
        errors = 0
        updates_by_num: dict[int, SubmittedIssueRecord] = {}
        checked_stamp = _iso_utc(self._now_utc())

        for rec in snapshot:
            if rec.issue_number not in eligible_nums:
                continue
            checked += 1
            issue_url = f"{self.api_base}/repos/{self.owner}/{self.repo}/issues/{rec.issue_number}"
            try:
                status, payload, resp_etag = self._http_get(issue_url, etag=rec.issue_etag, timeout=timeout)
            except Exception:
                errors += 1
                continue
            if status == 304:
                not_modified += 1
                updates_by_num[rec.issue_number] = replace(rec, last_checked_at_utc=checked_stamp)
                continue
            if status in (403, 429):
                errors += 1
                break
            if status != 200 or not isinstance(payload, Mapping):
                errors += 1
                continue

            new_state = "closed" if str(payload.get("state") or "").strip().lower() == "closed" else "open"
            new_comments_count = max(0, int(payload.get("comments") or 0))
            new_etag = resp_etag or rec.issue_etag
            new_title = _sanitize_public_text(payload.get("title") or rec.title, max_len=180)
            new_owner_id = rec.last_owner_comment_id
            new_owner_at = rec.last_owner_comment_at
            new_owner_body = rec.last_owner_comment_body
            new_comments_etag = rec.comments_etag

            should_fetch_comments = new_comments_count > 0 and (
                new_comments_count != rec.comments_count or not rec.comments_etag
            )
            if should_fetch_comments:
                comments_url = f"{issue_url}/comments?per_page=100"
                try:
                    c_status, c_payload, c_etag = self._http_get(
                        comments_url, etag=rec.comments_etag, timeout=timeout,
                    )
                except Exception:
                    errors += 1
                    c_status, c_payload, c_etag = 0, None, rec.comments_etag
                if c_status == 200 and isinstance(c_payload, list):
                    new_comments_etag = c_etag or rec.comments_etag
                    for item in c_payload:
                        if not is_trusted_maintainer_comment(item):
                            continue
                        try:
                            cid = int(item.get("id") or 0)
                        except (TypeError, ValueError):
                            continue
                        if cid >= new_owner_id:
                            new_owner_id = cid
                            new_owner_at = str(item.get("updated_at") or item.get("created_at") or "")
                            new_owner_body = _sanitize_public_text(
                                format_owner_reply_plain_text(item.get("body") or ""),
                                max_len=2400,
                            )
                elif c_status == 304:
                    new_comments_etag = c_etag or rec.comments_etag

            nxt = replace(
                rec,
                title=new_title,
                state=new_state,
                comments_count=new_comments_count,
                issue_etag=new_etag,
                comments_etag=new_comments_etag,
                last_owner_comment_id=new_owner_id,
                last_owner_comment_at=new_owner_at,
                last_owner_comment_body=new_owner_body,
                last_checked_at_utc=checked_stamp,
            )
            if (
                nxt.state != rec.state
                or nxt.last_owner_comment_id != rec.last_owner_comment_id
                or nxt.last_owner_comment_body != rec.last_owner_comment_body
            ):
                updated += 1
            updates_by_num[rec.issue_number] = nxt

        with self._lock:
            cur_records = self._load_locked()
            merged: list[SubmittedIssueRecord] = []
            for r in cur_records:
                upd = updates_by_num.get(r.issue_number)
                if upd is not None:
                    merged.append(
                        replace(
                            upd,
                            last_seen_comment_id=max(r.last_seen_comment_id, upd.last_seen_comment_id),
                            last_seen_state=r.last_seen_state if r.last_seen_state == "closed" else upd.last_seen_state,
                        )
                    )
                else:
                    merged.append(r)
            if updates_by_num:
                self._save_locked(merged)
            unread_cnt = sum(1 for r in merged if r.is_unread)

        return InboxPollResult(
            checked=checked,
            updated=updated,
            not_modified=not_modified,
            unread_count=unread_cnt,
            errors=errors,
        )


__all__ = [
    "ACTIVE_WINDOW_DAYS",
    "DEFAULT_AUTO_POLL_COOLDOWN_SECONDS",
    "DEFAULT_GITHUB_API_BASE",
    "DEFAULT_GITHUB_OWNER",
    "DEFAULT_GITHUB_REPO",
    "InboxPollResult",
    "MAX_STORED_ISSUES",
    "ReportInboxStore",
    "SUBMITTED_ISSUES_FILENAME",
    "SubmittedIssueRecord",
    "TRUSTED_AUTHOR_ASSOCIATIONS",
    "TRUSTED_MAINTAINER_LOGINS",
    "format_owner_reply_plain_text",
    "is_trusted_maintainer_comment",
]
