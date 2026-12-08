"""Exercise the production health breaker with an isolated state and fake verifier."""
from hashlib import sha256
import os
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/byok_ops/health-check.sh"
REF = "a" * 40

# This verifier never opens a socket. It just models the possible result sequences.
VERIFIER = """\
import os
from pathlib import Path
import sys

state = Path(os.environ['EPIGENOME_LENS_BYOK_STATE'])
mode = sys.argv[1]
trace = state / 'trace'
with trace.open('a') as handle:
    handle.write(mode + '\\n')
scenario = (state / 'scenario').read_text()
if mode == 'closed' or scenario == 'healthy':
    sys.exit(0)
if scenario == 'transient' and trace.read_text().splitlines().count('ready') == 2:
    sys.exit(0)
if scenario == 'replaced' and trace.read_text().splitlines().count('ready') == 1:
    replica = state / 'control/PUBLIC_ENABLED.next'
    replica.write_text('enabled-v1\\n')
    replica.replace(state / 'control/PUBLIC_ENABLED')
print('unsafe upstream details', file=sys.stderr)
print('BYOK_PROBE_FAILED step=preflight http=502 reason=service_auth', file=sys.stderr)
sys.exit(1)
"""

ALERT = """\\
import fcntl
import os
from pathlib import Path
import sys

state = Path(os.environ['EPIGENOME_LENS_BYOK_STATE'])
assert not (state / 'control/PUBLIC_ENABLED').exists()
with (state / 'control.lock').open('r') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with (state / 'trace').open('a') as trace:
        trace.write('alert ' + ' '.join(sys.argv[1:]) + '\\n')
"""


@unittest.skipUnless(which("bash") and which("flock") and which("sha256sum"), "Linux shell tools required")
class ByokHealthOpsTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.marker = self.state / "control/PUBLIC_ENABLED"
        self.marker.parent.mkdir()
        self.runtime = self.state / "runtime" / REF
        self.runtime.mkdir(parents=True)
        self.env = {**os.environ, "EPIGENOME_LENS_BYOK_STATE": str(self.state)}

    def configure(self, scenario):
        (self.state / "scenario").write_text(scenario)
        (self.state / "runtime.commit").write_text(REF + "\n")
        verifier = self.runtime / "verify-public.py"
        verifier.write_text(VERIFIER)
        (self.runtime / "SHA256SUMS").write_text(sha256(verifier.read_bytes()).hexdigest() + "  verify-public.py\n")
        self.marker.write_text("enabled-v1\n")

    def install_alert(self):
        (self.state / "slack-alerts").mkdir()
        tools = self.state / "health-tools"
        tools.mkdir()
        (tools / "verify-public.py").write_text(VERIFIER)
        (tools / "slack-alert.py").write_text(ALERT)
        (tools / "SHA256SUMS").write_text("".join(
            f"{sha256(item.read_bytes()).hexdigest()}  {item.name}\n" for item in tools.glob("*.py")
        ))

    def run_check(self):
        # Use a shell function, not an executable stub on a possibly noexec /tmp.
        # The real script still runs in a separate shell with isolated state.
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", 'sleep() { :; }; source "$1"', "health-test", str(SCRIPT)],
            env=self.env, capture_output=True, text=True, timeout=10,
        )

    def trace(self):
        return (self.state / "trace").read_text().splitlines()

    def test_disabled_does_not_call_a_verifier(self):
        self.assertEqual(self.run_check().returncode, 0)
        self.assertFalse((self.state / "trace").exists())

    def test_healthy_and_transient_checks_leave_gate_armed(self):
        for scenario, expected in (("healthy", ["ready"]), ("transient", ["ready", "ready"])):
            with self.subTest(scenario=scenario):
                (self.state / "trace").unlink(missing_ok=True)
                self.configure(scenario)
                self.assertEqual(self.run_check().returncode, 0)
                self.assertEqual(self.trace(), expected)
                self.assertTrue(self.marker.is_file())

    def test_two_failures_close_only_standing_gate(self):
        self.configure("failed")
        sentinel = self.state / "control/PUBLIC_ARMED"
        sentinel.write_text("unrelated lease fixture")
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("disabled after two failed checks", result.stderr)
        self.assertEqual(self.trace(), ["ready", "ready", "closed"])
        self.assertFalse(self.marker.exists())
        self.assertEqual(sentinel.read_text(), "unrelated lease fixture")

    def test_only_one_alert_after_gate_removal_with_safe_diagnostic(self):
        self.configure("failed")
        self.install_alert()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.trace(), ["ready", "ready", "alert auto-close step=preflight http=502 reason=service_auth", "closed"])
        self.assertIn("step=preflight http=502 reason=service_auth", result.stderr)
        self.assertNotIn("unsafe upstream details", result.stderr)
        self.assertEqual(self.run_check().returncode, 0)
        self.assertEqual(len(self.trace()), 4)

    def test_no_alert_on_transient_failure(self):
        self.configure("transient")
        self.install_alert()
        self.assertEqual(self.run_check().returncode, 0)
        self.assertEqual(self.trace(), ["ready", "ready"])

    def test_does_not_close_an_operator_replacement(self):
        self.configure("replaced")
        self.install_alert()
        inode = self.marker.stat().st_ino
        result = self.run_check()
        self.assertEqual(result.returncode, 0)
        self.assertIn("marker changed", result.stderr)
        self.assertEqual(self.trace(), ["ready", "ready"])
        self.assertNotEqual(self.marker.stat().st_ino, inode)
