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

FLAG_ARG_MAP = {
    "tar": {"-C", "-f", "-T"}, "cp": {"-t"}, "mv": {"-t"},
    "ssh": {"-i", "-p", "-L"}, "scp": {"-i", "-P"}, "git": {"-C"},
    "docker": {"-v", "-p", "--name"},
    "find": {"-name", "-type", "-exec"},
    "sed": {"-e", "-i"}, "awk": {"-F", "-v"},
    "xargs": {"-I", "-n"}, "curl": {"-o", "-H", "-d"},
    "kubectl": {"-n", "-f"}, "npm": {"-w"},
}
TRAILING_CONT = ("&&", "||", "|", "\\", ",", "`")
PS_SWITCHES = {"-recurse", "-force", "-verbose", "-confirm", "-whatif",
               "-debug", "-quiet", "-all", "-passthru", "-help", "-noprofile"}


def read_command():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    ti = data.get("tool_input")
    if not isinstance(ti, dict):
        return None
    cmd = ti.get("command")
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


def powershell_syntax_error(command):
    """str = parse error; None = clean; False = no PowerShell available."""
    exe = shutil.which("pwsh") or shutil.which("powershell")
    if not exe:
        return False
    fd, path = tempfile.mkstemp(suffix=".lc.txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(command)
        try:
            proc = subprocess.run(
                [exe, "-NoProfile", "-File", os.path.join(HERE, "validate.ps1"), path],
                text=True, capture_output=True, timeout=PARSE_TIMEOUT)
        except Exception:
            return False
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    # exit 2 from validate.ps1 == parse error -> block
    if proc.returncode == 2:
        return (proc.stdout or proc.stderr or "PowerShell: parse error").strip().splitlines()[-1]
    return None


def heuristic_warning(command, shell):
    stripped = command.rstrip()
    for tok in TRAILING_CONT:
        if stripped.endswith(tok):
            return "line ends with `%s` - incomplete command?" % tok
    if shell == "bash":
        import shlex
        try:
            toks = shlex.split(command)
        except Exception:
            toks = command.split()
        if toks:
            flags = FLAG_ARG_MAP.get(os.path.basename(toks[0]), set())
            for i, t in enumerate(toks):
                if t in flags and (i == len(toks) - 1 or toks[i + 1].startswith("-")):
                    return "`%s` flag for `%s` has no argument" % (t, toks[0])
    else:
        toks = command.split()
        if toks:
            last = toks[-1]
            if last.lower() in PS_SWITCHES:
                return None
            if len(last) > 1 and last[0] == "-" and last[1:].replace("-", "").isalpha():
                return "`%s` parameter has no value (dangling)" % last
    return None


def emit_warn(finding):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": "line-check: %s" % finding,
    }}))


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
    if args.shell == "bash":
        err = bash_syntax_error(command)
    else:
        err = powershell_syntax_error(command)
    if err:
        emit_deny(err)
        return 0
    finding = heuristic_warning(command, args.shell)
    if finding:
        emit_warn(finding)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)  # fail-open is the contract
