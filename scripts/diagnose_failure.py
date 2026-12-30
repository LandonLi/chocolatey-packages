#!/usr/bin/env python3
"""Diagnose failed Publish Packages workflow runs and report via GitHub Issues (stdlib only)."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any

USER_AGENT = "chocolatey-packages-diagnoser/1.0"
GITHUB_API_VERSION = "2022-11-28"
ISSUE_LABEL = "ci-failure"

REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]+\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAQ\.[A-Za-z0-9\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(--api-key|-k)\s+\S+", re.IGNORECASE), r"\1 [REDACTED]"),
    (
        re.compile(
            r"((?:api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?)([^\s'\"]{8,})(['\"]?)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]\3",
    ),
    (
        re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
        "[REDACTED_UUID]",
    ),
]


def redact_secrets(text: str) -> str:
    redacted = text
    for pattern, replacement in REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def github_request(
    url: str,
    token: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    accept: str = "application/vnd.github+json",
    timeout: int = 30,
) -> tuple[int, bytes]:
    headers = {
        "Accept": accept,
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def fetch_failed_jobs(repo: str, run_id: str, token: str) -> list[dict[str, Any]]:
    url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"
    status, body = github_request(url, token)
    if status != 200:
        raise RuntimeError(f"Failed to fetch jobs for run {run_id}: HTTP {status}")
    data = json.loads(body.decode("utf-8"))
    jobs = data.get("jobs", [])
    return [j for j in jobs if j.get("conclusion") == "failure"]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_with_clean_redirect(
    url: str, token: str, timeout: int = 60
) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(_NoRedirectHandler)
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            redirect_url = exc.headers.get("Location")
            if not redirect_url:
                return exc.code, b""
            # Fetch pre-signed storage URL without Authorization header.
            dl_req = urllib.request.Request(redirect_url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(dl_req, timeout=timeout) as dl_resp:
                    return dl_resp.status, dl_resp.read()
            except urllib.error.HTTPError as dl_exc:
                return dl_exc.code, dl_exc.read()
        return exc.code, exc.read()


def fetch_job_log_tail(repo: str, job_id: int, token: str, max_lines: int = 120) -> str:
    url = f"https://api.github.com/repos/{repo}/actions/jobs/{job_id}/logs"
    status, body = _fetch_with_clean_redirect(url, token, timeout=60)
    if status != 200:
        return f"(Could not download job logs: HTTP {status})"
    lines = body.decode("utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


def fetch_failure_diag_artifacts(repo: str, run_id: str, token: str) -> dict[str, str]:
    url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"
    status, body = github_request(url, token)
    if status != 200:
        return {}
    data = json.loads(body.decode("utf-8"))
    diag_texts: dict[str, str] = {}
    for artifact in data.get("artifacts", []):
        name = artifact.get("name", "")
        if not name.startswith("failure-diag-") or artifact.get("expired"):
            continue
        dl_url = artifact.get("archive_download_url")
        if not dl_url:
            continue
        dl_status, zip_bytes = _fetch_with_clean_redirect(dl_url, token, timeout=60)
        if dl_status != 200:
            continue
        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                parts: list[str] = []
                for member in zf.namelist():
                    raw = zf.read(member).decode("utf-8", errors="replace")
                    lines = raw.splitlines()[-150:]
                    parts.append(f"### {member}\n" + "\n".join(lines))
                diag_texts[name] = "\n\n".join(parts)
        except zipfile.BadZipFile:
            continue
    return diag_texts


def call_ai_diagnosis(
    summary_context: str,
    *,
    api_key: str,
    api_base: str,
    model: str,
) -> str | None:
    endpoint = f"{api_base.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a CI/CD diagnostics assistant for a Chocolatey package repository. "
                    "Analyze the redacted GitHub Actions failure logs and provide a concise Markdown report "
                    "with two sections: '### Root Cause' and '### Suggested Fix'."
                ),
            },
            {
                "role": "user",
                "content": summary_context[:24000],
            },
        ],
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if not choices:
            return None
        content = choices[0].get("message", {}).get("content", "").strip()
        return content or None
    except Exception as exc:
        print(f"AI diagnosis call failed, falling back to raw summary: {exc}", file=sys.stderr)
        return None


def build_raw_summary(
    repo: str,
    run_id: str,
    failed_jobs: list[dict[str, Any]],
    job_logs: dict[str, str],
    diag_artifacts: dict[str, str],
) -> str:
    run_url = f"https://github.com/{repo}/actions/runs/{run_id}"
    lines = [
        f"## Publish Packages Failure Diagnosis (Run `{run_id}`)",
        "",
        f"- **Workflow Run**: {run_url}",
        f"- **Failed Jobs**: {len(failed_jobs)}",
        "",
    ]
    for job in failed_jobs:
        job_name = job.get("name", "unknown")
        failed_steps = [
            s.get("name", "unknown")
            for s in job.get("steps", [])
            if s.get("conclusion") == "failure"
        ]
        lines.append(f"### Job: `{job_name}`")
        if failed_steps:
            lines.append(f"- **Failed steps**: {', '.join(f'`{s}`' for s in failed_steps)}")
        log_tail = job_logs.get(job_name, "")
        if log_tail:
            lines.extend(["", "<details><summary>Log tail</summary>", "", "```text", log_tail[-4000:], "```", "</details>", ""])

    for name, content in diag_artifacts.items():
        lines.extend(
            [
                f"### Diagnostic Artifact: `{name}`",
                "<details><summary>Chocolatey log tail</summary>",
                "",
                "```text",
                content[-4000:],
                "```",
                "</details>",
                "",
            ]
        )

    return "\n".join(lines)


def upsert_failure_issue(repo: str, token: str, run_id: str, body: str) -> str:
    query = urllib.parse.urlencode({"state": "open", "labels": ISSUE_LABEL, "per_page": 10})
    list_url = f"https://api.github.com/repos/{repo}/issues?{query}"
    status, resp_body = github_request(list_url, token)
    if status != 200:
        raise RuntimeError(f"Failed to list open {ISSUE_LABEL} issues: HTTP {status}")

    issues = [i for i in json.loads(resp_body.decode("utf-8")) if "pull_request" not in i]
    if issues:
        issue_number = issues[0]["number"]
        comment_url = f"https://api.github.com/repos/{repo}/issues/{issue_number}/comments"
        c_status, _ = github_request(comment_url, token, method="POST", payload={"body": body})
        if c_status not in (200, 201):
            raise RuntimeError(f"Failed to comment on issue #{issue_number}: HTTP {c_status}")
        print(f"Commented on existing {ISSUE_LABEL} issue #{issue_number}")
        return issues[0].get("html_url") or f"https://github.com/{repo}/issues/{issue_number}"

    create_url = f"https://api.github.com/repos/{repo}/issues"
    title = f"CI Failure: Publish Packages (run {run_id})"
    c_status, c_body = github_request(
        create_url,
        token,
        method="POST",
        payload={"title": title, "body": body, "labels": [ISSUE_LABEL]},
    )
    if c_status not in (200, 201):
        raise RuntimeError(f"Failed to create issue: HTTP {c_status} {c_body.decode('utf-8', errors='replace')}")
    created = json.loads(c_body.decode("utf-8"))
    number = created.get("number")
    print(f"Created new {ISSUE_LABEL} issue #{number}")
    return created.get("html_url") or f"https://github.com/{repo}/issues/{number}"


def resolve_open_failure_issues(repo: str, token: str, run_id: str) -> list[int]:
    query = urllib.parse.urlencode({"state": "open", "labels": ISSUE_LABEL, "per_page": 50})
    list_url = f"https://api.github.com/repos/{repo}/issues?{query}"
    status, resp_body = github_request(list_url, token)
    if status != 200:
        raise RuntimeError(f"Failed to list open {ISSUE_LABEL} issues: HTTP {status}")

    issues = [i for i in json.loads(resp_body.decode("utf-8")) if "pull_request" not in i]
    if not issues:
        print(f"No open {ISSUE_LABEL} issues to close.")
        return []

    run_url = f"https://github.com/{repo}/actions/runs/{run_id}"
    closed: list[int] = []
    for issue in issues:
        num = issue["number"]
        comment_url = f"https://api.github.com/repos/{repo}/issues/{num}/comments"
        comment_body = f"Resolved: `Publish Packages` run [`{run_id}`]({run_url}) succeeded."
        c_status, _ = github_request(comment_url, token, method="POST", payload={"body": comment_body})
        if c_status not in (200, 201):
            print(f"Warning: failed to comment on issue #{num}: HTTP {c_status}", file=sys.stderr)

        patch_url = f"https://api.github.com/repos/{repo}/issues/{num}"
        p_status, _ = github_request(
            patch_url, token, method="PATCH", payload={"state": "closed", "state_reason": "completed"}
        )
        if p_status == 200:
            print(f"Closed recovered {ISSUE_LABEL} issue #{num}")
            closed.append(num)
        else:
            print(f"Warning: failed to close issue #{num}: HTTP {p_status}", file=sys.stderr)

    if closed:
        try:
            from notify_pushover import send_pushover

            refs = ", ".join(f"#{n}" for n in closed)
            send_pushover(
                title="Chocolatey CI Recovered",
                message=f"Workflow run #{run_id} succeeded. Auto-closed issue(s): {refs}",
                priority=0,
                url=run_url,
                url_title="View Workflow Run",
            )
        except Exception as exc:
            print(f"Pushover recovery notification skipped: {exc}", file=sys.stderr)

    return closed


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose or resolve CI failure issues.")
    parser.add_argument(
        "--resolve",
        action="store_true",
        help="Close open ci-failure issues when the workflow recovers.",
    )
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    run_id = os.environ.get("WORKFLOW_RUN_ID", "").strip()

    if not token or not repo or not run_id:
        print(
            "Missing required environment variables: GITHUB_TOKEN, GITHUB_REPOSITORY, WORKFLOW_RUN_ID",
            file=sys.stderr,
        )
        return 1

    if args.resolve:
        resolve_open_failure_issues(repo, token, run_id)
        return 0

    failed_jobs = fetch_failed_jobs(repo, run_id, token)
    job_logs: dict[str, str] = {}
    for job in failed_jobs:
        job_id = job.get("id")
        job_name = job.get("name", str(job_id))
        if isinstance(job_id, int):
            job_logs[job_name] = redact_secrets(fetch_job_log_tail(repo, job_id, token))

    diag_artifacts = {
        k: redact_secrets(v)
        for k, v in fetch_failure_diag_artifacts(repo, run_id, token).items()
    }

    raw_summary = redact_secrets(
        build_raw_summary(repo, run_id, failed_jobs, job_logs, diag_artifacts)
    )

    ai_api_key = os.environ.get("AI_API_KEY", "").strip()
    ai_api_base = os.environ.get("AI_API_BASE", "").strip() or "https://api.openai.com/v1"
    ai_model = os.environ.get("AI_MODEL", "").strip() or "gpt-4o-mini"

    ai_section: str | None = None
    if ai_api_key:
        ai_section = call_ai_diagnosis(
            raw_summary, api_key=ai_api_key, api_base=ai_api_base, model=ai_model
        )

    if ai_section:
        final_body = f"{raw_summary}\n\n---\n\n## AI Diagnosis\n\n{redact_secrets(ai_section)}\n"
    else:
        final_body = raw_summary

    issue_url = upsert_failure_issue(repo, token, run_id, final_body)

    try:
        from notify_pushover import send_pushover

        failed_names = ", ".join(j.get("name", "unknown") for j in failed_jobs) or "unknown"
        summary_msg = f"Failed job(s): {failed_names}"
        if ai_section:
            first_lines = " ".join(
                line.strip()
                for line in ai_section.splitlines()
                if line.strip() and not line.strip().startswith("#")
            )
            if first_lines:
                summary_msg += f"\n\n{first_lines[:600]}"
        send_pushover(
            title=f"Chocolatey CI Failed (run #{run_id})",
            message=summary_msg,
            priority=1,
            url=issue_url,
            url_title="View Diagnosis Issue",
        )
    except Exception as exc:
        print(f"Pushover notification skipped due to error: {exc}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
