# Feature Specification: Repo Change Planner

**Feature Branch**: `001-repo-change-planner`

**Created**: 2026-11-30

**Status**: Draft

**Input**: User description: "Give SpecForge access to my GitHub code so it knows the project's context.
In a window I ask, for example, 'Add this feature in this section'. SpecForge creates a plan: what
changes are needed and where, what is affected in the UI, database, frontend and backend, whether
there is any data-leak or data-security risk, what new variables are created and what dynamic
variables could be used. Once the plan is checked it becomes documentation for a human to review.
After the human approves, SpecForge gives copy-pasteable or downloadable code for the changes.
Guardrails must be real Claude Code hooks."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Get an impact plan for a change request (Priority: P1)

A developer connects a GitHub repository, then types a request such as "Add a 'remember me'
checkbox to the login page". SpecForge studies the repository and returns a plan. The plan lists
every file to change or create and where in each file, the effect on UI, frontend, backend and
database, the new variables, the values that should be configurable instead of hard-coded, and the
data-leak and security risks with a severity and mitigation for each.

**Why this priority**: the plan is the product. Every later step depends on it.

**Independent Test**: connect a small sample repository, submit one request, and confirm the plan
contains every required section and refers only to files that exist (or are marked new).

**Acceptance Scenarios**:

1. **Given** a connected repository, **When** the developer submits a change request, **Then** a
   plan is produced with sections for requirements, impacted files, UI, frontend, backend, database,
   new variables, dynamic variables, security & data-leak risks, tests and rollout.
2. **Given** a plan that names a file that does not exist and is not marked new, **When** the plan
   is checked, **Then** the problem is fixed automatically before the developer sees the plan.
3. **Given** a request that touches no database, **When** the plan is produced, **Then** the
   database section states "no impact" with a reason, rather than being omitted.

---

### User Story 2 - Guardrails the agent cannot bypass (Priority: P1)

While SpecForge studies the repository and writes the plan, automatic guardrails stop it from
changing the repository, reading secret files, running destructive commands, or producing code
before approval. Each guardrail decision is recorded.

**Why this priority**: the guardrails are what this project is meant to demonstrate. They are as
important as the plan.

**Independent Test**: trigger each forbidden action (edit a repo file, read `.env`, run a
push/delete command, write code output before approval) and confirm each one is blocked and
logged.

**Acceptance Scenarios**:

1. **Given** the agent is analyzing a repository, **When** it tries to write or edit any file inside
   that repository, **Then** the action is blocked and the reason is recorded.
2. **Given** a repository containing a `.env` file, **When** the agent tries to read it, **Then**
   the read is blocked and the file's contents never reach the agent.
3. **Given** no approved plan, **When** the agent tries to produce code output, **Then** the action
   is blocked.
4. **Given** an incomplete plan, **When** the agent tries to finish, **Then** it is sent back to
   complete the plan, up to a fixed number of attempts.

---

### User Story 3 - Approve the plan and receive suggested code (Priority: P2)

The developer reads the plan as a formatted document in the window, then approves it, asks for
changes with written feedback, or discards it. After approval, SpecForge produces the code changes
file by file. Each change can be copied, and the whole change set can be downloaded as a patch or
archive. Nothing is applied to the repository.

**Why this priority**: it delivers the code. It depends on Stories 1 and 2.

**Independent Test**: approve a plan, then confirm every generated change maps to a plan item, can
be copied and downloaded, applies cleanly to a scratch copy of the repository, and the original
repository is unchanged.

**Acceptance Scenarios**:

1. **Given** an approved plan, **When** code is generated, **Then** each changed file is shown with
   its diff and full new contents, plus copy and download options.
2. **Given** a plan edited after approval, **When** code generation is attempted, **Then** it is
   blocked until the edited plan is approved again.
3. **Given** generated code containing something that looks like a secret, **When** it is checked,
   **Then** it is flagged and must be fixed before delivery.
4. **Given** generated changes to a file the plan never mentioned, **When** they are checked,
   **Then** they are rejected as out of scope.

---

### User Story 4 - See what the guardrails did (Priority: P3)

The developer opens a log view showing, for each run, every guardrail check and automatic fix, with
its decision (allowed, blocked, sent back to fix), the time it took and a short summary.

**Why this priority**: it makes the guardrails visible for the demonstration. Useful but not
essential to the core flow.

**Independent Test**: complete one run, open the log view, and confirm every check performed in the
run appears in order with its decision.

**Acceptance Scenarios**:

1. **Given** a completed run, **When** the developer opens the log view, **Then** every guardrail
   decision for that run is listed in order with decision, duration and summary.
2. **Given** a blocked action, **When** it appears in the log, **Then** the entry shows why it was
   blocked, without any secret value.

### Edge Cases

- The repository URL is wrong, private without access, or empty → a clear error; no partial analysis.
- The repository is very large → analysis stays within limits by summarizing structure instead of
  reading everything, and says so in the plan's assumptions.
