import unittest
from pathlib import Path


class PrAgentWorkflowTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_dispatch_input_is_passed_through_environment_not_run_script_interpolation(self):
        workflow = (self.ROOT / ".github/workflows/pr-agent-review.yml").read_text(encoding="utf-8")
        run = workflow.split("        run: |", 1)[1]

        self.assertIn("PR_NUMBER: ${{ inputs.pr_number || github.event.pull_request.number }}", workflow)
        self.assertNotIn("|| 39", workflow)
        self.assertNotIn("${{ inputs.pr_number", run)
        self.assertIn('[[ "$PR_NUMBER" =~ ^[0-9]+$ ]]', run)
        self.assertIn('"$PR_NUMBER"', run)
        self.assertNotIn("CONFIG__ENABLE_AUTO_APPROVAL=true", workflow)

    def test_self_hosted_job_excludes_fork_pull_requests(self):
        workflow = (self.ROOT / ".github/workflows/pr-agent-review.yml").read_text(encoding="utf-8")

        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", workflow)

    def test_reviews_for_the_same_pull_request_are_serialized(self):
        workflow = (self.ROOT / ".github/workflows/pr-agent-review.yml").read_text(encoding="utf-8")

        self.assertIn("group: pr-agent-${{ github.event.pull_request.number || inputs.pr_number || github.run_id }}", workflow)
        self.assertIn("cancel-in-progress: true", workflow)


if __name__ == "__main__":
    unittest.main()
