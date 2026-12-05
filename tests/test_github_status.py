import json
import unittest
from pathlib import Path

import github_status


def stats(published=1, notices=20, attachment_errors=0, document_errors=0):
    return {
        "published": published,
        "notices": notices,
        "attachment_errors": attachment_errors,
        "document_errors": document_errors,
    }


class FakeHttp:
    """Records requests and replays canned responses in order."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, payload=None, headers=None):
        self.calls.append({"method": method, "url": url, "payload": payload, "headers": headers})
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        status, body = self.responses.pop(0)
        return status, body


class StatusMessageTest(unittest.TestCase):
    def test_records_published_acts(self):
        message = github_status.build_message(stats(published=2), run_url="https://run.test/1", timestamp="2026-12-03T10:58:00Z")

        self.assertIn("Acts to publish: 2", message)
        self.assertIn("https://run.test/1", message)
        self.assertIn("2026-12-03T10:58:00Z", message)

    def test_records_an_empty_run(self):
        message = github_status.build_message(stats(published=0), timestamp="2026-12-03T11:58:00Z")

        self.assertIn("No new or changed acts to publish", message)

    def test_records_errors_instead_of_a_quiet_run(self):
        message = github_status.build_message(stats(published=0, document_errors=3), timestamp="2026-12-03T11:58:00Z")

        self.assertIn("3 notice(s) had errors", message)

    def test_dry_run_says_that_candidate_acts_were_not_sent(self):
        message = github_status.build_message({**stats(published=2), "dry_run": True})

        self.assertIn("Dry run", message)
        self.assertIn("2", message)
        self.assertIn("not sent", message)


class NotifyTest(unittest.TestCase):
    def test_comments_on_the_existing_status_issue(self):
        http = FakeHttp([
            (200, [{"number": 42, "title": "Stato pubblicazione oraria"}]),
            (201, {"id": 1}),
        ])

        result = github_status.notify(http=http, repo="owner/repo", token="t", body="hello")

        self.assertEqual(result, {"action": "comment", "issue": 42})
        self.assertEqual(http.calls[0]["method"], "GET")
        self.assertIn("/repos/owner/repo/issues?labels=ops-status&state=open", http.calls[0]["url"])
        self.assertEqual(http.calls[1]["method"], "POST")
        self.assertIn("/repos/owner/repo/issues/42/comments", http.calls[1]["url"])
        self.assertEqual(http.calls[1]["payload"], {"body": "hello"})
        self.assertEqual(http.calls[1]["headers"]["Authorization"], "Bearer t")

    def test_creates_the_status_issue_on_first_use(self):
        http = FakeHttp([
            (200, []),
            (201, {"number": 7}),
        ])

        result = github_status.notify(http=http, repo="owner/repo", token="t", body="hello")

        self.assertEqual(result, {"action": "create", "issue": 7})
        self.assertIn("/repos/owner/repo/issues", http.calls[1]["url"])
        self.assertEqual(http.calls[1]["payload"]["labels"], ["ops-status"])

    def test_a_missing_token_skips_without_a_request(self):
        http = FakeHttp([])

        result = github_status.notify(http=http, repo="owner/repo", token="", body="hello")

        self.assertEqual(result, {"action": "skipped"})
        self.assertEqual(http.calls, [])

    def test_a_transport_failure_is_reported_and_does_not_raise(self):
        http = FakeHttp([(500, {"message": "boom"})])

        result = github_status.notify(http=http, repo="owner/repo", token="t", body="hello")

        self.assertEqual(result["action"], "failed")
        self.assertIn("500", result["detail"])

    def test_the_cli_reads_stats_and_reports_a_warning_on_failure(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stats.json"
            path.write_text(json.dumps(stats(published=1)), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = github_status.main(
                    ["--stats", str(path), "--repo", "", "--timestamp", "2026-12-03T10:58:00Z"]
                )

        self.assertEqual(status, 0)
        self.assertIn("skipped", output.getvalue())


class WorkflowWiringTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_the_publisher_comments_the_run_status(self):
        workflow = (self.ROOT / ".github/workflows/update-index.yml").read_text(encoding="utf-8")

        self.assertIn("issues: write", workflow)
        self.assertIn("github_status.py", workflow)
        self.assertIn("if: always()", workflow)
        self.assertIn("stats.json", workflow)


if __name__ == "__main__":
    unittest.main()
