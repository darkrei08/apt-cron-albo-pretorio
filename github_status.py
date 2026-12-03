#!/usr/bin/env python3
"""Report the hourly publication run through the GitHub REST API."""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import hourly_report

API_ROOT = "https://api.github.com"
STATUS_LABEL = "ops-status"
STATUS_ISSUE_TITLE = "Stato pubblicazione oraria"
HTTP_TIMEOUT = 20
USER_AGENT = "apt-cron-albo-pretorio"


def build_message(stats, run_url="", timestamp=""):
    report = hourly_report.build_stats_report(stats, timestamp=timestamp or None)
    if report["counts"]["dry_run"]:
        count = report["counts"]["published"]
        message = f"Dry run: {count} act(s) eligible for publication; not sent."
    else:
        message = report["message"]
    lines = [message]
    if run_url:
        lines.append(f"Run: {run_url}")
    if timestamp:
        lines.append(f"Checked: {timestamp}")
    return "\n\n".join(lines)


def _urllib_http(method, url, payload=None, headers=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, headers=headers or {}, method=method)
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
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }


def notify(http=_urllib_http, repo="", token="", body=""):
    """Comment on the open status issue, creating it once when it is missing."""
    if not token or not repo:
        return {"action": "skipped"}
    headers = _headers(token)
    status, issues = http(
        "GET", f"{API_ROOT}/repos/{repo}/issues?labels={STATUS_LABEL}&state=open&per_page=1", None, headers
    )
    if status >= 400 or issues is None:
        return {"action": "failed", "detail": f"issue lookup answered {status}"}
    if issues:
        number = issues[0]["number"]
        status, _ = http(
            "POST", f"{API_ROOT}/repos/{repo}/issues/{number}/comments", {"body": body}, headers
        )
        if status >= 400:
            return {"action": "failed", "detail": f"comment answered {status}"}
        return {"action": "comment", "issue": number}
    status, created = http(
        "POST",
        f"{API_ROOT}/repos/{repo}/issues",
        {"title": STATUS_ISSUE_TITLE, "body": body, "labels": [STATUS_LABEL]},
        headers,
    )
    if status >= 400 or not created:
        return {"action": "failed", "detail": f"issue creation answered {status}"}
    return {"action": "create", "issue": created.get("number")}


def _load_stats(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None, http=_urllib_http):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stats", default="", help="apt_cron.py stats JSON from this run")
    parser.add_argument("--run-url", default="", help="GitHub Actions run URL")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--timestamp", default="")
    args = parser.parse_args(argv)

    try:
        stats = _load_stats(args.stats)
    except (OSError, ValueError) as error:
        # A run can fail before apt_cron.py writes stats; the failure still deserves a record.
        stats = {"published": 0, "attachment_errors": 1}
        message = f"Run ended before producing stats: {error}"
    else:
        message = ""
    body = message or build_message(stats, run_url=args.run_url, timestamp=args.timestamp)
    result = notify(http=http, repo=args.repo, token=os.environ.get("GITHUB_TOKEN", ""), body=body)
    print(json.dumps(result))
    if result["action"] == "failed":
        print(f"::warning::status comment failed: {result['detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
