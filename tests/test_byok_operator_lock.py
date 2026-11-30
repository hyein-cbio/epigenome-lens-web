"""Exercise operator timeouts without reaching Git, systemd or production probes."""
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "deploy/byok_ops/public-beta.sh"
REF = "a" * 40


@unittest.skipUnless(sys.platform == "linux", "BYOK operator uses Linux host tools")
class ByokOperatorLockTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.state = home / "state"
        runtime = self.state / "runtime" / REF
        runtime.mkdir(parents=True)
        control = self.state / "control"
        control.mkdir()
        self.marker = control / "PUBLIC_ENABLED"
        self.beta = control / "PUBLIC_ARMED"
        receipts = self.state / "receipts"
        receipts.mkdir()
        (receipts / "spent").touch()
        (self.state / "runtime.commit").write_text(REF + "\n")
        (self.state / "production.commit").write_text(REF + "\n")
        (self.state / "repo.path").write_text(str(home) + "\n")
        verifier = b"# The verifier fixture is never executed by a real interpreter.\n"
        (runtime / "verify-public.py").write_bytes(verifier)
        (runtime / "SHA256SUMS").write_text(sha256(verifier).hexdigest() + "  verify-public.py\n")

        self.events = home / "events"
        self.events.touch()
        mocks = home / "bin"
        mocks.mkdir()
        self.env = {
            "HOME": str(home),
            "EPIGENOME_LENS_BYOK_STATE": str(self.state),
            "EVENTS": str(self.events),
            "PATH": str(mocks) + os.pathsep + os.defpath,
            "REAL_TIMEOUT": shutil.which("timeout"),
            "REF": REF,
            "STALL": "",
        }
        stubs = {
            "timeout": '''
# Ensure the wrapper itself, as well as the command, cannot hold the lock.
test ! -e /proc/$$/fd/9 || exit 99
printf '%s %s %s\n' "$1" "$2" "$3" >> "$EVENTS"
shift 2
exec "$REAL_TIMEOUT" --kill-after=0.1s 0.6s "$@"
''',
            "systemctl": '''
case $2 in
  show) printf 'not-found\n' ;;
  is-active) [[ ${4:-} != epigenome-lens-byok-public-expire.timer ]] ;;
  is-enabled|stop) exit 0 ;;
  *) exit 99 ;;
esac
''',
            "docker": '''printf 'true %s\n' "$REF"\n''',
            "git": '''stall git; printf '%s\trefs/heads/main\n' "$REF"\n''',
            "python3": '''
printf 'verify %s\n' "$4" >> "$EVENTS"
if [[ $4 == ready ]]; then test -f "$EPIGENOME_LENS_BYOK_STATE/control/PUBLIC_ENABLED" || exit 99; fi
stall "$4"
''',
        }
        preamble = '''#!/usr/bin/env bash
set -eu
test ! -e /proc/$$/fd/9 || exit 99
stall() {
  if [[ $STALL == "$1" ]]; then
    trap '' TERM
    exec /bin/sleep 4
  fi
}
'''
        for name, script in stubs.items():
            mock = mocks / name
            mock.write_text(preamble + script)
            mock.chmod(0o700)

    def run_operator(self, mode, stall=""):
        return subprocess.run(
            ["bash", str(SCRIPT), mode], env={**self.env, "STALL": stall},
            capture_output=True, text=True, timeout=5,
        )

    def assert_lock_released(self):
        with (self.state / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def assert_timed_out(self, result, command, limit):
        self.assertIn(result.returncode, (124, 137), result.stderr)
        self.assertIn(f"operator check timed out ({command})", result.stderr)
        self.assertIn(f"--kill-after=5s {limit} {command}", self.events.read_text().splitlines())
        self.assert_lock_released()

    def test_close_timeout_leaves_gate_closed_and_releases_lock(self):
        self.marker.write_text("enabled-v1\n")
        self.assert_timed_out(self.run_operator("close", "closed"), "python3", "50s")
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.beta.exists())

    def test_ready_timeout_rolls_back_new_standing_gate_and_releases_lock(self):
        self.assert_timed_out(self.run_operator("open-service-after-approval", "ready"), "python3", "50s")
        events = self.events.read_text().splitlines()
        self.assertIn("verify closed", events)
        self.assertIn("verify ready", events)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.beta.exists())

    def test_remote_timeout_never_opens_gate_and_releases_lock(self):
        self.assert_timed_out(self.run_operator("open-service-after-approval", "git"), "git", "20s")
        self.assertNotIn("verify closed", self.events.read_text().splitlines())
        self.assertFalse(self.marker.exists())

    def test_successful_standing_open(self):
        result = self.run_operator("open-service-after-approval")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.marker.read_text(), "enabled-v1\n")
        self.assertFalse(self.beta.exists())
        self.assert_lock_released()
