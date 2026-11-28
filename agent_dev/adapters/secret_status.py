"""Cached "some registered value cannot be read" warning for screens (D-20).

Kept apart from ``secrets`` so the stores that change values can clear it without importing
the module that reads them.
"""

import threading

TTL = 30.0
cache: dict = {}
lock = threading.Lock()
running: dict = {}  # project -> token of the check that is running for it
generation = [0]  # bumped by forget_status: a refresh that started earlier never stores its answer


def forget_status():
    """Drop cached warnings, e.g. after a value was entered again."""
    with lock:
        cache.clear()
        running.clear()
        generation[0] += 1
