import argparse
import json
import sys
from pathlib import Path

from .protocol import read_json
from .provider import CodexProvider
from .runner import create_task, run_task, task_directory
from .delivery import apply_delivery


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Project agent workflow; entry remains in Codex chat")
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parent.parent)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Validate and snapshot an entry-authored task")
    create.add_argument("spec", type=Path)
    for command in ("run", "status", "report"):
        commands.add_parser(command).add_argument("task_id")
    apply = commands.add_parser("apply", help="Entry only: apply an exact delivery after explicit human confirmation")
    apply.add_argument("task_id")
    apply.add_argument("--approval-file", type=Path, required=True)
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    try:
        if args.command == "create":
            print(create_task(workspace, read_json(args.spec)).name)
            return 0
        directory = task_directory(workspace, args.task_id)
        if args.command == "apply":
            state = apply_delivery(workspace, directory, read_json(args.approval_file))
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        if args.command == "run":
            state = run_task(workspace, directory, CodexProvider())
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0 if state["status"] in {"verified", "awaiting_approval"} else 2
        file = directory / ("state.json" if args.command == "status" else "handoff.json")
        print(json.dumps(read_json(file), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"{type(error).__name__}: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
