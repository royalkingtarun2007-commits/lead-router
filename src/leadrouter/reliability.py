"""Exponential-backoff retries and a dead-letter queue."""
import json, time


class RetryExhausted(Exception):
    def __init__(self, last, attempts):
        super().__init__(f"gave up after {attempts} attempts: {last}")
        self.last, self.attempts = last, attempts


def with_retries(fn, max_attempts=3, base_delay=0.5, sleep=False, on_retry=None, retry_on=(Exception,)):
    """Returns (result, retries_used). Raises RetryExhausted when all attempts fail."""
    last = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn(), attempt - 1
        except retry_on as e:
            last = e
            if attempt < max_attempts:
                delay = base_delay * (2 ** (attempt - 1))
                if on_retry:
                    on_retry(attempt, delay, e)
                if sleep:
                    time.sleep(delay)
    raise RetryExhausted(last, max_attempts)


class DeadLetterQueue:
    def __init__(self, store=None):
        self.items = []
        self.store = store

    def add(self, lead_id, step, error, payload, raw=None):
        item = {"lead_id": lead_id, "step": step, "error": str(error), "payload": payload}
        self.items.append(item)
        if self.store is not None:
            self.store.add_dlq(lead_id, step, error, payload, raw=raw)

    def save(self, path):
        items = self.store.list_dlq(include_resolved=True) if self.store is not None else self.items
        with open(path, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2)
