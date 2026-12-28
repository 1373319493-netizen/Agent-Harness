"""Isolated Git worktrees and an explicit, candidate-bound source update gate."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

from .protocol import read_json, require, write_json


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args, input_data=None):
    environment = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    result = subprocess.run(["git", "-c", "core.hooksPath=" + str(Path(root) / ".no-hooks"),
                             "-c", "commit.gpgsign=false", "-c", "user.name=Harness",
                             "-c", "user.email=harness@localhost", "-C", str(root), *args],
                            input=input_data, capture_output=True, env=environment)
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip() or "Git command failed")
    return result.stdout


def revision(root):
    return git(root, "rev-parse", "HEAD").decode().strip()


def inventory(root):
    """Include tracked and nonignored untracked files; reject links/submodules."""
    root = Path(root).resolve()
    stages = git(root, "ls-files", "--stage", "-z").split(b"\0")
    require(not any(item.startswith((b"160000 ", b"120000 ")) for item in stages),
            "Submodules and symbolic links need explicit handling before isolated delivery")
    names = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    files = {}
    for name in sorted(set(names.decode("utf-8").split("\0")) - {""}):
        file = root / name
        require(root in file.resolve().parents and not file.is_symlink(), "File escapes project root: " + name)
        if not file.exists():
            continue
        require(file.is_file(), "Unsupported project entry: " + name)
        files[name] = digest(file.read_bytes())
    return files


def source_state(root):
    root = Path(root).resolve()
    top = Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    require(top == root, "Modification requires an exact Git repository root with an existing commit")
    index = Path(git(root, "rev-parse", "--git-path", "index").decode().strip())
    if not index.is_absolute():
        index = root / index
    return {"head": revision(root),
            "branch": git(root, "symbolic-ref", "-q", "HEAD").decode().strip(),
            "index_sha256": digest(index.read_bytes()) if index.exists() else None,
            "files": inventory(root)}


def commit(root, message):
    git(root, "add", "-A")
    git(root, "commit", "--allow-empty", "-m", message)
    return revision(root)


def prepare(workspace, directory, project):
    source = Path(project["root"]).resolve()
    before = source_state(source)
    location = workspace / "work" / ("task-" + directory.name)
    require(not location.exists(), "Task workspace already exists")
    require(source != location and source not in location.parents,
            "Task workspace must be outside the source repository")
    location.mkdir(parents=True)
    repository = location / "repository"
    tree = location / "worktree"
    # No source checkout, index, refs, or worktree metadata is changed.
    git(location, "init", "-b", "snapshot", str(repository))
    # The source is an exact byte snapshot, not a fresh filtered checkout.
    # These settings belong only to the private task repository.
    git(repository, "config", "core.autocrlf", "false")
    (repository / ".git" / "info" / "attributes").write_text(
        "* -text -filter -ident -working-tree-encoding\n", encoding="utf-8")
    for name in before["files"]:
        target = repository / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, target)
    require(source_state(source) == before, "Source changed while snapshotting; do not run this task")
    # Include source-tracked files even when the source .gitignore matches them.
    # Only the explicitly inventoried files have been copied into this fresh repo.
    git(repository, "add", "--force", "--all")
    baseline = commit(repository, "Snapshot current source including uncommitted work")
    require(inventory(repository) == before["files"], "Snapshot does not match source contents")
    branch = "task/" + directory.name
    git(repository, "worktree", "add", "-b", branch, str(tree), baseline)
    require(inventory(tree) == before["files"],
            "Git checkout filters or line endings changed the snapshot; source remains untouched")
    record = {"source": str(source), "source_state": before, "repository": str(repository),
              "worktree": str(tree), "branch": branch, "baseline": baseline, "head": baseline,
              "status": "isolated"}
    write_json(directory / "delivery.json", record)
    return {**project, "root": str(tree), "source_root_read_only": str(source),
            "delivery_record_read_only": str(directory / "delivery.json"),
            "isolation": "All implementation and tests must use root, never source_root_read_only. "
                         "Translate source-relative paths to the isolated root. Do not commit, push, "
                         "apply to source, or edit Harness records; the controller owns delivery. "
                         "The controller's delivery record contains source_state.files baseline hashes "
                         "and, during review, candidate_files; read it for independent integrity verification."}


def capture(directory):
    record = read_json(directory / "delivery.json")
    tree = Path(record["worktree"])
    require(revision(tree) == record["head"], "Agent changed the task commit unexpectedly")
    require(git(tree, "symbolic-ref", "--short", "HEAD").decode().strip() == record["branch"],
            "Agent changed the task branch")
    inventory(tree)
    record["head"] = commit(tree, "Candidate for independent verification")
    record["candidate_files"] = inventory(tree)
    patch = git(tree, "diff", "--binary", "--full-index", record["baseline"], record["head"], "--")
    (directory / "candidate.patch").write_bytes(patch)
    record["candidate_sha256"] = digest(patch)
    record["status"] = "candidate"
    write_json(directory / "delivery.json", record)


def offer(directory):
    record = read_json(directory / "delivery.json")
    tree = Path(record["worktree"])
    require(revision(tree) == record["head"] and inventory(tree) == record["candidate_files"],
            "Candidate changed during review; cannot offer it")
    before = record["source_state"]["files"]
    after = record["candidate_files"]
    record["changed_files"] = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    record["status"] = "awaiting_approval"
    write_json(directory / "delivery.json", record)
    return record


def apply_delivery(workspace, directory, approval):
    """Called only by entry after a new human confirmation of this exact delivery.

    The receipt is an audit gate, not cryptographic proof of a human message.
    Worker/reviewer must never create it or invoke this command.
    """
    lock = workspace / "tasks" / "execution.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    try:
        state = read_json(directory / "state.json")
        record = read_json(directory / "delivery.json")
        require(state["status"] == "awaiting_approval" and record["status"] == "awaiting_approval",
                "This task has no reviewed delivery awaiting approval")
        require(isinstance(approval, dict) and set(approval) == {"task_id", "candidate_sha256", "user_message"},
                "An explicit user approval receipt is required")
        require(approval["task_id"] == directory.name and approval["candidate_sha256"] == record["candidate_sha256"],
                "Approval does not identify this exact task and candidate")
        require(isinstance(approval["user_message"], str) and bool(approval["user_message"].strip()),
                "Record the user's explicit post-delivery confirmation")
        patch = (directory / "candidate.patch").read_bytes()
        require(digest(patch) == record["candidate_sha256"], "Delivery patch changed")
        require(inventory(record["worktree"]) == record["candidate_files"]
                and revision(record["worktree"]) == record["head"], "Reviewed candidate changed")
        source = Path(record["source"])
        require(source_state(source) == record["source_state"],
                "Source files, index or branch changed; reconcile and review a new delivery")
        if patch:
            git(source, "apply", "--check", "--binary", "-", input_data=patch)
        # Persist consent and intent before the only source-writing operation.
        write_json(directory / "approval.json", approval)
        record["status"] = "applying"
        write_json(directory / "delivery.json", record)
        try:
            require(source_state(source) == record["source_state"], "Source changed before apply")
            if patch:
                git(source, "apply", "--binary", "-", input_data=patch)
            current = source_state(source)
            require(current["files"] == record["candidate_files"], "Applied files differ from reviewed candidate")
            require(all(current[k] == record["source_state"][k] for k in ("head", "branch", "index_sha256")),
                    "Source Git state changed during apply")
        except Exception:
            record["status"] = "apply_needs_inspection"
            write_json(directory / "delivery.json", record)
            raise
        record["status"] = "applied"
        state.update(status="applied", reason="Applied the explicitly approved patch; source branch/index unchanged")
        write_json(directory / "delivery.json", record)
        write_json(directory / "state.json", state)
        handoff = read_json(directory / "handoff.json")
        handoff.update(state=state, delivery=record)
        write_json(directory / "handoff.json", handoff)
        with (directory / "handoff.md").open("a", encoding="utf-8") as stream:
            stream.write("\n用户明确同意后已回写源目录；未提交、切换源分支或推送。\n")
        return state
    finally:
        lock.unlink()
