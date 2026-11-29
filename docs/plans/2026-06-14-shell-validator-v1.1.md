# line-check v1.1 Shell Validator — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace line-check's blind `PreToolUse` shell nag with a parser-backed validator that blocks provably-broken commands, warns on heuristic smells, and is silent on clean — for both the Bash and PowerShell tools.

**Architecture:** A stdlib `validate.py` reads the tool-call JSON on stdin, runs the real shell parser in no-exec mode (`bash -n` / PowerShell `[Parser]::ParseInput` via `validate.ps1`), and prints a deny/warn/silent decision. It never executes the command; it fails open.

**Tech Stack:** Python 3 stdlib (`json`, `subprocess`, `shlex`, `shutil`, `tempfile`, `unittest`), `bash -n`, PowerShell AST parser. No third-party deps.

**Reference spec:** `docs/specs/2026-06-14-shell-validator-v1.1-design.md`

---

## File Structure

- Create `validate.py` — orchestrator (stdin → parser → decision). Installed to `~/.claude/skills/line-check/validate.py`.
- Create `validate.ps1` — PowerShell AST oracle (parse-only, exit 2 on error).
- Create `tests/fixtures.json` — the decision table.
- Create `tests/test_validate.py` — stdlib `unittest` runner over fixtures.
- Modify `INSTALLATION.md` — new two-hook block (Bash + PowerShell).
- Modify `SKILL.md` — add the validator mechanism; delete the dead recursion-guard prose.
- Modify `CHANGELOG.md` — v1.1.0 entry.
- Modify `README.md` — move the v1.1 roadmap row to Released.

---

## Task 1: Block oracle (bash) + test harness

**Files:**
- Create: `validate.py`
- Create: `tests/fixtures.json`
- Create: `tests/test_validate.py`

- [ ] **Step 1: Write the failing test harness + first fixture**

Create `tests/fixtures.json`:

```json
[
  {"id": "bash_unclosed_quote", "shell": "bash", "command": "ssh x \"a && tar -xzf m.tgz -C", "expect": "BLOCK"}
]
```

Create `tests/test_validate.py`:

```python
import json, os, shutil, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
VALIDATE = os.path.join(HERE, "..", "validate.py")
FIXTURES = json.load(open(os.path.join(HERE, "fixtures.json"), encoding="utf-8"))
HAS_BASH = bool(shutil.which("bash"))
HAS_PS = bool(shutil.which("pwsh") or shutil.which("powershell"))


def classify(command, shell):
    payload = json.dumps({"tool_name": shell.capitalize(),
                          "tool_input": {"command": command}})
    proc = subprocess.run([sys.executable, VALIDATE, "--shell", shell],
                          input=payload, text=True, capture_output=True)
    out = proc.stdout.strip()
    if not out:
        return "SILENT"
    hso = json.loads(out).get("hookSpecificOutput", {})
    if hso.get("permissionDecision") == "deny":
        return "BLOCK"
    if "additionalContext" in hso:
        return "WARN"
    return "SILENT"


class FixtureTests(unittest.TestCase):
    pass


def _make(fx):
    def test(self):
        if fx["shell"] == "bash" and not HAS_BASH:
            self.skipTest("no bash")
        if fx["shell"] == "powershell" and not HAS_PS and fx["expect"] == "BLOCK":
            self.skipTest("no powershell parser")
        got = classify(fx["command"], fx["shell"])
        if got == fx.get("expect_alt"):
            return
        self.assertEqual(got, fx["expect"], repr(fx["command"]))
    return test


for _i, _fx in enumerate(FIXTURES):
    setattr(FixtureTests, "test_%02d_%s" % (_i, _fx["id"]), _make(_fx))

if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_validate -v`
Expected: FAIL/ERROR — `validate.py` does not exist yet.

