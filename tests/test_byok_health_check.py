"""Offline tests for the standing BYOK health unit and its marker cleanup."""
import fcntl
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
HEALTH = ROOT / "deploy/byok_ops/health-check.sh"
UNIT = ROOT / "deploy/epigenome-lens-byok-health.service"
REVISION = "a" * 40


@unittest.skipUnless(sys.platform == "linux", "BYOK health uses GNU/Linux host tools")
class ByokHealthCheckTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.state = home / ".local/state/epigenome-lens/byok"
        self.control = self.state / "control"
        self.control.mkdir(parents=True)
        self.marker = self.control / "PUBLIC_ENABLED"
        self.marker.write_text("enabled-v1\n")
        self.cache = home / "cache"
        self.cache.mkdir()
        (self.cache / "response.json").write_text('{"cache_hit": true}\n')
        self.selector = self.state / "runtime.commit"
        self.selector.write_text(REVISION + "\n")
        self.runtime = self.state / "runtime" / REVISION
        self.runtime.mkdir(parents=True)
        verify = self.runtime / "verify-public.py"
        verify.write_text("# No executable production code in this fixture.\n")
        for directory in (self.runtime, self.state):
            installed = directory / HEALTH.name
            shutil.copyfile(HEALTH, installed)
            installed.chmod(0o500)
        self.manifest = self.runtime / "SHA256SUMS"
        self.manifest.write_bytes(subprocess.check_output(
            ["sha256sum", verify.name, HEALTH.name], cwd=self.runtime
        ))

        mocks = home / "bin"
        mocks.mkdir()
        self.events = home / "events"
        self.events.touch()
        self.env = {
            "HOME": str(home),
            "EPIGENOME_LENS_BYOK_STATE": str(self.state),
            "PATH": str(mocks) + os.pathsep + os.defpath,
            "EVENTS": str(self.events),
            "SCENARIO": "unhealthy",
            "REAL_TIMEOUT": shutil.which("timeout"),
            "REAL_FLOCK": shutil.which("flock"),
        }
        scripts = {
            "python3": '''
printf '%s\n' "$4" >> "$EVENTS"
case "$4:$SCENARIO" in
  closed:*) exit 0 ;;
  ready:healthy) exit 0 ;;
  ready:recover)
    [[ $(awk '$0 == "ready" { n++ } END { print n }' "$EVENTS") == 2 ]]
    exit
    ;;
  ready:timeout) trap '' TERM; exec /bin/sleep 4 ;;
  *) exit 1 ;;
esac
''',
            "sleep": '''
printf 'sleep %s\n' "$*" >> "$EVENTS"
''',
            "timeout": '''
printf 'timeout %s %s\n' "$1" "$2" >> "$EVENTS"
shift 2
exec "$REAL_TIMEOUT" --kill-after=0.1s 0.4s "$@"
''',
            "flock": '''
printf 'flock %s\n' "$*" >> "$EVENTS"
exec "$REAL_FLOCK" -w 0.8 "$3"
''',
            "curl": '''
printf 'unexpected curl\n' >> "$EVENTS"
exit 99
''',
        }
        for command, script in scripts.items():
            path = mocks / command
            path.write_text("#!/usr/bin/env bash\n" + script)
            path.chmod(0o700)

    def tearDown(self):
        self.assertEqual([p.name for p in self.cache.iterdir()], ["response.json"])
        self.assertEqual((self.cache / "response.json").read_text(), '{"cache_hit": true}\n')
        self.assertNotIn("unexpected curl", self.events.read_text().splitlines())

    def unit_command(self):
        # Interpret the ExecStart quoting and specifiers used by this unit.
        start = next(line for line in UNIT.read_text().splitlines() if line.startswith("ExecStart="))
        return [
            arg.replace("%h", self.env["HOME"]).replace("$$", "$")
            for arg in shlex.split(start.removeprefix("ExecStart="))
        ]

    def start_check(self):
        check = subprocess.Popen(
            self.unit_command(), env=self.env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True
        )
        self.addCleanup(self.stop_check, check)
        return check

    @staticmethod
    def stop_check(check):
        if check.poll() is None:
            check.kill()
        check.communicate(timeout=5)

    def finish_check(self, check):
        _, stderr = check.communicate(timeout=5)
        return check.returncode, stderr

    def run_check(self):
        return self.finish_check(self.start_check())

    def assert_disabled(self, result):
        status, stderr = result
        self.assertEqual(status, 1, stderr)
        self.assertIn("Standing BYOK disabled after two failed checks", stderr)
        self.assertFalse(self.marker.exists())

    def wait_for_lock_attempt(self, check):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and check.poll() is None:
            if any(line.startswith("flock ") for line in self.events.read_text().splitlines()):
                return
            time.sleep(0.01)
        self.fail("health check did not reach control.lock")

    def test_missing_selector_disables_standing(self):
        self.selector.unlink()
        self.assert_disabled(self.run_check())

    def test_corrupt_selector_disables_standing(self):
        for content in ("not-a-revision\n", REVISION + "\nextra line\n"):
            with self.subTest(content=content):
                self.marker.write_text("enabled-v1\n")
                self.selector.write_text(content)
                self.assert_disabled(self.run_check())
        self.assertNotIn("ready", self.events.read_text().splitlines())

    def test_missing_runtime_disables_standing(self):
        self.selector.write_text("b" * 40 + "\n")
        self.assert_disabled(self.run_check())

    def test_bad_checksum_disables_without_running_verifier(self):
        (self.runtime / "verify-public.py").write_text("# Changed after pinning.\n")
        self.assert_disabled(self.run_check())
        self.assertNotIn("ready", self.events.read_text().splitlines())
        self.assertNotIn("closed", self.events.read_text().splitlines())

    def test_manifest_must_cover_verifier(self):
        self.manifest.write_bytes(subprocess.check_output(
            ["sha256sum", HEALTH.name], cwd=self.runtime
        ))
        self.assert_disabled(self.run_check())
        self.assertNotIn("ready", self.events.read_text().splitlines())

    def test_no_standing_marker_skips_checks(self):
        self.marker.unlink()
        self.selector.unlink()
        self.assertEqual(self.run_check()[0], 0)
        self.assertEqual(self.events.read_text(), "")

    def test_healthy_first_attempt(self):
        self.env["SCENARIO"] = "healthy"
        self.assertEqual(self.run_check()[0], 0)
        self.assertEqual(self.events.read_text().splitlines().count("ready"), 1)
        self.assertTrue(self.marker.exists())

    def test_recovery_on_second_attempt(self):
        self.env["SCENARIO"] = "recover"
        self.assertEqual(self.run_check()[0], 0)
        self.assertEqual(self.events.read_text().splitlines().count("ready"), 2)
        self.assertTrue(self.marker.exists())

    def test_two_timeouts_disable_before_systemd_deadline(self):
        self.env["SCENARIO"] = "timeout"
        self.assert_disabled(self.run_check())
        events = self.events.read_text().splitlines()
        self.assertEqual(events.count("ready"), 2)
        self.assertEqual(events.count("closed"), 1)
        unit_limit = int(next(
            line for line in UNIT.read_text().splitlines() if line.startswith("TimeoutStartSec=")
        ).split("=")[1].removesuffix("s"))
        elapsed_bound = 0
        for line in events:
            args = line.split()
            if args[0] == "timeout":
                elapsed_bound += int(args[1].removeprefix("--kill-after=").removesuffix("s"))
                elapsed_bound += int(args[2].removesuffix("s"))
            elif args[0] in ("sleep", "flock"):
                elapsed_bound += int(args[-2] if args[0] == "flock" else args[1])
        self.assertLess(elapsed_bound, unit_limit)

    def test_unchanged_marker_is_removed_when_contended_lock_releases(self):
        with (self.state / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            check = self.start_check()
            self.wait_for_lock_attempt(check)
            self.assertTrue(self.marker.exists())
        self.assert_disabled(self.finish_check(check))

    def test_replacement_under_contended_lock_is_preserved(self):
        with (self.state / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            check = self.start_check()
            self.wait_for_lock_attempt(check)
            replacement = self.control / "PUBLIC_ENABLED.next"
            replacement.write_bytes(self.marker.read_bytes())
            identity = replacement.stat().st_ino
            replacement.replace(self.marker)
        status, stderr = self.finish_check(check)
        self.assertEqual(status, 0, stderr)
        self.assertIn("marker changed", stderr)
        self.assertEqual(self.marker.stat().st_ino, identity)
        self.assertEqual(self.marker.read_text(), "enabled-v1\n")

    def test_lock_timeout_reports_failure_then_next_check_can_disable(self):
        with (self.state / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            status, stderr = self.run_check()
            self.assertEqual(status, 1, stderr)
            self.assertIn("could not acquire control.lock", stderr)
            self.assertTrue(self.marker.exists())
        self.assert_disabled(self.run_check())
