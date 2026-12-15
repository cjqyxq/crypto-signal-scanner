"""向 BingX 重复 GET 请求，限制为“100410 - 稍后重试”（HTTP 200 + JSON {"code":100410}).

只读 (GET)。最多 len(delays)=3 次重复，暂停 1/2/4 秒（+ 随机抖动高达 +30%）。启动等待总预算
(max_total_sleep_s) 限制总睡眠时间以使启动保持在 15 分钟周期内。如果不解除限制 -
最后一个响应按原样返回（解析器自己决定如何处理代码）。"""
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
        """预留睡眠时间；错误——预算已用完。"""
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
    """调用() -> 文档。重复直到答案限制为 100410，不超过 len(delays) 次且在总预算之内。"""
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
