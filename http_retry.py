"""Повтор GET-запросов к BingX при лимите «100410 — попробуйте позже» (HTTP 200 + JSON {"code":100410}).

Только чтение (GET). До len(delays)=3 повторов с паузами 1/2/4 с (+ случайный джиттер до +30%). Общий бюджет ожидания на запуск
(max_total_sleep_s) ограничивает суммарное время сна, чтобы запуск оставался в пределах 15-минутного цикла. Если лимит не снят —
возвращается последний ответ как есть (парсеры сами решают, как обработать код)."""
import random
import threading
import time

RATE_LIMIT_CODES = ('100410',)
DELAYS = (1.0, 2.0, 4.0)
JITTER = 0.3
MAX_TOTAL_SLEEP_S = 120.0


class Stats:
    def __init__(self, max_total_sleep_s=MAX_TOTAL_SLEEP_S):
        self.lock = threading.Lock()
        self.max_total = float(max_total_sleep_s)
        self.retries = 0
        self.recovered = 0
        self.exhausted = 0
        self.slept = 0.0

    def take(self, seconds):
        """Резервирует время сна; False — бюджет исчерпан."""
        with self.lock:
            if self.slept + seconds > self.max_total:
                return False
            self.slept += seconds
            self.retries += 1
            return True

    def mark(self, key):
        with self.lock:
            setattr(self, key, getattr(self, key) + 1)

    def line(self):
        return f'bingx_retry: retries={self.retries} recovered={self.recovered} exhausted={self.exhausted} slept_s={self.slept:.1f}'


STATS = Stats()


def rate_limited(doc):
    return isinstance(doc, dict) and str(doc.get('code', '')) in RATE_LIMIT_CODES


def call_with_retry(call, delays=DELAYS, jitter=JITTER, sleep=None, rand=None, stats=None):
    """call() -> doc. Повторяет, пока ответ — лимит 100410, не более len(delays) раз и в пределах общего бюджета."""
    stats = stats or STATS
    sleep = sleep or time.sleep
    rand = rand or random.random
    doc = call()
    used = 0
    while rate_limited(doc):
        if used >= len(delays):
            stats.mark('exhausted')
            return doc
        pause = delays[used] * (1 + jitter * rand())
        if not stats.take(pause):
            stats.mark('exhausted')
            return doc
        sleep(pause)
        used += 1
        doc = call()
    if used:
        stats.mark('recovered')
    return doc
