"""Codex CLI adapter. No model override, no shell interpolation, no sandbox bypass."""
import os
import shutil
import signal
import subprocess

from .protocol import read_json, report_schema, write_json


def stop_process_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=30)


class CodexProvider:
    def __call__(self, role, prompt, directory, project, task):
        executable = shutil.which("codex")
        if not executable:
            raise RuntimeError("Codex CLI not found on PATH")
        schema = directory / "schema.json"
        result = directory / "report.json"
        write_json(schema, report_schema(role == "reviewer"))
        (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
        sandbox = "read-only" if role == "reviewer" or task["authorization"]["mode"] == "inspect" else "workspace-write"
        command = [executable, "exec", "--skip-git-repo-check", "--ephemeral", "--json",
                   "--color", "never", "-c", 'approval_policy="never"', "--sandbox", sandbox,
                   "--cd", project["root"], "--output-schema", str(schema),
                   "--output-last-message", str(result), "-"]
        if os.name == "nt":
            # Use the supported MXC backend, retaining the role's filesystem policy.
            # The desktop's legacy elevated service can be unprovisioned for child CLIs.
            command[2:2] = ["-c", 'windows.sandbox="mxc"']
        write_json(directory / "invocation.json", {"command": command, "cwd": project["root"], "role": role})
        with (directory / "events.jsonl").open("w", encoding="utf-8") as out, \
                (directory / "stderr.log").open("w", encoding="utf-8") as err:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=err,
                                       cwd=project["root"], text=True, encoding="utf-8",
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                                       start_new_session=os.name != "nt")
            write_json(directory / "process.json", {"pid": process.pid, "status": "running"})
            try:
                process.communicate(prompt, timeout=task["timeout_seconds"])
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                stop_process_tree(process)
                write_json(directory / "process.json", {"pid": process.pid, "status": "interrupted"})
                raise
            write_json(directory / "process.json", {"pid": process.pid, "status": "exited", "exit_code": process.returncode})
        if process.returncode:
            raise RuntimeError(f"Codex exited with code {process.returncode}; see {directory / 'stderr.log'}")
        if not result.is_file():
            raise RuntimeError("Codex exited without a report")
        return read_json(result)
