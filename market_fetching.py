"""Bounded public-data downloads. Only network work runs on worker threads."""
import threading
import time
import urllib.error
import urllib.request
import json
from concurrent.futures import ThreadPoolExecutor


def request_json(request, attempts=3):
    """Retry transient GET transport failures while keeping TLS verification."""
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=13) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            retryable = error.code in (429, 500, 502, 503, 504)
            if not retryable or request.get_method() != 'GET' or attempt == attempts-1:
                raise
            try:
                retry_after = int(error.headers.get('Retry-After', '0'))
            except (ValueError, AttributeError):
                retry_after = 0
            delay = min(30, max(2**attempt, retry_after))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if request.get_method() != 'GET' or attempt == attempts-1:
                raise
            delay = 2**attempt
        time.sleep(delay)


class RequestPacer:
    def __init__(self, interval=1.05):
        self.interval = interval
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            while self._next > time.monotonic():
                time.sleep(max(0., self._next - time.monotonic()))
            self._next = time.monotonic() + self.interval


def fetch_market(symbols, frames, fetch, now_ms):
    jobs = [(symbol, frame) for symbol in symbols for frame in frames]
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {key: pool.submit(fetch, *key, now_ms) for key in jobs}
        # Preserve the existing strategy evaluation order and frozen cutoff.
        return {key: future.result() for key, future in futures.items()}
