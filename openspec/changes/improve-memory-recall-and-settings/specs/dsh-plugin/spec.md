## ADDED Requirements
### Requirement: Historical context and preference boundaries
The plugin MUST treat recalled history as evidence and restrict automatic preference injection to explicit global long-term language, verbosity and answer order.
#### Scenario: Project-specific language
- **WHEN** a user prefers English for one project
- **THEN** the statement remains searchable without changing the global language
#### Scenario: Withdrawn conclusion
- **WHEN** a conclusion is withdrawn and indexes are rebuilt
- **THEN** it cannot return as active or affect the preference snapshot

### Requirement: Settings continuity
The simplified panel MUST preserve configuration controls, explicit consent, diagnostics and non-mail sync.
#### Scenario: Change only the model
- **WHEN** the user pins a model without editing source grants
- **THEN** existing grants remain unchanged
#### Scenario: No Outlook grant
- **WHEN** the user requests incremental sync without Outlook authorization
- **THEN** eligible local sessions sync without accessing Outlook

### Requirement: Evaluated recall ranking
The plugin MUST compare time and project ranking with the original retrieval baseline before enabling changes.
#### Scenario: Missing context
- **WHEN** a query has no reliable project or temporal signal
- **THEN** the original ranking remains available without narrowing the allowed search scope

### Requirement: Cross-session continuity without repeated setup
The plugin MUST support resuming a known topic using minimal cues, applying only explicit global style preferences and grounding historical claims in relevant prior messages.
#### Scenario: Follow-up without a repeated brief
- **WHEN** a new conversation refers to a prior choice using a topic and asks why it changed
- **THEN** retrieval surfaces the relevant dated evidence and source locator, distinguishes proposals from decisions and avoids asking for the full background again
#### Scenario: Missing or ambiguous history
- **WHEN** the only available excerpt omits the reason or several projects fit
- **THEN** the answer identifies the gap and asks only for the missing clue without inventing a reason

### Requirement: Portable historical evidence with measured storage cost
The plugin MUST allow authorized retained text to be recalled independently of the current source path, with attribution and without expanding model access. Storage growth MUST be evaluated against the excerpt baseline before rollout.
#### Scenario: A source moves and the old path is reused
- **WHEN** a retained conversation moves and a different file takes its original path
- **THEN** a follow-up can retrieve the original long message ending and adjacent exchange with correct speaker attribution and provenance
#### Scenario: Repeated import after a rename
- **WHEN** unchanged content is imported again under a new path
- **THEN** the same full text is not stored twice and the original source remains traceable

### Requirement: Background model privacy
AIMem MUST protect both fact and relationship summaries before sending any authorized evidence to a model and keep exact quote validation.
#### Scenario: AC-M1 Background intake and retry
- **WHEN** authorized DSH history includes the eight synthetic privacy categories and extraction runs through the selected, pinned or direct model
- **THEN** every request MUST omit the original identifiers, distinguish different phone values and preserve relevant business text in the protected quote view. A masking failure MUST send zero requests and cannot be recorded as successful extraction.

### Requirement: Retained context and deletion
The plugin MUST isolate retained assistant proposals from user decisions and enforce visibility on all retrieval paths.
#### Scenario: AC-M2 Purged evidence
- **WHEN** eligible chat evidence is purged and an older snapshot is restored or the same source is replayed
- **THEN** the pruned user message and attached response MUST stay absent from history recall, without deleting unrelated ledger conclusions.
#### Scenario: AC-M3 Scoped ordering
- **WHEN** retrieved results involve homonymous projects and the full project path or an explicit date is available
- **THEN** matching evidence SHALL take priority among eligible candidates, with stable ordering for missing or ambiguous signals and no extra access.
