# line-check v1.1 — Parser-Backed Shell Pre-Flight Gate (Design)

- **Date:** 2026-06-14
- **Status:** Design — approved direction, pending spec review
- **Author:** Orlando Mendoza-Pajaro (`ojesusmp`)
- **Target repo:** `ojesusmp/line-check`
- **Supersedes mechanism of:** v1.0.0 `PreToolUse:Bash` reminder hook

---

## 1. Problem

v1.0 is **reminder-only**: the `PreToolUse` hook injects a static ~150-token "run the 6-item checklist" nag that **ignores the command** (it never reads stdin), **cannot block**, and is **silent on clean** with no telemetry — so it can neither catch the `>>` continuation-prompt trap deterministically nor prove it ever helped. It also fires on read-only commands (`ls`, `pwd`) where the trap is impossible, and only matches the `Bash` tool even though the canonical failure was a **PowerShell** command.

## 2. Goal

Replace the blind shell nag with a validator that:

1. Reads the actual command from the tool call.
2. **BLOCKS** a command only when a real shell parser proves it is syntactically broken (unclosed quote/heredoc/paren) — near-zero false positives.
3. **WARNS** (injects a specific finding, does not block) on heuristic smells the parser can't see (a value-taking flag with no argument).
4. Is **SILENT** (zero output, zero token cost) on clean commands.
5. Covers both the `Bash` and `PowerShell` tools.
6. Degrades gracefully (warn-only, never block) where no parser is available, since this is a published skill installed on unknown machines.

## 3. Scope

**In scope:** the `PreToolUse` shell gate for the `Bash` and `PowerShell` tools (`validate.py`, `validate.ps1`, tests, hook snippets, doc updates).

**Out of scope (unchanged):** the `PostToolUse: Write|Edit|MultiEdit` 5-check line audit stays reminder-only — Contradiction and Scope are judgment calls no parser can make. The 6-item Pilot Checklist, the flag-args cheat sheet, and the `line-check findings` output format are reused, not rewritten.

## 4. Architecture

```
PreToolUse:Bash        ── stdin(JSON) ──►  validate.py --shell bash
PreToolUse:PowerShell  ── stdin(JSON) ──►  validate.py --shell powershell
                                               │
   1. parse tool-call JSON, extract tool_input.command
   2. BLOCK oracle = real parser in NO-EXEC mode:
        bash:  subprocess(["bash","-n"], input=command)       # parse stdin, never execute
        pwsh:  validate.ps1 reads command from a TEMP FILE,
               [Parser]::ParseInput(text, [ref]$null, [ref]$errors)   # parse only
   3. WARN heuristics (only if parser clean OR parser absent):
        flag-args cheat sheet, trailing continuation
   4. emit decision (deny / warn / silent)
```

**The command is passed to parsers via subprocess stdin or a temp file — never on a shell command line.** This is what prevents the validator from re-triggering the very quoting bug it checks, and guarantees it never executes the input.

## 5. Decision contract

| Situation | Example | Outcome |
|---|---|---|
| Real syntax error | `ssh x "… -C` (unclosed `"`) | **BLOCK** — deny, reason = parser error |
| Trailing pipe/operator at EOF | `grep foo \|` | **BLOCK** — parser reports unexpected EOF |
| Unclosed / indented heredoc | `cat <<EOF … ⎵⎵EOF` | **BLOCK** — parser reports unterminated heredoc |
| `&&` on PowerShell 5.1 | `cd /tmp && ls` (PS 5.1) | **BLOCK** — `ParseInput` error (valid on PS 7+) |
| Valid syntax, missing flag arg | `tar -xzf a.tgz -C` | **WARN** — finding, allow |
| Valid but odd-looking | `echo "it's fine"`, `awk '{print $1}'` | **SILENT** — parser is happy |
| Clean | `ls -la` | **SILENT** — exit 0, no output |
| No parser for this shell | (machine without bash/pwsh) | **Degrade** — heuristics → WARN; never block |
| Kill switch | `LINECHECK_DISABLE=1` set | **SILENT** — bypass entirely, exit 0 |

## 6. Component design

### 6.1 `validate.py` (orchestrator, stdlib only)

- Reads tool-call JSON from stdin: `{"tool_name", "tool_input": {"command": ...}}`.
- `--shell {bash|powershell}` selects the parser path (defaults from `tool_name`).
- Empty/whitespace command or `LINECHECK_DISABLE=1` → exit 0 silent.
- Runs the BLOCK oracle (6.2 / 6.3) with a hard timeout (default 2s). Timeout or parser-not-found → fall through to heuristics in degraded (warn-only) mode.
- If parser reports an error → emit **deny** JSON (6.4) and exit.
- Else run heuristics (6.5); if any fire → emit **warn** JSON; else exit 0 silent.
- All subprocess calls use argv lists, `shell=False`, command text delivered via `input=`/temp file. Temp files via `mkstemp`, removed in `finally`.

### 6.2 bash oracle

`subprocess.run(["bash", "-n"], input=command, text=True, capture_output=True, timeout=T)`. `-n` = noexec: bash reads the script from stdin and syntax-checks it **without executing anything (including `$(...)`)**. `returncode != 0` → syntax error; `stderr` carries the human message used as the block reason. **Special case (verified empirically 2026-06-14):** an *unterminated heredoc* returns `rc 0` but prints `warning: here-document … delimited by end-of-file` to stderr — the oracle must treat that stderr warning as a block, because the unterminated heredoc is exactly the `>>`-trap class. A trailing pipe and an unclosed quote *do* set `rc != 0`.

