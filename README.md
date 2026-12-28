# Agent Harness

A Python CLI for giving a coding agent a specific task, checking the result in a separate review step, and keeping the source checkout unchanged until a patch is approved. This is the original isolated-delivery baseline. It includes the workflow, Git delivery logic, the Codex CLI adapter, role instructions, and offline regression tests. Local project settings and actual task records are excluded.

## Test the workflow locally

Use Python 3.10+ and Git. From this directory run

```sh
python -B -m unittest discover -s tests -v
python -B -m harness --help
```

The 30 tests exercise structured reports, revision limits, temporary Git repositories, and approval checks with simulated providers. They do not need a model account or a hardware device. The original role prompts are in Chinese. The CLI and test fixtures use English.

## How a task moves through the system

1. The entry point validates the task specification and saves its acceptance criteria. See `specification()` in [test_workflow.py](tests/test_workflow.py) for a minimal inspection task.
2. The project descriptor lives in `projects/<id>/project.json`. It declares a root directory and a nonempty list of context files relative to the descriptor. For a first experiment, use a disposable local Git repository with an initial commit. See [test_delivery.py](tests/test_delivery.py) for a complete local fixture.
3. Modification tasks start from current tracked and non-ignored untracked files. The worker changes an isolated worktree. A reviewer checks the candidate against the original criteria and can request a revision.
4. Passing review produces a candidate for approval. The delivery command checks the task, exact patch digest, and source state before applying it. Do not edit the source concurrently during delivery. A matching approval file records a decision and does not authenticate a person's identity.

The adapter for live tasks requires a locally configured Codex CLI. Review the workspace, project context, and permissions before using it. Live tasks can send project content to the configured provider and use your account. Never commit runtime files, credentials, or project-specific task records.
