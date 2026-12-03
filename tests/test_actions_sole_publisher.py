import unittest
from pathlib import Path


class ActionsSolePublisherTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def read(self, relative):
        return (self.ROOT / relative).read_text(encoding="utf-8")

    def test_workflow_is_the_only_scheduled_publisher(self):
        workflow = self.read(".github/workflows/update-index.yml")
        self.assertIn("cron: '0 * * * *'", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("Seed publication state", workflow)
        self.assertIn("publication_state.py", workflow)
        self.assertIn("APT_STATE_PATH: /tmp/apt-cron-state/notices.json", workflow)
        self.assertIn(
            "git add -A -- reports public",
            workflow,
        )
        self.assertNotIn("publication-state.json", workflow)

    def test_archive_backfill_is_manual_default_report_only_and_confirmation_gated(self):
        workflow = self.read(".github/workflows/update-index.yml")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("default: true", workflow)
        self.assertIn("confirm_destination_cleared", workflow)
        self.assertIn("PUBLISH_ARCHIVE_TO_DESTINATION", workflow)
        self.assertIn("--backfill", workflow)
        self.assertIn("public/telegram-index.json", workflow)
        self.assertIn("DRY_RUN: ${{ inputs.dry_run }}", workflow)
        self.assertIn("&& !inputs.dry_run", workflow)
        self.assertIn('mkdir -p "$(dirname "$state_path")" "$RUNNER_TEMP/apt-cron-report"', workflow)
        self.assertNotIn(
            "APT_TEST_TELEGRAM_BOT_TOKEN: ${{ secrets.APT_TEST_TELEGRAM_BOT_TOKEN }}",
            workflow,
        )

    def test_dry_run_seeds_a_scratch_state_and_leaves_delivery_state_untouched(self):
        workflow = self.read(".github/workflows/update-index.yml")
        self.assertIn('state_path="$RUNNER_TEMP/apt-cron-dry-run/notices.json"', workflow)
        self.assertIn('echo "APT_STATE_PATH=$state_path" >> "$GITHUB_ENV"', workflow)
        self.assertIn('--state "$state_path"', workflow)

    def test_telegram_index_triggers_pages_deployment(self):
        workflow = self.read(".github/workflows/pages.yml")
        self.assertIn("public/telegram-index.json", workflow)
        self.assertIn("path: public", workflow)

    def test_no_runtime_state_is_committed(self):
        self.assertFalse((self.ROOT / "publication-state.json").exists())
        adr = self.read("docs/adr/0015-actions-sole-publisher.md").lower()
        self.assertIn("runtime notice state is", adr)
        self.assertIn("never committed", adr)

    def test_docs_do_not_claim_host_cron_is_active(self):
        for relative in ("README.md", "docs/operations/operator-handoff.md", "docs/ci-cd.md"):
            text = self.read(relative).lower()
            self.assertNotIn("the cron job points", text)
            self.assertNotIn("the host cron keeps", text)
            self.assertNotIn("activate the hourly cron entry", text)

    def test_adr_records_the_sole_publisher_decision(self):
        adr = self.read("docs/adr/0015-actions-sole-publisher.md")
        for needle in (
            "GitHub Actions is the only scheduler and the only publisher",
            "ephemeral notice state and durable delivery index",
            "runtime notice state is",
            "No host-local publication job may",
            "public/telegram-index.json",
            "PUBLISH_ARCHIVE_TO_DESTINATION",
        ):
            self.assertIn(needle.lower(), adr.lower())


if __name__ == "__main__":
    unittest.main()