- [ ] **Step 3: Write minimal `validate.py` (stdin + bash oracle + deny)**

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_validate -v`
Expected: PASS (1 test; bash present).

- [ ] **Step 5: Commit**

```bash
git add validate.py tests/fixtures.json tests/test_validate.py
git commit -m "feat: bash block-oracle + fixture harness"
```

---

## Task 2: Silence on clean, false-positive guards, and unterminated-heredoc detection

> **Verified against real `bash -n` 2026-06-14:** unclosed quote and trailing pipe set `rc != 0` (BLOCK); `echo "it's fine"`, `awk '{print $1}'`, `sed 's/a/b/'`, `ls -la` return `rc 0` (SILENT, no false positives). An **unterminated heredoc returns `rc 0` but prints `warning: here-document … delimited by end-of-file` to stderr** — so it needs explicit stderr detection, not an exit code. The rc-only oracle from Task 1 would let it through; this task adds the fix test-first.

**Files:**
- Modify: `tests/fixtures.json`
- Modify: `validate.py`

- [ ] **Step 1: Add clean, false-positive, and heredoc/pipe fixtures**

Append these objects to the `tests/fixtures.json` array:

```json
{"id": "bash_apostrophe_in_dq", "shell": "bash", "command": "echo \"it's fine\"", "expect": "SILENT"},
{"id": "bash_awk_braces", "shell": "bash", "command": "awk '{print $1}' f", "expect": "SILENT"},
{"id": "bash_sed_subst", "shell": "bash", "command": "sed 's/a/b/' f", "expect": "SILENT"},
{"id": "bash_plain_ls", "shell": "bash", "command": "ls -la", "expect": "SILENT"},
{"id": "bash_trailing_pipe", "shell": "bash", "command": "grep foo |", "expect": "BLOCK"},
{"id": "bash_heredoc_indented_eof", "shell": "bash", "command": "cat <<EOF\nk: v\n  EOF\n", "expect": "BLOCK"}
```

- [ ] **Step 2: Run tests — confirm the heredoc case fails (red)**

Run: `python -m unittest tests.test_validate -v`
Expected: the false-positive cases, `ls`, and `trailing_pipe` PASS, but `bash_heredoc_indented_eof` **FAILS** (rc 0 → SILENT, expected BLOCK). That red state drives the next step.

- [ ] **Step 3: Add unterminated-heredoc detection to `bash_syntax_error`**

In `validate.py`, replace the `if proc.returncode != 0: … return None` tail of `bash_syntax_error` with:

```python
    if proc.returncode != 0:
        return (proc.stderr or "bash: syntax error").strip().splitlines()[-1]
    if "delimited by end-of-file" in (proc.stderr or ""):
        return "unterminated heredoc (missing closing delimiter)"
    return None
```

- [ ] **Step 4: Run tests to verify pass (green)**

Run: `python -m unittest tests.test_validate -v`
Expected: PASS — the heredoc warning (rc 0, stderr) is now treated as BLOCK; all other cases unchanged.

- [ ] **Step 5: Commit**

```bash
git add tests/fixtures.json validate.py
git commit -m "feat: detect unterminated heredoc via bash -n stderr warning; add clean/false-positive fixtures"
```

---

## Task 3: WARN heuristics (dangling flag-args)

**Files:**
- Modify: `validate.py`
- Modify: `tests/fixtures.json`

- [ ] **Step 1: Add failing WARN fixtures**

Append to `tests/fixtures.json`:

```json
{"id": "bash_tar_dangling_C", "shell": "bash", "command": "tar -xzf a.tgz -C", "expect": "WARN"},
{"id": "bash_find_dangling_name", "shell": "bash", "command": "find . -name", "expect": "WARN"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest tests.test_validate -v`
Expected: FAIL on the two new cases — they are valid bash syntax (SILENT today) but should WARN.

- [ ] **Step 3: Add heuristics to `validate.py`**

Add these constants after `PARSE_TIMEOUT`:

```python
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
```

Add this function above `main`:

```python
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
            if len(last) > 1 and last[0] == "-" and last[1:].replace("-", "").isalpha():
                return "`%s` parameter has no value (dangling)" % last
    return None


def emit_warn(finding):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": "line-check: %s" % finding,
    }}))
```

Replace the body of `main` after the `command` guard with:

```python
    err = bash_syntax_error(command) if args.shell == "bash" else None
    if err:
        emit_deny(err)
        return 0
    finding = heuristic_warning(command, args.shell)
    if finding:
        emit_warn(finding)
    return 0
```

- [ ] **Step 4: Run tests to verify pass**

Run: `python -m unittest tests.test_validate -v`
Expected: PASS — the two dangling-flag commands now WARN; all earlier fixtures unchanged.

- [ ] **Step 5: Commit**

```bash
git add validate.py tests/fixtures.json
git commit -m "feat: WARN heuristics for dangling flag-args + trailing continuation"
```

---

## Task 4: Safety — prove it never executes the command

**Files:**
- Modify: `tests/test_validate.py`

- [ ] **Step 1: Write the failing safety test**

Add to `tests/test_validate.py` before the `if __name__` block:

```python
class SafetyTest(unittest.TestCase):
    def test_validator_never_executes_command(self):
        if not HAS_BASH:
            self.skipTest("no bash")
        sentinel = os.path.join(HERE, "SHOULD_NOT_EXIST")
        if os.path.exists(sentinel):
            os.remove(sentinel)
        # Valid syntax: bash -n parses it but must NOT run `touch`.
        classify("touch %s; echo done" % sentinel.replace("\\", "/"), "bash")
        self.assertFalse(os.path.exists(sentinel),
                         "validator executed the command (sentinel was created)")
