# Chunk a list in Python

_2026-12-27 · 16:13 Asia/Kolkata_

A small generator that yields fixed-size slices. It works with any sliceable sequence and raises early on an invalid size.

```python
def chunked(items, size):
    if size < 1:
        raise ValueError("size must be positive")
    for start in range(0, len(items), size):
        yield items[start:start + size]


for group in chunked([1, 2, 3, 4, 5], 2):
    print(group)
```
