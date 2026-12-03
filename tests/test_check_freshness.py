import unittest
from datetime import datetime, timezone
from pathlib import Path

import check_freshness


class FakeHttp:
    def __init__(self, status, body):
        self.status = status
        self.body = body
        self.calls = []

    def __call__(self, method, url, payload=None, headers=None):
        self.calls.append({"method": method, "url": url, "headers": headers})
        return self.status, self.body


def runs_payload(updated_at):
    return {"workflow_runs": [{"updated_at": updated_at, "conclusion": "success"}]}


NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


class FreshnessTest(unittest.TestCase):
    def test_a_recent_success_is_fresh(self):
        http = FakeHttp(200, runs_payload("2026-12-03T10:30:00Z"))

        status, message = check_freshness.check(
            http=http, repo="owner/repo", workflow="update-index.yml", max_age_hours=3, now=NOW, token="token"
        )

        self.assertEqual(status, 0)
        self.assertIn("1.5h", message)
        self.assertIn("actions/workflows/update-index.yml/runs?status=success", http.calls[0]["url"])
        self.assertEqual(http.calls[0]["headers"]["Authorization"], "Bearer token")
        self.assertNotIn("token", message)

    def test_a_stale_success_fails_so_the_alert_fires(self):
        http = FakeHttp(200, runs_payload("2026-12-03T07:00:00Z"))

        status, message = check_freshness.check(
            http=http, repo="owner/repo", workflow="update-index.yml", max_age_hours=3, now=NOW, token="token"
        )

        self.assertEqual(status, 1)
        self.assertIn("5.0h", message)
        self.assertIn("3h", message)

    def test_no_successful_run_at_all_fails(self):
        http = FakeHttp(200, {"workflow_runs": []})

        status, message = check_freshness.check(
            http=http, repo="owner/repo", workflow="update-index.yml", max_age_hours=3, now=NOW, token="token"
        )

        self.assertEqual(status, 1)
        self.assertIn("no successful run", message)

    def test_an_api_error_fails_closed(self):
        http = FakeHttp(500, None)

        status, message = check_freshness.check(
            http=http, repo="owner/repo", workflow="update-index.yml", max_age_hours=3, now=NOW, token="token"
        )

        self.assertEqual(status, 1)
        self.assertIn("500", message)

    def test_the_cli_returns_the_check_exit_code(self):
        stale = FakeHttp(200, runs_payload("2026-12-03T07:00:00Z"))

        status = check_freshness.main(
            ["--repo", "owner/repo", "--workflow", "update-index.yml", "--max-age-hours", "3"],
            http=stale,
            now=NOW,
            token="token",
        )

        self.assertEqual(status, 1)


class WatchdogWorkflowTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_the_watchdog_runs_hourly_and_fails_on_a_stale_publisher(self):
        workflow = (self.ROOT / ".github/workflows/cron-watchdog.yml").read_text(encoding="utf-8")

        self.assertIn("cron: '0 * * * *'", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("check_freshness.py", workflow)
        self.assertIn("--max-age-hours 3", workflow)

    def test_the_monitor_is_not_a_publisher(self):
        adr = (self.ROOT / "docs/adr/0016-cron-freshness-watchdog.md").read_text(encoding="utf-8")

        self.assertIn("does not publish", adr.lower())
        self.assertIn("single publisher", adr.lower())


if __name__ == "__main__":
    unittest.main()
