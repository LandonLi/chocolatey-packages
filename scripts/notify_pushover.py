#!/usr/bin/env python3
"""Send Pushover notifications when PUSHOVER_APP_TOKEN and PUSHOVER_USER_KEY are set (stdlib only)."""

from __future__ import annotations

import argparse
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"


def send_pushover(
    title: str,
    message: str,
    *,
    priority: int = 0,
    url: str = "",
    url_title: str = "",
    token: str | None = None,
    user: str | None = None,
    timeout: int = 15,
) -> bool:
    app_token = (token if token is not None else os.environ.get("PUSHOVER_APP_TOKEN", "")).strip()
    user_key = (user if user is not None else os.environ.get("PUSHOVER_USER_KEY", "")).strip()
    if not app_token or not user_key:
        print("Pushover secrets not configured; skipping notification.")
        return False

    payload: dict[str, str] = {
        "token": app_token,
        "user": user_key,
        "title": title[:250],
        "message": message[:1024],
        "priority": str(priority),
    }
    if url:
        payload["url"] = url[:512]
    if url_title:
        payload["url_title"] = url_title[:100]

    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        PUSHOVER_API_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                print(f"Pushover notification sent (priority={priority}).")
                return True
            print(f"Pushover returned HTTP {resp.status}", file=sys.stderr)
            return False
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"Pushover HTTP error {exc.code}: {body}", file=sys.stderr)
        return False
    except Exception as exc:
        print(f"Pushover send failed: {exc}", file=sys.stderr)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a Pushover notification.")
    parser.add_argument("--title", required=True)
    parser.add_argument("--message", required=True)
    parser.add_argument("--priority", type=int, default=0)
    parser.add_argument("--url", default="")
    parser.add_argument("--url-title", default="")
    args = parser.parse_args()

    send_pushover(
        title=args.title,
        message=args.message,
        priority=args.priority,
        url=args.url,
        url_title=args.url_title,
    )
    # Notifications are best-effort and must not fail the main publish/diagnose job.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
