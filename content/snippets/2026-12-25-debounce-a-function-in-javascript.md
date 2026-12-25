# Debounce a function in JavaScript

_2026-12-25 · 15:32 Asia/Kolkata_

The timer is reset on every call, so the wrapped function runs only after the caller pauses. Useful for search boxes and resize handlers.

```javascript
function debounce(fn, wait = 300) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

const onSearch = debounce((query) => console.log(query), 250);
```
