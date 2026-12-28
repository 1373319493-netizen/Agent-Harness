from pathlib import Path
import tempfile
import unittest

from harness.delivery import apply_delivery, git, inventory, source_state
from harness.protocol import read_json, write_json
from harness.runner import create_task, run_task
from test_workflow import specification, worker, reviewer


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve() / "workspace"
        self.workspace.mkdir()
        self.source = Path(self.temp.name).resolve() / "source"
        self.source.mkdir()
        git(self.source, "init", "-b", "main")
        (self.source / "code.txt").write_text("old\n", encoding="utf-8")
        (self.source / "remove.txt").write_text("old deletion\n", encoding="utf-8")
        (self.source / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
        git(self.source, "add", "-A")
        git(self.source, "commit", "-m", "Initial")
        # Staged and unstaged work, an untracked file and a staged deletion.
        (self.source / "code.txt").write_text("staged\n", encoding="utf-8")
        git(self.source, "add", "code.txt")
        (self.source / "code.txt").write_text("latest source\n", encoding="utf-8")
        git(self.source, "rm", "remove.txt")
        (self.source / "new.txt").write_text("untracked source\n", encoding="utf-8")
        (self.source / "ignored.log").write_text("local output\n", encoding="utf-8")
        config = self.workspace / "projects" / "sample"
        config.mkdir(parents=True)
        (config / "PROJECT.md").write_text("sample", encoding="utf-8")
        write_json(config / "project.json", {"root": str(self.source), "context_files": ["PROJECT.md"]})
        roles = self.workspace / "harness" / "roles"
        roles.mkdir(parents=True)
        for role in ("worker", "reviewer", "adjuster"):
            (roles / (role + ".md")).write_text(role, encoding="utf-8")
        self.before = source_state(self.source)

    def execute(self, verdict="passed"):
        spec = specification()
        spec["authorization"]["mode"] = "modify"
        spec["max_rounds"] = 1
        directory = create_task(self.workspace, spec)
        self.calls = []

        def provider(role, prompt, stage, project, task):
            tree = Path(project["root"])
            self.calls.append(role)
            self.assertNotEqual(tree, self.source)
            self.assertEqual(source_state(self.source), self.before)
            if role == "worker":
                self.assertEqual((tree / "code.txt").read_text(), "latest source\n")
                self.assertEqual((tree / "new.txt").read_text(), "untracked source\n")
                self.assertFalse((tree / "remove.txt").exists())
                self.assertFalse((tree / "ignored.log").exists())
                (tree / "code.txt").write_text("reviewed result\n", encoding="utf-8")
                (tree / "added.txt").write_text("candidate addition\n", encoding="utf-8")
                (tree / "new.txt").unlink()
                return worker()
            self.assertEqual((tree / "code.txt").read_text(), "reviewed result\n")
            return reviewer(verdict)

        state = run_task(self.workspace, directory, provider)
        self.assertEqual(source_state(self.source), self.before)
        return directory, state

    def receipt(self, directory):
        record = read_json(directory / "delivery.json")
        return {"task_id": directory.name, "candidate_sha256": record["candidate_sha256"],
                "user_message": "TEST FIXTURE ONLY: approve this isolated test delivery"}

    def test_dirty_source_is_copied_without_touching_source_or_index(self):
        directory, state = self.execute()
        self.assertEqual(state["status"], "awaiting_approval")
        self.assertEqual(self.calls, ["worker", "reviewer"])
        self.assertEqual(read_json(directory / "delivery.json")["changed_files"],
                         ["added.txt", "code.txt", "new.txt"])
        self.assertFalse((self.source / "added.txt").exists())

    def test_no_approval_never_writes_source(self):
        directory, _ = self.execute()
        with self.assertRaisesRegex(ValueError, "approval receipt"):
            apply_delivery(self.workspace, directory, {})
        self.assertEqual(source_state(self.source), self.before)

    def test_approval_is_bound_to_exact_task_and_patch(self):
        directory, _ = self.execute()
        for field in ("task_id", "candidate_sha256", "user_message"):
            approval = self.receipt(directory)
            approval[field] = "" if field == "user_message" else "wrong"
            with self.subTest(field=field), self.assertRaises(ValueError):
                apply_delivery(self.workspace, directory, approval)
        self.assertEqual(source_state(self.source), self.before)

    def test_approved_patch_preserves_source_branch_index_and_ignored_files(self):
        directory, _ = self.execute()
        result = apply_delivery(self.workspace, directory, self.receipt(directory))
        self.assertEqual(result["status"], "applied")
        after = source_state(self.source)
        for key in ("head", "branch", "index_sha256"):
            self.assertEqual(after[key], self.before[key])
        self.assertEqual((self.source / "code.txt").read_text(), "reviewed result\n")
        self.assertFalse((self.source / "new.txt").exists())
        self.assertEqual((self.source / "ignored.log").read_text(), "local output\n")
        with self.assertRaises(ValueError):
            apply_delivery(self.workspace, directory, self.receipt(directory))

    def test_source_drift_requires_new_delivery(self):
        directory, _ = self.execute()
        (self.source / "code.txt").write_text("new user edit\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Source files, index or branch changed"):
            apply_delivery(self.workspace, directory, self.receipt(directory))
        self.assertEqual((self.source / "code.txt").read_text(), "new user edit\n")

    def test_index_only_drift_rejected(self):
        directory, _ = self.execute()
        git(self.source, "add", "code.txt")
        with self.assertRaisesRegex(ValueError, "Source files, index or branch changed"):
            apply_delivery(self.workspace, directory, self.receipt(directory))

    def test_tampered_patch_or_candidate_rejected(self):
        directory, _ = self.execute()
        patch = directory / "candidate.patch"
        original = patch.read_bytes()
        patch.write_bytes(original + b"tamper")
        with self.assertRaisesRegex(ValueError, "patch changed"):
            apply_delivery(self.workspace, directory, self.receipt(directory))
        patch.write_bytes(original)
        tree = Path(read_json(directory / "delivery.json")["worktree"])
        (tree / "code.txt").write_text("unreviewed\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "candidate changed"):
            apply_delivery(self.workspace, directory, self.receipt(directory))
        self.assertEqual(source_state(self.source), self.before)

    def test_failed_review_cannot_be_applied(self):
        directory, state = self.execute("changes_requested")
        self.assertEqual(state["status"], "needs_entry")
        with self.assertRaisesRegex(ValueError, "no reviewed delivery"):
            apply_delivery(self.workspace, directory, self.receipt(directory))

    def test_non_git_modification_stops_before_agent(self):
        other = self.workspace / "plain"
        other.mkdir()
        write_json(self.workspace / "projects/sample/project.json",
                   {"root": str(other), "context_files": ["PROJECT.md"]})
        spec = specification()
        spec["authorization"]["mode"] = "modify"
        directory = create_task(self.workspace, spec)
        state = run_task(self.workspace, directory, lambda *args: self.fail("Must not call agent"))
        self.assertEqual(state["status"], "error")

    def test_mixed_line_endings_are_preserved_exactly(self):
        (self.source / "lf.txt").write_bytes(b"LF only\n")
        (self.source / "crlf.txt").write_bytes(b"CRLF\r\n")
        self.before = source_state(self.source)
        directory, state = self.execute()
        self.assertEqual(state["status"], "awaiting_approval")
        tree = Path(read_json(directory / "delivery.json")["worktree"])
        self.assertEqual((tree / "lf.txt").read_bytes(), b"LF only\n")
        self.assertEqual((tree / "crlf.txt").read_bytes(), b"CRLF\r\n")


if __name__ == "__main__":
    unittest.main()
