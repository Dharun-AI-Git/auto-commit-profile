# Understanding PostgreSQL Index Only Scans and Visibility Maps

_2026-12-28 · 17:45 Asia/Kolkata_

An index-only scan in PostgreSQL allows the database engine to return query results directly from an index without reading the underlying heap table pages. This significantly reduces disk I/O for read-heavy workloads where queries select only indexed columns.

However, PostgreSQL cannot always rely solely on the index due to how Multi-Version Concurrency Control (MVCC) works. Index tuples do not contain visibility metadata, such as transaction commit flags. To confirm whether a row version referenced by an index is visible to a given transaction, Postgres usually needs to check the corresponding heap page.

To bypass this overhead, PostgreSQL uses a data structure called the **Visibility Map**. This map tracks which heap pages contain tuples that are visible to all current and future transactions. When an index scan hits a page flagged as fully visible in the visibility map, Postgres skips fetching the heap page entirely.

If a table experiences heavy write activity and `autovacuum` falls behind, heap pages won't be marked as fully visible. As a result, the query planner may show an Index Only Scan in EXPLAIN output while still performing heap fetches for unverified pages. Regular vacuuming is essential to keep the visibility map fresh and maintain optimal read performance.
