"""Minimal LRU cache backed by OrderedDict."""

from collections import OrderedDict


class LRUCache:
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._store: OrderedDict = OrderedDict()

    def get(self, key):
        if key not in self._store:
            return None
        return self._store[key]

    def put(self, key, value) -> None:
        if key in self._store:
            self._store[key] = value
            return
        if len(self._store) >= self.capacity:
            self._store.popitem(last=True)
        self._store[key] = value