### 6.3 PowerShell oracle (`validate.ps1`)

`validate.py` writes the command to a temp file and invokes `pwsh` (fallback `powershell`) `-NoProfile -File validate.ps1 <tempfile>`. The script:

```powershell
$text = [IO.File]::ReadAllText($args[0])
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$errors)
if ($errors) { $errors | ForEach-Object { $_.Message }; exit 2 } else { exit 0 }
```

`ParseInput` parses without executing. The command text is read from a file we created (safe path), never interpolated into the `pwsh` command line.

### 6.4 Output contract (to Claude Code)

- **SILENT/allow:** exit 0, no stdout.
- **WARN:** exit 0, stdout =
  `{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"line-check: <finding>"}}`
- **BLOCK:** stdout =
  `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"line-check blocked: <parser error>. Fix and resend."}}`

> **Build-time verification required:** the exact PreToolUse deny schema (`permissionDecision` vs legacy `decision:"block"`, and exit-2-with-stderr fallback) must be confirmed against the installed Claude Code version before locking the output format. Do not assume.

### 6.5 WARN heuristics (advisory tier)

Run only when the parser is clean or unavailable:

- **Flag-args:** reuse the SKILL.md cheat sheet (`tar -C`, `ssh -i/-p/-L`, `git -C`, `docker -v/-p/--name`, `find -name/-type/-exec`, `sed -e/-i`, `awk -F/-v`, `xargs -I/-n`, `curl -o/-H/-d`, `kubectl -n/-f`, `cp/mv -t`). Fire when such a flag is the final token or is immediately followed by another `-flag`. Honor the documented non-arg exception (`pnpm -r`).
- **Trailing continuation** (backup for the no-parser path): stripped command ends with `&&`, `||`, `|`, `\`, `` ` ``, or `,`.

Heuristic tokenization may be imperfect because heuristics **never block** — worst case is a missed or spurious warning, not a stopped command.

## 7. Hook wiring (`settings.json`)

Replace the single inline `PreToolUse:Bash` python `-c` nag with two entries (paths shown for the flat-repo install):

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

The `PostToolUse: Write|Edit|MultiEdit` reminder entry is left untouched.

## 8. Safety invariants (must hold)

1. **Never executes the command.** Only `bash -n` (noexec) and `[Parser]::ParseInput` (parse-only) touch it. No `eval`, no `bash -c <cmd>`, no `Invoke-Expression`, no `shell=True`.
2. **No argv injection.** Command text reaches parsers via stdin or a temp file, never the parser's command line.
3. **No recursion.** The validator spawns OS subprocesses (`bash`/`pwsh`), not Claude's `Bash`/`PowerShell` *tools*, so it cannot re-enter the hook system. The v1.0 `LINE_CHECK_DEPTH` recursion guard is therefore **deleted from SKILL.md** (it protected the never-implemented Edit-based auto-fix path and was never wired anyway — removing it also resolves the v1.0 doc/impl contradiction).
4. **Fail-open, not fail-closed.** Any validator crash, timeout, or missing parser results in the tool call proceeding (degraded warn-only). The gate must never wedge the session.

## 9. Success criteria (TDD target)

A stdlib test runner feeds each fixture as JSON on stdin to `validate.py` and asserts the decision. `tests/fixtures.json` seeds from EXAMPLES.md's 8 cases plus false-positive guards:

| # | shell | command | expect |
|---|---|---|---|
| 1 | bash | `ssh x "a && tar -xzf m.tgz -C` | BLOCK |
| 2 | bash | `cat <<EOF\nk: v\n  EOF` (indented close) | BLOCK |
| 3 | bash | `grep foo \|` | BLOCK |
| 4 | bash | `echo "it's fine"` | SILENT |
| 5 | bash | `awk '{print $1}' f` | SILENT |
| 6 | bash | `sed 's/a/b/' f` | SILENT |
| 7 | bash | `tar -xzf a.tgz -C` | WARN |
| 8 | bash | `find . -name` | WARN |
| 9 | bash | `ls -la` | SILENT |
| 10 | powershell | `Write-Host "unclosed` | BLOCK |
| 11 | powershell | `Get-ChildItem -Path` | WARN |
| 12 | powershell | `cd /tmp && ls` (PS 5.1) | BLOCK (PS7: SILENT) |

**Done =** every fixture passes, the validator is proven to never execute its input (a fixture whose command would `touch` a sentinel file must leave the file absent), and the degraded path (PATH without `bash`/`pwsh`) returns WARN/SILENT, never BLOCK.

## 10. Rollout

- Ship as **v1.1.0**: `validate.py`, `validate.ps1`, `tests/`, updated `INSTALLATION.md` hook block, `SKILL.md` (new mechanism section; delete dead recursion-guard prose), `CHANGELOG.md`.
- v1.0's `Write|Edit` reminder path is unchanged.
- README roadmap row for v1.1 moves from "Planned" to "Released".

## 11. Open items / risks

- **PreToolUse deny schema** — verify exact keys at build (see 6.4).
- **pwsh cold-start latency** (~200-600ms on 5.1) is the dominant cost; a warm-process optimization is **deferred** unless it proves painful.
- **`bash -n` availability on Windows** — Git Bash ships it; the degraded path covers machines without it.
- **Heuristic false-warns** are acceptable by design (advisory tier never blocks).
