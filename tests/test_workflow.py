from pathlib import Path
import tempfile
import unittest

from harness.protocol import read_json, validate_report, validate_task, write_json
from harness.runner import create_task, run_task


def specification(project="sample"):
    return {"project": project, "kind": "project", "goal": "Inspect sample",
            "scope": ["sample"], "authorization": {"mode": "inspect", "operations": []},
            "must": [], "suggestions": [], "acceptance": [{"id": "A1", "requirement": "Verify content"}],
            "max_rounds": 2, "timeout_seconds": 60}


def worker():
    return {"status": "ready", "summary": "Checked sample", "evidence": ["Read sample.txt"],
            "changes": [], "remaining": []}


def reviewer(status="passed"):
    return {"status": status, "summary": "Independently checked sample", "evidence": ["Read actual sample.txt"],
            "remaining": [], "findings": [] if status == "passed" else ["Empty input returns wrong result"],
            "edge_cases": ["Checked empty input"],
            "checks": [{"id": "A1", "passed": status == "passed", "evidence": "Observed actual output"}]}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.add_project("sample", "Sample context")
        (self.root / "harness" / "roles").mkdir(parents=True)
        for role in ("worker", "reviewer", "adjuster"):
            (self.root / "harness" / "roles" / f"{role}.md").write_text(role, encoding="utf-8")

    def add_project(self, name, context, root=None):
        directory = self.root / "projects" / name
        directory.mkdir(parents=True)
        (self.root / (name + "-code")).mkdir()
        (directory / "PROJECT.md").write_text(context, encoding="utf-8")
        write_json(directory / "project.json", {"root": root or name + "-code", "context_files": ["PROJECT.md"]})

    def run_reports(self, reports, spec=None):
        self.calls = []
        pending = iter(reports)
        def provider(role, prompt, directory, project, task):
            self.calls.append((role, prompt, project))
            report = next(pending)
            if isinstance(report, BaseException):
                raise report
            return report
        directory = create_task(self.root, spec or specification())
        result = run_task(self.root, directory, provider)
        return result, directory

    def test_success_needs_independent_reviewer(self):
        state, directory = self.run_reports([worker(), reviewer()])
        self.assertEqual(state["status"], "verified")
        self.assertEqual([x[0] for x in self.calls], ["worker", "reviewer"])
        self.assertEqual(len(read_json(directory / "handoff.json")["reports"]), 2)
        self.assertFalse((self.root / "tasks" / "execution.lock").exists())

    def test_feedback_reaches_worker_without_changing_contract(self):
        spec = specification()
        state, directory = self.run_reports([worker(), reviewer("changes_requested"), worker(), reviewer()], spec)
        self.assertEqual(state["status"], "verified")
        self.assertIn("Empty input returns wrong result", self.calls[2][1])
        self.assertEqual(read_json(directory / "task.json"), spec)

    def test_retry_limit_returns_to_entry(self):
        state, _ = self.run_reports([worker(), reviewer("changes_requested")] * 2)
        self.assertEqual(state["status"], "needs_entry")
        self.assertEqual(len(self.calls), 4)

    def test_blocked_worker_does_not_start_review(self):
        report = worker()
        report.update(status="blocked", remaining=["Need device"])
        state, _ = self.run_reports([report])
        self.assertEqual(state["status"], "needs_entry")
        self.assertEqual(len(self.calls), 1)

    def test_blocked_review_does_not_start_repair(self):
        state, _ = self.run_reports([worker(), reviewer("blocked")])
        self.assertEqual(state["status"], "needs_entry")
        self.assertEqual(len(self.calls), 2)

    def test_failure_retains_stage_without_guessing_cause(self):
        state, directory = self.run_reports([RuntimeError("CLI failure")])
        self.assertEqual(state["status"], "error")
        self.assertIn("unknown", state["attribution"])
        self.assertEqual(state["role"], "worker")
        self.assertTrue((directory / "handoff.json").exists())

    def test_interrupt_is_not_success(self):
        state, _ = self.run_reports([KeyboardInterrupt()])
        self.assertEqual(state["status"], "interrupted")

    def test_missing_criterion_or_false_pass_is_rejected(self):
        for change in ({"checks": []}, {"findings": ["Unfixed"]}, {"remaining": ["Not tested"]},
                       {"evidence": []}, {"edge_cases": []},
                       {"checks": [{"id": "A1", "passed": False, "evidence": "Failed"}]}):
            with self.subTest(change=change):
                report = reviewer()
                report.update(change)
                with self.assertRaises(ValueError):
                    validate_report(report, specification(), True)

    def test_invalid_review_cannot_complete_task(self):
        report = reviewer()
        report["checks"] = []
        state, _ = self.run_reports([worker(), report])
        self.assertEqual(state["status"], "error")

    def test_executed_task_is_not_replayed(self):
        _, directory = self.run_reports([worker(), reviewer()])
        with self.assertRaisesRegex(ValueError, "already started"):
            run_task(self.root, directory, lambda *args: self.fail("Unexpected execution"))

    def test_existing_lock_is_not_stolen(self):
        directory = create_task(self.root, specification())
        lock = self.root / "tasks" / "execution.lock"
        lock.write_text("other task", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            run_task(self.root, directory, lambda *args: self.fail("Unexpected execution"))
        self.assertEqual(lock.read_text(), "other task")

    def test_project_context_is_snapshotted(self):
        directory = create_task(self.root, specification())
        (self.root / "projects" / "sample" / "PROJECT.md").write_text("Changed later", encoding="utf-8")
        self.assertEqual(read_json(directory / "project.json")["contexts"][0]["content"], "Sample context")

    def test_harness_routes_to_adjuster_then_reviewer(self):
        self.add_project("harness", "Harness context", ".")
        spec = specification("harness")
        with self.assertRaises(ValueError):
            create_task(self.root, spec)
        spec["kind"] = "harness"
        state, _ = self.run_reports([worker(), reviewer()], spec)
        self.assertEqual(state["status"], "verified")
        self.assertEqual([x[0] for x in self.calls], ["adjuster", "reviewer"])

    def test_second_project_context_is_isolated(self):
        self.add_project("other", "Other project only")
        self.run_reports([worker(), reviewer()], specification("other"))
        self.assertIn("Other project only", self.calls[0][1])
        self.assertNotIn("Sample context", self.calls[0][1])
        self.assertEqual(Path(self.calls[0][2]["root"]), self.root / "other-code")

    def test_invalid_task_rejected(self):
        for change in ({"max_rounds": True}, {"max_rounds": 0}, {"acceptance": []},
                       {"authorization": {"mode": "unsafe", "operations": []}}):
            spec = specification()
            spec.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_task(spec)


if __name__ == "__main__":
    unittest.main()
