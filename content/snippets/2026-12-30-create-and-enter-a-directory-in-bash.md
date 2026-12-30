# Create and enter a directory in Bash

_2026-12-30 · 11:50 Asia/Kolkata_

A tiny shell helper for the common make-a-folder-then-enter-it sequence. Quoting the argument keeps spaces working.

```bash
mkcd() {
  mkdir -p "$1" && cd "$1"
}

# usage: mkcd notes/2026
```
