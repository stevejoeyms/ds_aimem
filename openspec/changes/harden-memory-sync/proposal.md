# Proposal
## Why
T1 single-owner desktop. Field reports show leaked credential text, stalled model candidates, long mailbox backlogs and stale workers.
## What Changes
In scope are sanitized ingestion, opt-in quality decisions, bounded Outlook history, receipts and freshness diagnostics. Out of scope are automatic restarts, destructive historical scrubbing, portable distribution and shared users.
## Capabilities
### New Capabilities
None.
### Modified Capabilities
- `memory-core` protects new ledger writes and upgrades v4.
- `dsh-plugin` adds bounded history and worker status and extends sync promotion.
## Impact
SQLite additive v5, Python scheduler, MCP, Node sidebar. Keep existing host bridge and credentials.
