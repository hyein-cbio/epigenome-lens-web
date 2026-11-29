import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy'))
from byok_admission import Admission


class AdmissionTest(unittest.TestCase):
    def test_per_network_limit_global_limit_and_expiry(self):
        now = [0.0]
        admission = Admission(concurrent=2, network_starts=2, global_starts=3, window=60, clock=lambda: now[0])
        for network in ('a', 'a', 'b'):
            r, retry = admission.admit(network)
            self.assertIsNone(retry)
            r()
            r()  # a repeated release never frees somebody else's slot
        self.assertEqual(admission.admit('a'), (None, 60))
        self.assertEqual(admission.admit('c'), (None, 60))
        now[0] = 60
        release, retry = admission.admit('c')
        self.assertIsNone(retry)
        self.assertEqual(set(admission.by_network), {'c'})
        release()
        self.assertEqual(admission.active, 0)

    def test_held_slots_fail_fast_without_requiring_same_network(self):
        admission = Admission(concurrent=2)
        start = Barrier(10)
        joined = Barrier(10)

        def worker(i):
            start.wait(timeout=5)
            release, retry = admission.admit(str(i))
            joined.wait(timeout=5)
            if release:
                release()
            return retry

        with ThreadPoolExecutor(max_workers=10) as pool:
            out = list(pool.map(worker, range(10)))
        self.assertEqual(out.count(None), 2)
        self.assertEqual(out.count(1), 8)
        self.assertEqual(admission.active, 0)
        self.assertEqual(len(admission.fresh), 2)


if __name__ == '__main__':
    unittest.main()
