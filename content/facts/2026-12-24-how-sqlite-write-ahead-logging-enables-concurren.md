# How SQLite Write Ahead Logging Enables Concurrent Readers

_2026-12-24 · 11:39 Asia/Kolkata_

By default, SQLite uses a rollback journal for atomic transactions. During a write transaction in rollback mode, SQLite acquires an exclusive lock on the database file, blocking all concurrent read operations until the transaction finishes and the journal is cleaned up.

Enabling Write-Ahead Logging (WAL) mode fundamentally changes this concurrency model. Instead of modifying the main database file directly and saving undo logs in a rollback journal, SQLite appends new pages directly to a separate `.db-wal` file. Because writes occur strictly in the WAL file, readers can continue accessing the original database file uninterrupted.

When a reader starts a transaction in WAL mode, it takes a snapshot view of the database by recording the last valid commit frame in the WAL at that exact moment. The reader uses a shared memory index file (`.db-shm`) to locate the most recent version of any requested page up to its snapshot point, falling back to the main database file for unmodified pages. This design allows multiple readers to operate concurrently alongside a single active writer without lock contention.
