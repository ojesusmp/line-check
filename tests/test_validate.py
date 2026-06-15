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
