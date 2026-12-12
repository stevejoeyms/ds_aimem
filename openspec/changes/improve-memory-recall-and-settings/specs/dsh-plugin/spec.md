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
