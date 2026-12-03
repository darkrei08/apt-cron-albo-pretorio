#!/usr/bin/env python3
"""Fail when the hourly publisher has not completed successfully for too long."""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API_ROOT = "https://api.github.com"
HTTP_TIMEOUT = 20
USER_AGENT = "apt-cron-albo-pretorio"


def _urllib_http(method, url, payload=None, headers=None):
    request = Request(url, data=None, headers=headers or {}, method=method)
    try:
        with urlopen(request, timeout=HTTP_TIMEOUT) as response:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body) if body else None
    except HTTPError as error:
        return error.code, None


def _headers(token):
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
    }


def _hours(value):
    return f"{value:.1f}h"


def check(http=_urllib_http, repo="", workflow="update-index.yml", max_age_hours=3, now=None, token=""):
    """Return (exit_code, message). A stale or unreadable publisher fails closed."""
    now = now or datetime.now(timezone.utc)
    url = f"{API_ROOT}/repos/{repo}/actions/workflows/{workflow}/runs?status=success&per_page=1"
    status, payload = http("GET", url, None, _headers(token))
    if status != 200 or payload is None:
        return 1, f"cannot read the publisher runs: GitHub answered {status}"
    runs = payload.get("workflow_runs") or []
    if not runs:
        return 1, f"no successful run of {workflow} is recorded"
    stamp = runs[0].get("updated_at") or runs[0].get("created_at")
    try:
        last = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 1, f"cannot read the last successful run timestamp: {stamp!r}"
    age = (now - last).total_seconds() / 3600
    if age > max_age_hours:
        return 1, f"last successful {workflow} run is {_hours(age)} old, above the {max_age_hours}h bound"
    return 0, f"last successful {workflow} run is {_hours(age)} old, within the {max_age_hours}h bound"


def main(argv=None, http=_urllib_http, now=None, token=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--workflow", default="update-index.yml")
    parser.add_argument("--max-age-hours", type=float, default=3)
    args = parser.parse_args(argv)
    status, message = check(
        http=http,
        repo=args.repo,
        workflow=args.workflow,
        max_age_hours=args.max_age_hours,
        now=now,
        token=os.environ.get("GITHUB_TOKEN", "") if token is None else token,
    )
    print(message)
    return status


if __name__ == "__main__":
    sys.exit(main())