```

- [ ] **Step 2: Run test to verify it passes**

Run: `python -m unittest tests.test_validate.SafetyTest -v`
Expected: PASS — `bash -n` is no-exec, so `touch` never runs and the sentinel stays absent. (This guards Safety Invariant #1 in the spec.)

- [ ] **Step 3: Commit**

```bash
git add tests/test_validate.py
git commit -m "test: prove validator never executes its input"
```

---

## Task 5: PowerShell oracle

**Files:**
- Create: `validate.ps1`
- Modify: `validate.py`
- Modify: `tests/fixtures.json`

- [ ] **Step 1: Add PowerShell fixtures**

Append to `tests/fixtures.json`:

```json
{"id": "ps_unclosed_string", "shell": "powershell", "command": "Write-Host \"unclosed", "expect": "BLOCK"},
{"id": "ps_dangling_param", "shell": "powershell", "command": "Get-ChildItem -Path", "expect": "WARN"},
{"id": "ps_amp_amp", "shell": "powershell", "command": "cd /tmp && ls", "expect": "BLOCK", "expect_alt": "SILENT"}
```

- [ ] **Step 2: Run tests to verify the BLOCK case fails**

Run: `python -m unittest tests.test_validate -v`
Expected: on a machine with PowerShell, `ps_unclosed_string` FAILS (no PS path yet → SILENT). `ps_dangling_param` already passes via the heuristic from Task 3.

- [ ] **Step 3: Create `validate.ps1`**

```powershell
param([Parameter(Mandatory = $true)][string]$Path)
$text = [System.IO.File]::ReadAllText($Path)
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$errors)
if ($errors -and $errors.Count -gt 0) {
    $errors | ForEach-Object { $_.Message }
    exit 2
}
exit 0
```

- [ ] **Step 4: Add the PowerShell oracle to `validate.py`**

Add above `emit_deny`:

```python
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
        os.unlink(path)
    if proc.returncode == 2:
        return (proc.stdout or proc.stderr or "PowerShell: parse error").strip().splitlines()[-1]
    return None
```

In `main`, replace the oracle-selection line with:

```python
    if args.shell == "bash":
        err = bash_syntax_error(command)
    else:
        err = powershell_syntax_error(command)
```

- [ ] **Step 5: Run tests to verify pass**

Run: `python -m unittest tests.test_validate -v`
Expected: PASS — `ps_unclosed_string` now BLOCKs; `ps_amp_amp` BLOCKs on PS 5.1 or matches `expect_alt: SILENT` on PS 7+; PS fixtures skip on machines without any PowerShell.

- [ ] **Step 6: Commit**

```bash
git add validate.ps1 validate.py tests/fixtures.json
git commit -m "feat: PowerShell AST block-oracle via validate.ps1"
```

---

## Task 6: Degraded mode + kill switch

**Files:**
- Modify: `tests/test_validate.py`

- [ ] **Step 1: Write the failing degraded/kill-switch tests**

Add a new test class to `tests/test_validate.py`:

```python
class EnvTests(unittest.TestCase):
    def _classify_env(self, command, shell, env):
        payload = json.dumps({"tool_name": shell.capitalize(),
                              "tool_input": {"command": command}})
        full = dict(os.environ); full.update(env)
        proc = subprocess.run([sys.executable, VALIDATE, "--shell", shell],
                              input=payload, text=True, capture_output=True, env=full)
        out = proc.stdout.strip()
        if not out:
            return "SILENT"
        hso = json.loads(out).get("hookSpecificOutput", {})
        if hso.get("permissionDecision") == "deny":
            return "BLOCK"
        return "WARN" if "additionalContext" in hso else "SILENT"

    def test_kill_switch_silences_broken_command(self):
        self.assertEqual(self._classify_env('ssh x "open', "bash",
                                            {"LINECHECK_DISABLE": "1"}), "SILENT")

    def test_degraded_never_blocks_when_no_bash(self):
        # Empty PATH => no bash on the lookup path => degraded => never BLOCK.
        got = self._classify_env('ssh x "open', "bash", {"PATH": ""})
        self.assertNotEqual(got, "BLOCK")
