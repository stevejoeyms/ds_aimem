# Design
## Context
0.1.26 is the compatibility baseline. Field patches were generated against an older tree.
## Goals / Non-Goals
Keep quote validation, folder identity, external journal and manual review intact. No retroactive edits of user evidence.
## Decisions
Filter recognized secrets before ID computation and derived writes. Migrate by inspecting columns, reject newer schema, retain v4 backup. Limit q1 to model candidates and keep the 0.9 default because 49 observations cannot establish accuracy. Weak facts remain pending, outside active recall. Budget mail work at window boundaries. Retain prior mail receipt on passive sync. Compare frozen process code with disk on status reads.
## Risks / Trade-offs
Pattern detection is incomplete. COM calls cannot be preempted. Restore a stopped profile from backup for downgrade. Test with PYTHONPATH=src python -m unittest discover -s src/aimem/tests and from dsh-plugin with node --test and python -m unittest test_plugin_runtime. Windows Desktop and local BGE require separate live checks.

## Review of the field patch

- P0. The proposed scheduler could re-anchor an unscanned interval after failure. Keep the exact scanned interval, reject partial scans or failed ingestion, defer later work for that identity and advance only the completed prefix of each gap. Recheck late-arriving mail separately. The existing identity-bound history_from path uses the batch scheduler. Older unbound history_from uses its single-window compatibility path.
- P0. Candidate scoring in the notes touched non-model records and preview mutated expiry. Restrict decisions to model candidates, journal negative decisions and roll back on journal failure. q1 remains opt-in. Empty quality configuration retains 0.1.26 semantics for ordinary candidates. Redaction is a write boundary for excerpts and values, not a historic purge.
- P1. The field DDL added columns only on upgrade. Create them on fresh installs as well. Preserve a v4 snapshot and refuse future schemas. Old binaries cannot be made downgrade-safe from this repository revision.
- P1. Status compares a startup digest with installed code including the actual plugin directory. The admin process only reads that marker. Disablement of passive Outlook work retains the last real mail segment. The panel uses committed checkpoints rather than predicting completion from the planned window count.
- P2. Baseline SQLite repeat searches failed with an active cursor on Python 3.13. Avoid replacing live SQL functions. Isolate the plugin activity test from the owner's actual home.
