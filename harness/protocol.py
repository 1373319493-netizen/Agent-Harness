"""Validate the small, explicit boundary between the entry agent and runner."""
import json
from pathlib import Path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def strings(value, name, nonempty=False):
    require(isinstance(value, list), f"{name} must be a list")
    require(all(isinstance(x, str) and x.strip() for x in value), f"{name} contains blank/non-text items")
    require(not nonempty or bool(value), f"{name} must not be empty")


def validate_task(task):
    fields = {"project", "kind", "goal", "scope", "authorization", "must", "suggestions",
              "acceptance", "max_rounds", "timeout_seconds"}
    require(isinstance(task, dict) and set(task) == fields, f"Task fields must be exactly {sorted(fields)}")
    require(task["kind"] in ("project", "harness"), "kind must be project or harness")
    for name in ("project", "goal"):
        require(isinstance(task[name], str) and bool(task[name].strip()), f"Missing {name}")
    for name in ("scope", "must", "suggestions"):
        strings(task[name], name, nonempty=name == "scope")
    auth = task["authorization"]
    require(isinstance(auth, dict) and set(auth) == {"mode", "operations"}, "Invalid authorization")
    require(auth["mode"] in ("inspect", "modify"), "mode must be inspect or modify")
    strings(auth["operations"], "operations")
    criteria = task["acceptance"]
    require(isinstance(criteria, list) and bool(criteria), "acceptance must not be empty")
    ids = []
    for item in criteria:
        require(isinstance(item, dict) and set(item) == {"id", "requirement"}, "Invalid acceptance item")
        require(all(isinstance(v, str) and v.strip() for v in item.values()), "Blank acceptance item")
        ids.append(item["id"])
    require(len(ids) == len(set(ids)), "Duplicate acceptance ids")
    for field, low, high in (("max_rounds", 1, 5), ("timeout_seconds", 30, 7200)):
        require(type(task[field]) is int and low <= task[field] <= high, f"Invalid {field}")


def load_project(workspace, task):
    project_id = task["project"]
    require(all(c.isascii() and (c.isalnum() or c in "-_") for c in project_id), "Invalid project id")
    config_dir = workspace / "projects" / project_id
    project = read_json(config_dir / "project.json")
    require(isinstance(project, dict) and set(project) == {"root", "context_files"}, "Invalid project configuration")
    require(isinstance(project["root"], str) and bool(project["root"].strip()), "Project root must be a nonblank path")
    root = Path(project["root"])
    if not root.is_absolute():
        root = workspace / root
    root = root.resolve(strict=True)
    require(root.is_dir(), "Project root must be a directory")
    if task["kind"] == "harness":
        require(project_id == "harness" and root == workspace, "Harness tasks must target the harness project")
    else:
        require(project_id != "harness" and root != workspace and root not in workspace.parents,
                "Shared workspace requires an explicit harness task")
    strings(project["context_files"], "context_files", nonempty=True)
    contexts = []
    for value in project["context_files"]:
        path = Path(value)
        if not path.is_absolute():
            path = config_dir / path
        path = path.resolve(strict=True)
        contexts.append({"path": str(path), "content": path.read_text(encoding="utf-8-sig")})
    return {"root": str(root), "contexts": contexts}


def report_schema(reviewer):
    text = {"type": "string"}
    texts = {"type": "array", "items": text}
    properties = {
        "status": {"type": "string", "enum": ["passed", "changes_requested", "blocked"] if reviewer
                   else ["ready", "blocked"]},
        "summary": text, "evidence": texts, "remaining": texts,
    }
    if reviewer:
        check = {"id": text, "passed": {"type": "boolean"}, "evidence": text}
        properties.update(checks={"type": "array", "items": {
            "type": "object", "properties": check, "required": list(check), "additionalProperties": False}},
            findings=texts, edge_cases=texts)
    else:
        properties["changes"] = texts
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def validate_report(report, task, reviewer):
    schema = report_schema(reviewer)
    require(isinstance(report, dict) and set(report) == set(schema["required"]), "Invalid report fields")
    require(report["status"] in schema["properties"]["status"]["enum"], "Invalid report status")
    require(isinstance(report["summary"], str) and bool(report["summary"].strip()), "Missing summary")
    for field in ("evidence", "remaining", "findings", "edge_cases") if reviewer else ("evidence", "remaining", "changes"):
        strings(report[field], field)
    if reviewer:
        checks = report["checks"]
        require(isinstance(checks, list), "checks must be a list")
        for item in checks:
            require(isinstance(item, dict) and set(item) == {"id", "passed", "evidence"}, "Invalid check")
            require(isinstance(item["id"], str) and type(item["passed"]) is bool, "Invalid check types")
            require(isinstance(item["evidence"], str) and bool(item["evidence"].strip()), "Check needs evidence")
        expected = {item["id"] for item in task["acceptance"]}
        require(len(checks) == len(expected) and {c["id"] for c in checks} == expected,
                "Review must cover each original acceptance id exactly once")
        if report["status"] == "passed":
            require(all(c["passed"] for c in checks) and not report["findings"] and not report["remaining"]
                    and bool(report["evidence"]) and bool(report["edge_cases"]),
                    "Passing review contradicts its evidence, checks or outstanding issues")
        if report["status"] == "changes_requested":
            require(bool(report["findings"]), "Changes requested without actionable findings")
    elif report["status"] == "ready":
        require(bool(report["evidence"]) and not report["remaining"], "Ready report lacks evidence or has unmet work")
