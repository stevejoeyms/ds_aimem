# Tasks: AIMEM Sidebar Panel and One-Click Digest Entries

## 1. Implementation Tasks

- [x] **1.1 Client panel**: Rewrite `dsh-plugin/client.cjs` with `React.createElement` only; register `sidebar.panellist` (`id=aimem`) and `main` (`key=aimem`); keep the `@aimem` input source; remove the `/` source and document chunks.
- [x] **1.2 Host admin service**: Add `dsh-plugin/aimem-admin.js` (`AimemAdmin extends TypertRemoteService`, namespace `aimem`, method `admin`) with owner auth, single-flight, and a bounded Python runner.
- [x] **1.3 Python admin**: Add `admin_status()` (read-only SQLite) and `admin_set_llm()` (validated config write) plus `admin-status` / `admin-set-llm` dispatch to `dsh-plugin/plugin_runtime.py`.
- [x] **1.4 Guided LLM tool**: Add `configure_llm` MCP tool and make `aimem.llm._dsh_home()` honor `DSH_HOME` for portable profiles.
- [x] **1.5 Wire and package**: Register the admin service in `index.js`; bump `package.json` to 0.1.23; drop removed files from `files`; extend `dsh.client.inject` with workspace/layout/locale/connection; update `README.md`.
- [x] **1.6 Remove slash UI**: Delete `client.document-panel.js`, `document-panel.cjs`, `document-panel-host.js`; keep the document worker/CLI behind conversation-driven tools.
- [x] **1.7 Rebuild and stage**: Produce `local-aimem-memory-0.1.23.tgz`, verify SHA-256, install into the isolated profile, and refresh the distribution payload.

## 2. Adversarial Test Matrix (3–8 Cases)

1. **Seed-table violation**: load `client.cjs` with a require that throws on anything but `react`; `apply()` MUST register both slots and request no `htm`.
2. **Non-owner admin**: call `aimem/admin` with a guest principal; MUST return `forbidden` and MUST NOT spawn Python.
3. **Invalid LLM payload**: enabled without model, unsupported source, threshold > 1, non-boolean enabled; each MUST be rejected without writing config.
4. **Read-only status on missing DB**: point `AIMEM_HOME` at an empty directory; `admin-status` MUST return `db:false` and MUST NOT create `memory.db`.
5. **Status is side-effect free**: call `admin-status` on a populated home; row counts and receipt MUST be unchanged and no lock file MUST appear.
6. **No implicit send**: click both digest buttons; `startSession` receives the prompt and `whenDraftExists:'replace'`, and no submit/click path runs.
7. **Secret non-disclosure**: after `saveLlm` with an API key, `status` MUST return `has_api_key:true` and MUST NOT contain the key value.
8. **Slash removal**: the client registers exactly one input source (`@`), and the packaged files contain no `client.document-panel.js` / `document-panel-host.js`.

All eight cases are covered by `dsh-plugin/client.test.cjs`, `dsh-plugin/aimem-admin.test.cjs`, and `dsh-plugin/test_plugin_runtime.py::AdminConfigTest`.

## 3. Verification Gates

### Stage 1 — Cross-Platform Core Gate
- `node --check dsh-plugin/client.cjs`, `aimem-admin.js`, `index.js`.
- Seed-table panel render test (react + react-test-renderer): both slots, status cards, save payload, both digest buttons.
- Admin handler test: owner auth, validation matrix, single-flight.
- `python -m py_compile dsh-plugin/plugin_runtime.py` and `admin-status` / `admin-set-llm` round-trip + rejection matrix.
- `openspec validate aimem-sidebar-digest-panel --strict`.

### Stage 2 — Windows / DSH / Local-BGE Gate
- Install the 0.1.23 tgz into an isolated DSH profile with `--offline --ignore-scripts`; host activation succeeds.
- Real `aimem/admin status` and `saveLlm` through the plugin host against the Windows aimem home.
- Restart the Desktop app and confirm the left-sidebar “本地记忆” entry and panel; click both digest entries and confirm the new-session draft.
- Confirm `@aimem` still completes and `/` no longer offers a document panel.

## 4. Verification Record

**Environment**: Windows x64, DSH Desktop `0.2.2-rc.5`, bundled Python 3.12.14, isolated profile `C:\\dshpkg\\plugin-lab`, DSH Home `DSH_HOME=C:\\dshpkg\\plugin-lab`, `AIMEM_HOME=C:\\dshpkg\\plugin-lab\\aimem`.

**Stage 1**
- `node --test client.test.cjs aimem-admin.test.cjs index.test.mjs`: 11 pass, 1 skip (packaged-runner case).
- `AIMEM_PACKAGED_ROOT=<build tree> node --test aimem-admin.test.cjs`: 4/4 pass, including the real Python runner.
- `python -m unittest test_plugin_runtime -q`: 24 tests OK.
- `openspec validate aimem-sidebar-digest-panel --strict`: valid.

**Stage 2**
- Artifact: `local-aimem-memory-0.1.23.tgz`, 77,036,786 bytes, SHA-256 `7B50B34703C7A60309388EEBC6F6DDD84366637A847D49A6577DB34D48588C95`.
- Installed with `dsh plugin --profile desktop add ... --offline --ignore-scripts`: `@local/aimem-memory 0.1.23`.
- Installed `admin-status`: `active=2, evidence=2, embedded_active=2, db=true, version=0.1.23`.
- Real Desktop UI (CDP + Playwright): sidebar entry “本地记忆” visible; panel shows 结论记忆 2 / 证据 2 / 向量覆盖 2/2 / 邮件未授权 / 待裁决 0; LLM form and both digest buttons render.
- 初始化消化: opens a new conversation and fills the editor with the full four-question interview prompt, including the live status snapshot; it is not auto-sent.
- 增量消化: opens a new conversation and fills the editor with the incremental prompt (`sync_now(include_outlook=true)`, one retry, count-only report).
- `/aimem`: no `aimem-documents` candidate (removed); `@aimem`: candidate still appears.

**Independent 1+1 review (2026-12-10)**

- Reviewer verdict was CHANGES REQUIRED with two P1 defects; both are fixed and covered by regression tests.
- P1-1: `admin_set_llm` used `Config.save()`, materializing 9 default sources and flipping the "prepared" check. Fixed by patching raw `config.json` only (atomic replace) and by keying `load_local()` on an explicit `sources` map. Test asserts the saved file contains only `llm` + `auto_promote_threshold` and `load_local()` stays at `dsh`.
- P1-2: the DSH-only checkbox rendered checked for an empty allowlist and saved `[]` silently. Fixed: `allowDsh` is true only when `allowed_sources` includes `dsh`; an unchecked box shows "no source may be sent" and a round-trip test covers `[]`.
- Also fixed: post-await owner re-check, localized RPC errors, threshold empty validation, guard against double digest clicks, status reuses the Outlook grant helpers, and the initialize prompt shows both `--recent-only` and `--history-from`.
- Gates re-run: Node 11 pass + 1 skip; Python 24 OK; OpenSpec strict valid.

**Limitations**
- Real Outlook/LLM extraction was not exercised in this change; those paths are unchanged.
- The skipped Stage 1 runner case is intentionally run only with `AIMEM_PACKAGED_ROOT`, because the repo's `dsh-plugin` lacks the packaged `vendor/` and `src/` siblings.
