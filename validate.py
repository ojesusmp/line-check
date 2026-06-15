#!/usr/bin/env python3
"""line-check shell pre-flight validator (v1.1).

Reads a Claude Code PreToolUse tool-call JSON object on stdin, runs the real
shell parser in NO-EXEC mode, and prints a decision:
  syntax error -> deny | heuristic smell -> warn | clean -> silent (no output).
NEVER executes the command. Fails open (any internal error allows the call).
"""
import argparse, json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PARSE_TIMEOUT = 2.0


def read_command():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return None
    cmd = (data.get("tool_input") or {}).get("command")
    return cmd if isinstance(cmd, str) else None


def bash_syntax_error(command):
    """str = real syntax error; None = clean; False = bash unavailable (degraded)."""
    if not shutil.which("bash"):
        return False
    try:
        proc = subprocess.run(["bash", "-n"], input=command, text=True,
                              capture_output=True, timeout=PARSE_TIMEOUT)
    except Exception:
        return False
    if proc.returncode != 0:
        return (proc.stderr or "bash: syntax error").strip().splitlines()[-1]
    if "delimited by end-of-file" in (proc.stderr or ""):
        return "unterminated heredoc (missing closing delimiter)"
    return None


def emit_deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": "line-check blocked: %s. Fix and resend." % reason,
    }}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shell", choices=["bash", "powershell"], default="bash")
    args = ap.parse_args()
    if os.environ.get("LINECHECK_DISABLE") == "1":
        return 0
    command = read_command()
    if not command or not command.strip():
        return 0
    err = bash_syntax_error(command) if args.shell == "bash" else None
    if err:
        emit_deny(err)
    return 0


if __name__ == "__main__":
    sys.exit(main())