```

- [ ] **Step 2: Run tests to verify pass**

Run: `python -m unittest tests.test_validate.EnvTests -v`
Expected: PASS — `LINECHECK_DISABLE=1` returns early (SILENT); with `PATH=""`, `shutil.which("bash")` is `None` so `bash_syntax_error` returns `False` and the would-be block degrades to heuristic/SILENT, never BLOCK. (Guards Safety Invariant #4.)

- [ ] **Step 3: Commit**

```bash
git add tests/test_validate.py
git commit -m "test: kill switch + fail-open degraded mode (never block without parser)"
```

---

## Task 7: Hook wiring + live deny verification

**Files:**
- Modify: `INSTALLATION.md`

- [ ] **Step 1: Replace the PreToolUse hook block in `INSTALLATION.md`**

Replace the existing single `PreToolUse:Bash` reminder entry with:

```json
"PreToolUse": [
  { "matcher": "Bash",
    "hooks": [{ "type": "command",
      "command": "python \"$HOME/.claude/skills/line-check/validate.py\" --shell bash" }] },
  { "matcher": "PowerShell",
    "hooks": [{ "type": "command",
      "command": "python \"$HOME/.claude/skills/line-check/validate.py\" --shell powershell" }] }
]
```

Add a note: the `PostToolUse: Write|Edit|MultiEdit` reminder entry is unchanged.

- [ ] **Step 2: Verify the deny mechanism against the installed Claude Code**

This is a manual integration check (spec §6.4 — do not assume the schema). Wire the hook locally, then in a scratch session attempt a known-broken command and confirm Claude Code actually denies it:

Run (manual): trigger a Bash tool call with `ssh x "open` and observe.
Expected: the call is **blocked** with the `line-check blocked:` reason.
If it is NOT blocked, switch `validate.py`'s `emit_deny` to the exit-2 fallback (print the reason to `stderr`, `sys.exit(2)`) and re-verify. Record which mechanism worked in `INSTALLATION.md`.

- [ ] **Step 3: Commit**

```bash
git add INSTALLATION.md validate.py
git commit -m "docs: parser-backed Bash+PowerShell hook wiring; verified deny path"
```

---

## Task 8: SKILL.md, CHANGELOG, README

**Files:**
- Modify: `SKILL.md`
- Modify: `CHANGELOG.md`
- Modify: `README.md`

- [ ] **Step 1: Update `SKILL.md`**

- Add a short "Validator mechanism (v1.1)" section describing: stdin → `bash -n` / `validate.ps1` → deny/warn/silent, fail-open, kill switch `LINECHECK_DISABLE=1`.
- **Delete** the `## Recursion Guard` section. Replace with one line under the mechanism section: "The validator never invokes Claude tools (it parses a temp file), so no recursion guard is needed."
- Point the hook reference at `validate.py` rather than the prose checklist.

- [ ] **Step 2: Update `CHANGELOG.md`**

Add under a new `## [1.1.0]` heading: parser-backed block/warn/silent validator; PowerShell tool coverage; removed dead `LINE_CHECK_DEPTH` recursion guard; silent-on-clean (ends the per-command token tax); fail-open + `LINECHECK_DISABLE` kill switch.

- [ ] **Step 3: Update `README.md`**

Move the v1.1 roadmap row from "Planned" to "✅ Released" and update the "Performance" note: clean commands now cost zero tokens (silent, no injection).

- [ ] **Step 4: Run the full suite one final time**

Run: `python -m unittest tests.test_validate -v`
Expected: PASS (bash fixtures run; PowerShell fixtures run or skip by availability).

- [ ] **Step 5: Commit**

```bash
git add SKILL.md CHANGELOG.md README.md
git commit -m "docs: v1.1 mechanism, changelog, README roadmap; drop dead recursion guard"
```

---

## Self-Review

**1. Spec coverage:**
- §5 decision contract → Tasks 1–3, 5 (BLOCK/WARN/SILENT fixtures incl. apostrophe, heredoc, `&&`, dangling flags).
- §6.2 bash oracle → Task 1. §6.3 PS oracle → Task 5. §6.4 output contract → Tasks 1/3 (`emit_deny`/`emit_warn`) + Task 7 (live verify). §6.5 heuristics → Task 3.
- §7 hook wiring → Task 7. §8 safety invariants → Task 4 (never-exec) + Task 6 (fail-open, kill switch) + §8.3 recursion-guard deletion → Task 8.
- §9 success criteria → fixtures across Tasks 1–6 (all 12 rows present). §10 rollout → Task 8.
- §11 open items: deny schema → Task 7 Step 2; pwsh latency handled by `PARSE_TIMEOUT`; no-parser degrade → Task 6.

**2. Placeholder scan:** No TBD/TODO; every code step shows complete code; every run step shows the command and expected result.

**3. Type consistency:** Function names are stable across tasks — `read_command`, `bash_syntax_error`, `powershell_syntax_error`, `heuristic_warning`, `emit_deny`, `emit_warn`, `main`. The three-state oracle contract (`str` error / `None` clean / `False` no-parser) is used identically in Tasks 1, 5, 6. The test `classify()` helper and the fixture schema (`id`/`shell`/`command`/`expect`/`expect_alt`) are consistent across Tasks 1–6.
