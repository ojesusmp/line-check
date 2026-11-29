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


class MalformedInputTests(unittest.TestCase):
    """Fail-open regression guards: malformed JSON must exit 0 with no output."""

    def _run_raw(self, raw_payload, shell):
        proc = subprocess.run([sys.executable, VALIDATE, "--shell", shell],
                              input=raw_payload, text=True, capture_output=True)
        return proc

    def test_toplevel_array_is_silent_exit0(self):
        proc = self._run_raw("[1,2,3]", "bash")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")

    def test_nondict_tool_input_is_silent_exit0(self):
        proc = self._run_raw('{"tool_input":[1,2]}', "bash")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")

    def test_ps_switch_force_is_silent_exit0(self):
        if not HAS_PS:
            self.skipTest("no powershell parser")
        proc = self._run_raw('{"tool_input":{"command":"Get-ChildItem -Force"}}',
                             "powershell")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "",
                         "PowerShell switch -Force spuriously warned")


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


if __name__ == "__main__":
    unittest.main()
