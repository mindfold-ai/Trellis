# Task Lifecycle

This spec describes the retained legacy compatibility contract during
Issue #31's staged cutover. Fresh default native and other schema-2 Tasks use [Delivery Lifecycle](./delivery-lifecycle.md)
and the shipped public contract; they must not receive legacy status writes.

## Task Records

Under a retained undeclared legacy workflow, `task.py create` and explicit
legacy-compatible init/factories write the legacy task schema. Fresh no-flag
init uses schema 2; omitted create schema follows the installed validated
declaration as specified in Delivery Lifecycle. Task selection uses explicit
task arguments or a validated session binding. Legacy `task.py list` and context support status filtering and
project task inventory; the current session task is reported separately.

`task.py create --source-json` accepts `no_issue` (also the default) or an
Issue source with `exact_source` or `reference_only` disposition. The supplied
Issue source is preserved through create, read, session start, rename and
archive. `reference_only` records a relation to the Issue; it does not assert
complete delivery or authorize Issue closure. Creation performs no GitHub
closure action. Other dispositions remain readable in existing records but
are not accepted by this creator.

Creation preflight is read-only. Task-store initialization, including the
archive directory, occurs only after identity and target occupation checks
have passed. A rejected preflight must not leave new task-store/session data.

The outer Trellis workflow owns task creation, planning paths, context
manifests, artifact review, and activation. `trellis-brainstorm` can explore
requirements without a task. It writes to a caller-provided destination or
returns planning content in conversation.

## Session Binding

`resolve_active_task` returns the task path, source type, context key, stale
state, invocation root, repository common directory, task worktree root,
resolved task path, and error. Consumers use the validated absolute task path.
Git storage is `<git-common-dir>/trellis/sessions/<key>.json`, schema version 2,
with `schema_version`, stable `task_id`, and `lifecycle_generation`. Non-Git
projects use checkout-local storage with the same schema.

`task.json.id` is stable across rename and archive. The required
`lifecycle_generation` must be a non-negative integer and cannot be a boolean;
`children` must be a list and is the sole task-tree field. Records with
unsupported or missing fields, invalid field types, invalid source data, or
non-JSON metadata are rejected at every complete Python task-record read/write
boundary, as in Core. An existing invalid record cannot be overwritten with
new data. Identity occupation is a separate read projection: it consumes only
a safe locator and valid immutable TaskId, not source, generation, status or
other fields of an unrelated record. Create and lifecycle mutations reject
exact and Unicode case-fold TaskId collisions across active and archived tasks.
Valid historical ids remain reserved without exposing their metadata as current
lifecycle candidates. Session resolution identifies matching ids before strictly
validating selected records and generation; direct old/mixed/invalid-current
selection still rejects. Active bad JSON, unreadable metadata, non-object data
and missing/invalid ids block identity scanning with a concrete locator.
Unrelated directories without task.json retain evidence-only handling; archive
missing-data and conservative visible-name collision behavior remain unchanged.