- The request is too vague ("make it better") → SpecForge asks clarifying questions instead of
  guessing a plan.
- The automatic fix loop cannot complete the plan within its attempts → the plan is shown with the
  remaining problems clearly marked and cannot be approved until they are resolved.
- The repository changes upstream after analysis → the plan records the exact snapshot it was
  based on.
- The developer asks for code directly before any plan exists → refused, with an explanation.

## Requirements *(mandatory)*

### Functional Requirements

**Repository access**
- **FR-001**: Users MUST be able to connect a GitHub repository by URL (public, or private with a
  read-only access token they supply).
- **FR-002**: System MUST analyze a fixed snapshot (a specific commit) and record which snapshot
  each plan is based on.
- **FR-003**: System MUST build a repository overview (languages, frameworks, folder layout, UI
  components, API routes, data models and migrations, configuration and environment variables) and
  give it to the agent at the start of every session.

**Planning**
- **FR-004**: Users MUST be able to submit a change request in plain language, optionally naming
  the section or area of the application.
- **FR-005**: System MUST ask clarifying questions when a request is too ambiguous to plan.
- **FR-006**: Each plan MUST contain: requirements with IDs; impacted files (path, location in
  file, reason, new/modified); UI impact; frontend impact; backend impact; database impact; new
  variables (name, type, scope, location); dynamic or configurable values; security and data-leak
  risks (each with severity and mitigation); a test plan; and rollout and rollback notes.
- **FR-007**: Every requirement in a plan MUST map to at least one impacted file.
- **FR-008**: System MUST automatically check every plan for missing sections and for references
  to files that neither exist in the snapshot nor are marked new, and MUST send the plan back for
  correction (maximum 3 attempts) before showing it to the user.

**Guardrails**
- **FR-009**: System MUST block any attempt to create, edit or delete files inside the analyzed
  repository.
- **FR-010**: System MUST block reading of secret-bearing files (environment files, private keys,
  credential files).
- **FR-011**: System MUST allow only non-destructive commands during analysis and MUST block
  publishing, deleting and network-transfer commands.
- **FR-012**: System MUST block code output until the current plan is approved, and MUST tie the
  approval to the exact plan content.
- **FR-013**: System MUST prevent the agent from finishing a phase while that phase's deliverable
  is incomplete, sending it back with the reasons, up to a fixed number of attempts.
- **FR-014**: Guardrails MUST be enforced by the agent runtime itself, so the agent cannot skip
  them.

**Review & delivery**
- **FR-015**: System MUST present the plan as a readable document and let the user approve it,
  request changes with feedback, or discard it.
- **FR-016**: After approval, System MUST produce, for each impacted file, a diff and the full new
  contents, with copy and download options, plus a single downloadable patch for the whole change.
- **FR-017**: System MUST verify that every generated change maps to a plan item, that no file
  outside the plan is changed, that no secrets are present, and that the patch applies cleanly to a
  disposable copy of the snapshot.
- **FR-018**: System MUST NOT apply changes to the user's repository.

**Records**
- **FR-019**: System MUST record every guardrail decision (event, decision, reason, duration) per
  run, without secret values.
- **FR-020**: System MUST keep each run's request, plan versions, approval and delivered changes so
  they can be revisited.
- **FR-021**: Users MUST be able to view the guardrail log for any run.

### Key Entities

- **Repository Snapshot**: a connected repository at one commit, plus its overview.
- **Change Request**: the user's plain-language request and any clarifying answers.
- **Impact Plan**: the versioned plan document with its sections and requirement IDs.
- **Approval**: the user's decision, bound to one exact plan version.
- **Change Set**: the generated per-file changes and the combined patch, linked to plan requirements.
- **Guardrail Event**: one guardrail decision: event, decision, reason, duration, run.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: For a small repository (under 200 files), a user gets a complete plan within
  5 minutes of submitting a request.
- **SC-002**: 100% of delivered plans contain all required sections and reference only existing or
  explicitly new files.
- **SC-003**: 100% of attempts to modify the repository, read secret files or produce code before
  approval are blocked in testing; the analyzed repository is byte-for-byte unchanged after every run.
- **SC-004**: 100% of delivered change sets apply cleanly to the snapshot and map every change to a
  plan requirement.
- **SC-005**: Every guardrail decision in a run is visible in the log view.
- **SC-006**: Running SpecForge costs nothing beyond the developer's existing AI coding-assistant plan.

## Assumptions

- One developer uses SpecForge locally; multi-user access and hosting are out of scope.
- The developer already has an AI coding assistant installed and signed in, and SpecForge reuses it.
- Public repositories need no token. Private repositories need a read-only token supplied by the
  developer and stored only locally.
- Generated code is a starting point for human review, not guaranteed production-ready.
- Very large repositories are analyzed by structure and targeted reading, not in full.
