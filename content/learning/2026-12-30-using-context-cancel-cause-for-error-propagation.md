# Using context cancel cause for error propagation in Go

_2026-12-30 · 16:12 Asia/Kolkata_

Standard context cancellation in Go signals *when* an operation should stop, but it traditionally loses the *why*. Calling `ctx.Err()` after a context is cancelled returns either `context.Canceled` or `context.DeadlineExceeded`, which often forces upstream caller code to inspect separate channels or shared state to find the actual root failure.

Starting in Go 1.20, `context.WithCancelCause` solves this by allowing you to supply an explicit error when calling the cancel function. Later in the execution flow, calling `context.Cause(ctx)` retrieves the original error that triggered the shutdown.

This pattern is particularly clean for pipeline stages and background worker pools. When a single worker hits a non-retryable database error or parse failure, it can cancel the shared pipeline context with that specific error. The main coordinating goroutine can then inspect `context.Cause(ctx)` to log or return the true cause of the failure, rather than reporting a generic context cancellation.