Relocation of an actual Task v2 produced by
[formal predecessor conversion](./commands-maintain.md#formal-predecessor-archive-reactivation)
may exclude only its positively matched read-only schema1 predecessor from that
relocation's collision scan. Verify the current Task's public conversion
provenance and exact retained source snapshot against that archive. This is not
a general same-TaskId exception: create retains all historical reservations,
unrelated records still conflict, and the old archive remains immutable. Native
rename/archive/reopen regressions must use a real public conversion before
exercising this boundary.

Registered Git worktrees determine membership. Resolution requires one exact
TaskId and generation match. Missing, ambiguous, corrupt, or unsupported
bindings are stale and require an explicit `task.py start`; reads do not rewrite
them or infer a different session. Non-Git resolution is invocation-local.

Finish clears the selected session. Archive clears bindings matching the
archived TaskId and generation. Rename changes the directory, mutable name,
and TaskRef references while leaving session bytes, TaskId, and generation
unchanged. Lifecycle hooks run from the task worktree.

## Git Inventory with Prunable Registrations

### 1. Scope / Trigger

Apply when enumerating repository worktrees for Task/session resolution or
plan-2.0 migration preflight. Git
can retain an obsolete registration after its `.git` entry disappears while
the old directory still contains `.trellis`; that directory is not a live
registered execution workspace. Enumeration never prunes or repairs resources.

### 2. Signatures

`repository_facts(root)` reads `git worktree list --porcelain -z` and returns
the invocation root, common directory, Git root and eligible worktree roots.
Public `task.py current` and `get_context.py --mode continuation` retain their
existing output/error contracts. CLI `migration2.repository(cwd)` applies the
same live-root eligibility rule before exact workspace inventory validation.

### 3. Contracts

Parse complete NUL-separated porcelain records, including the record's
`prunable` field. Exclude only a non-invocation Git root whose record has that
explicit marker and whose `.git` entry is absent, using lexical existence so
dangling symlinks count as extant entries. Do not infer this from missing Task
data, a failed Git command or the presence/absence of `.trellis` alone.
Git-free fallback requires the actual Git diagnostic `not a git repository`
and no lexical `.git` entry in the invocation root or any ancestor; timeout,
other Git errors and dangling entries do not become Git-free installations.

### 4. Validation & Error Matrix

| Inventory/selection | Required behavior |
| --- | --- |
| Prunable sibling with absent `.git` | Exclude from live workspace discovery; retain all files and registration metadata. |
| Extant, corrupt, dangling or foreign `.git` | Keep ordinary membership/error validation; never skip it as a dead sibling. |
| Invocation Git root or failed Git query | Preserve strict validation/error; no best-effort inventory. |
| Selected Task/generation no longer resolves | Return the existing stale/error result; never infer another Task or normal `no_task`. |

### 5. Good / Base / Bad Cases

Good: a valid session still resolves across live sibling worktrees despite an
unrelated prunable residual directory. Base: ordinary one-worktree discovery is
unchanged. Bad: catching all Git errors and treating the session as task-free.

### 6. Tests Required

Use real Git worktrees and preserve an obsolete registration after removing
only its controlled fixture's Git entry. Assert exact Task/generation selection,
live sibling resolution, stale selected identity, corrupt/foreign entry errors,
Git-query failure, byte/mode preservation and unchanged registration inventory.
For migration, the same frozen caller plan must remain previewable after an
unrelated explicitly obsolete sibling appears, with zero preview writes.

### 7. Wrong vs Correct

Wrong: validate every raw path as live, or skip any path whose Git query fails.
Correct: filter the explicitly obsolete record under the closed conditions,
then strictly validate every remaining workspace and the exact selected Task.

## Resolution-local Git identity observations

### 1. Scope / Trigger

Native context, session and explicit Task resolution can enumerate many normal
registered worktrees. Reduce repeated Git process work without changing which
eligible workspaces must be validated.

### 2. Signatures

Keep the existing `repository_facts(root)`, `validate_workspace(root, facts)`,
`workspace_roots(facts)` and `resolve_task_identity(...)` calling contracts.
Private observation fields belong to one returned facts object, with compatible
defaults for existing internal construction. No public session/binding schema,
Task field, CLI flag or persistent cache is added.

### 3. Contracts

Combine toplevel/common-dir observations in one Git call where supported. Do
not require an existing HEAD for repository discovery. Reuse successful identity
observations only for the same normalized root within that resolution context;
a new resolution reads live facts again. Do not retain a process-global cache
or reuse a Task record as authority. Writers retain their existing preconditions.

Validate every eligible peer, including project-suffix containment, nearest
registered root and common-dir identity. Preserve the exact prunable and Git-free
rules above. Reusing observations does not authorize skipping a corrupt or
foreign peer, repairing metadata, or selecting another Task after failure.

The already required complete NUL-delimited worktree list may identify binding
branch candidates. Require one eligible candidate and independently verify its
actual branch before returning the selected Task workspace. Detached/unborn
repositories remain valid where the original entry does not require that branch.

### 4. Validation & Error Matrix

| Condition | Required behavior |
| --- | --- |
| Repeated root within the same resolution | Reuse its checked Git identity; preserve remaining filesystem checks. |
| New resolution after ordinary Git/branch state change | Reread facts; previous observations do not establish current authority. |
| Missing/invalid binding or no unique branch candidate | Preserve the existing binding/checkout refusal. |
| Candidate branch differs from its live checkout | Refuse selection; do not infer authority from topology alone. |
| Eligible corrupt/foreign peer or failed Git query | Preserve error rather than no-task or best-effort discovery. |

### 5. Good / Base / Bad Cases

Good: a large normal topology resolves the same exact Task with fewer Git
processes. Base: a newly initialized repository needs no HEAD to discover its
root. Bad: use a cached successful result after a later branch change.

### 6. Tests Required

Exercise actual native key-miss, cross-checkout binding and explicit Task
selection at small and representative multi-worktree scale. Count actual Git
calls as directed evidence and independently assert correct output/refusals.
Retain existing stale/generation, corrupt/foreign, prunable, Git-free and
session-isolation coverage. Check observation lifetime across separate calls
and shipped/dogfood byte parity. Wall time is local performance evidence, not
a universal latency assertion or a substitute for identity checks.

### 7. Wrong vs Correct

Wrong: return a bound workspace before validating other eligible peers, or skip
active identity resolution for `runtime-contract` to make it faster.

Correct: group/reuse necessary facts inside one resolution, validate the same
eligible peers and independently verify the selected branch.

## Archive and Paths

Archive stages only the selected task and its destination. User-owned task
content is retained. File operations validate project containment, symlinks,
and managed-file ownership before reads or mutations; a parent directory check
does not validate its children.

Use real Git worktrees and hook entry points to verify session resolution,
rename/archive, collisions, corruption, unregistration, and non-Git behavior.

## Current Record Boundary

### 1. Scope / Trigger

Apply this contract whenever Core or Python reads or writes a complete task
record, including the selected target of session resolution and lifecycle
mutation. An identity-only scan is not a complete record read and cannot confer
lifecycle or migration authority.

### 2. Signatures

- Core: `taskRecordSchema.parse(input)` and `writeTaskRecord(options)`.
- Python: `read_json_checked(path)` and `write_json(path, data)`.
- Python identity projection: `read_task_id_reservation(path)` returns
  `tuple[str | None, str | None]`, containing only a valid TaskId or a checked
  read reason. Invalid/missing id returns `invalid-task-id`; file, decoding,
  JSON and object failures retain their existing reasons. The caller validates
  path containment before reading. This projection does not accept a record
  for lifecycle use or migration disposition.

### 3. Contracts

Every field in `TASK_RECORD_FIELD_ORDER` is required. `branch` alone is
optional. `children` is the task-tree list; `source` is either `no_issue` or a
structured issue reference. `meta` is a JSON object. Both runtimes reject
unknown top-level fields and validate the same field types.

### 4. Validation & Error Matrix

| Input | Result |
| --- | --- |
| Current record | Read or write succeeds. |
| Missing, extra, or mistyped field | Read fails; an existing record is not overwritten. |
| Invalid source or non-JSON metadata | Read fails; an existing record is not overwritten. |
| Missing or mismatched session binding | Session-bound selection fails until an explicit start; an explicit task argument remains usable. |
| Unrelated record with valid id and invalid non-identity fields | Identity is reserved; it does not block a different current target. |
| Selected record with invalid non-identity fields | Strict selected-record read fails before lifecycle use. |
| Active missing/illegal id | Reservation returns `invalid-task-id`; consumer rejects with the record path. |

### 5. Good / Base / Bad Cases

- Good: a record from `task.py create` or `emptyTaskRecord` with current fields.
- Base: a valid record with no `branch`, no children, and `source.kind=no_issue`.
- Bad: a record missing `source` or carrying an unknown top-level field.
- Identity-only base: `{"id":"Old_Reserved","lifecycle_generation":1}`
  reserves `Old_Reserved` but cannot be selected as a current task.

### 6. Tests Required

Assert Core and Python acceptance of a complete record, rejection of missing
or extra fields, and byte-for-byte preservation when an invalid existing
record is passed to a writer. Exercise task selection and mutation with a
current record through the generated Python templates.
Use real registered sibling worktrees with mixed historical headers to verify
create/start/current, exact/casefold refusal and unchanged historical bytes/modes.
Changing only non-identity fields must preserve occupation results; selecting
that invalid record must fail. Bad-identity rejection must leave no new archive,
task or session directory. Retain independent migration regression coverage.

### 7. Wrong vs Correct

Wrong: fill absent fields while loading and continue with the modified record.
Correct: reject it at the read boundary and leave its bytes untouched.

Wrong: classify every historical header as a lifecycle candidate before comparing
its id with the requested identity.
Correct: use `read_task_id_reservation` for occupation; use `read_json_checked`
for the selected task before consuming generation or any other lifecycle field.

## Closed Legacy Guru Extensions

`isKnownLegacyTaskRecord` may recognize the historical Guru extension fields
`design_package`, `guru_chain`, `guru_gates`, `require_req_uc`,
`requirement_package`, `risk`, and `route` on legacy predecessor records.
Package paths `design_package` and `requirement_package` may be strings or null;
`guru_chain`, `risk` and `route` are strings, `require_req_uc` is boolean, and
`guru_gates` is a non-null object. This compatibility check only classifies
an old record for a reviewed migration disposition. It does not add these
fields to `taskRecordSchema`, current readers, session selection, or lifecycle
authority. Migration preserves the complete original bytes in its source
snapshot and makes a reviewed projection for current records.

During complete migration inventory, a recordless active evidence root may share
its visible basename with a record-bearing `history_only` archive in the same
workspace. Preserve both only when the archive TaskId matches the basename
after the existing date-prefix normalization. This admits no active authority
and does not permit malformed or record-bearing roots to claim the alias.

## Operation-local task creation

**Public API in `common`.** Inspect with `preflight_task_creation` or use
`with task_creation(...) as writer` for one full scan before allocation.

```python
def preflight_task_creation(repo_root, task_id, *, dir_name=None, task_ref=None) -> TaskPreflight: ...
def task_creation(repo_root, task_id, *, dir_name=None, task_ref=None): ...
# writer method
def create(target_checkout, *, title, description, slug, task_id, source=None,
           base_branch=None, schema_version=None, date_prefix=None, scope=None, no_start=False) -> Path: ...
```

**Boundary.** Inspection returns frozen facts. Context entry requires
`MM-DD-<slug>` or `.trellis/tasks/MM-DD-<slug>` with a valid date and a
nonblank, trimmed slug. Allocate and roll back within the caller’s transaction.
Match ID and directory (explicit date prefix or local date). Supply a nonblank
branch or omit it. The first attempt consumes the writer. Exit invalidates it.

Recheck only the registered target at the same Git common directory and
project suffix, or the original non-Git root. Return the absolute directory
after native record, PRD, applicable manifests, selection and hooks. See
[Task Records](#task-records) for schema and source. CLI slug checks stay local.

**Failures.** Catch `TaskCreationError` as `TaskIdentityError` or
`SessionBindingError`. Read `code`, `source` (argument, workspace, history),
and applicable `workspace`, `ref`, `path` directly.

| Input | Required check and signal |
| --- | --- |
| Live workspace, including detached, dirty, transformed and unborn checkouts | Read disk in sorted workspace order. Report active collisions before inspecting archives. Preserve exact/case-fold diagnostics, active `task_metadata_<reason>` errors and visible names for missing active or missing/unreadable archived metadata. |
| Storage | Allow external `.trellis` and tasks roots under `require_project_path`. Reject archive and month symlinks. Report escaping target, metadata or workflow links as `unsafe_path` at the offending path. |
| Requested target | Check path safety before occupancy, including empty directories. Report `task_ref_occupied` or `task_id_collision` before writing. |
| Branch tree | Reserve stringified, case-folded IDs including numbers. Ignore malformed JSON, BOM and invalid UTF-8. Report project-relative path and representative commit. Read metadata gitlinks with `git show`. |
| Missing or non-tree prefix | Skip expansion, including a submodule prefix. Validate commits and distinguish lost objects from absent paths. |
| Git failure, path violation or invalid active metadata | Abort before task or session writes. |

**Reuse.** Isolate Git directory, worktree, common directory and index variables.
Batch literal project prefixes for local and remote-tracking branch tips only.
Share each tree expansion and stream each metadata blob once per scan.
Read each checkout independently, including detached HEADs. Cancel queued
scans on error, join readers and discard observations before returning.

**Evidence.** Run `task-creation`, `git-objects`, `task-create-worktrees` and
`task-identity-source`. Check zero preflight writes, one scan through a new
checkout, rejected reuse and immediate CLI visibility. Five worktrees and
20 distinct tips yield 500 disk reads, two expansions and 100 blob reads.
