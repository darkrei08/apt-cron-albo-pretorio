import os
import shutil
import subprocess
import tempfile
import textwrap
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

    def test_live_runs_resync_the_publisher_branch_before_seeding(self):
        workflow = self.read(".github/workflows/update-index.yml")
        sync = workflow.split("name: Sync the publisher branch before publishing", 1)[1]
        sync = sync.split("- name:", 1)[0]
        self.assertIn("if: ${{ github.event_name == 'schedule' || !inputs.dry_run }}", sync)
        self.assertIn('git fetch --no-tags --depth=1 origin "$GITHUB_REF_NAME"', sync)
        self.assertIn("git reset --hard FETCH_HEAD", sync)
        self.assertLess(
            workflow.index("Sync the publisher branch before publishing"),
            workflow.index("Seed publication state"),
        )

    def test_archive_report_lists_pending_document_uploads(self):
        workflow = self.read(".github/workflows/update-index.yml")
        self.assertIn("- Pending document uploads:", workflow)

    def test_dry_run_uploads_a_downloadable_archive_report(self):
        workflow = self.read(".github/workflows/update-index.yml")
        self.assertIn("archive-report.md", workflow)
        self.assertIn("stats.json", workflow)
        self.assertIn("actions/upload-artifact@v4", workflow)
        self.assertIn("name: archive-backfill-report-${{ github.run_id }}", workflow)
        self.assertIn("inputs.dry_run", workflow)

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


class PublisherBranchSyncTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.test", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def step_script(self):
        workflow = (self.ROOT / ".github/workflows/update-index.yml").read_text(
            encoding="utf-8"
        )
        step = workflow.split("name: Sync the publisher branch before publishing", 1)[1]
        return textwrap.dedent(step.split("- name:", 1)[0].split("run: |", 1)[1])

    @unittest.skipUnless(shutil.which("bash") and shutil.which("git"), "needs bash and git")
    def test_queued_run_from_the_same_commit_seeds_from_the_fresh_ledger(self):
        latest = '{"version": 1, "notices": {"791962": []}}\n'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            origin = root / "origin.git"
            self.git(root, "init", "--quiet", "--bare", str(origin))
            seed = root / "seed"
            self.git(root, "clone", "--quiet", str(origin), str(seed))
            ledger = seed / "public" / "telegram-index.json"
            ledger.parent.mkdir()
            ledger.write_text('{"version": 1, "notices": {}}\n', encoding="utf-8")
            self.git(seed, "add", "-A")
            self.git(seed, "commit", "--quiet", "-m", "seed")
            self.git(seed, "branch", "-M", "dev")
            self.git(seed, "push", "--quiet", "-u", "origin", "dev")
            self.git(origin, "symbolic-ref", "HEAD", "refs/heads/dev")
            triggering = self.git(seed, "rev-parse", "HEAD").strip()

            # Two runs are queued on the same commit before either takes the concurrency slot.
            # They clone shallow like actions/checkout, so the resync must work against a shallow tip.
            runners = []
            for name in ("run-a", "run-b"):
                runner = root / name
                self.git(root, "clone", "--quiet", "--depth=1", origin.as_uri(), str(runner))
                self.git(runner, "checkout", "--quiet", "-B", "dev", triggering)
                runners.append(runner)
            self.assertEqual(
                self.git(runners[1], "rev-parse", "--is-shallow-repository").strip(), "true"
            )

            # Run A finishes first and commits its delivery progress.
            ledger.write_text(latest, encoding="utf-8")
            self.git(seed, "commit", "--quiet", "-am", "delivery")
            self.git(seed, "push", "--quiet")
            tip = self.git(seed, "rev-parse", "HEAD").strip()

            # Run B only now acquires the slot and must seed from that progress.
            subprocess.run(
                ["bash", "-e", "-c", self.step_script()],
                cwd=runners[1],
                env=dict(os.environ, GITHUB_REF_NAME="dev"),
                check=True,
                capture_output=True,
                text=True,
            )
            seeded = (runners[1] / "public" / "telegram-index.json").read_text(encoding="utf-8")
            head = self.git(runners[1], "rev-parse", "HEAD").strip()

            # The workflow commits and pushes on top of that tip from the same shallow clone.
            report = runners[1] / "reports" / "latest.md"
            report.parent.mkdir()
            report.write_text("run b\n", encoding="utf-8")
            self.git(runners[1], "add", "-A")
            self.git(runners[1], "commit", "--quiet", "-m", "chore(reports): run b")
            self.git(runners[1], "push", "--quiet", "origin", "dev")
            self.git(seed, "fetch", "--quiet", "origin")
            pushed = self.git(seed, "rev-parse", "origin/dev").strip()
            pushed_report = self.git(seed, "show", "origin/dev:reports/latest.md").strip()

        self.assertEqual(seeded, latest)
        self.assertEqual(head, tip)
        self.assertEqual(pushed_report, "run b")
        self.assertNotEqual(pushed, tip)


if __name__ == "__main__":
    unittest.main()
