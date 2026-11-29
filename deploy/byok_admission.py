"""Fail-fast admission budget; no API keys, raw addresses, persistence, or queue."""
from collections import defaultdict, deque
from math import ceil
from threading import Lock
from time import monotonic


class Admission:
    def __init__(self, *, concurrent=2, network_starts=3, global_starts=12, window=60, clock=monotonic):
        if not 1 <= concurrent <= global_starts or not 1 <= network_starts <= global_starts or not 1 <= window <= 60:
            raise ValueError("Invalid admission limits")
        self.concurrent = concurrent
        self.network_starts = network_starts
        self.global_starts = global_starts
        self.window = window
        self.clock = clock
        self.active = 0
        self.fresh = deque()
        self.by_network = defaultdict(deque)
        self.lock = Lock()

    def admit(self, network):
        """Return (release_callback, None) or (None, rounded Retry-After seconds)."""
        with self.lock:
            now = self.clock()
            cutoff = now - self.window
            while self.fresh and self.fresh[0][0] <= cutoff:
                _, previous = self.fresh.popleft()
                group = self.by_network[previous]
                group.popleft()
                if not group:
                    del self.by_network[previous]
            group = self.by_network.get(network)
            delays = []
            if len(self.fresh) >= self.global_starts:
                delays.append(self.fresh[0][0] + self.window - now)
            if group is not None and len(group) >= self.network_starts:
                delays.append(group[0] + self.window - now)
            if self.active >= self.concurrent:
                delays.append(1)
            if delays:
                return None, max(1, min(self.window, ceil(max(delays))))
            self.active += 1
            self.fresh.append((now, network))
            self.by_network[network].append(now)
        released = False

        def release():
            nonlocal released
            with self.lock:
                if not released:
                    released = True
                    self.active -= 1

        return release, None
