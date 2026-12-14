# Guided migration run

The console offers a server-owned migration run. This document does not
authorize or launch any VM operation; the operator starts each run explicitly.
Existing lifecycle guards remain authoritative.

## Operator flow

Configure the source, destination, consistency policy and guest preparation once.
Review the exact source/destination identity, network mapping and intended outcome
before Start. The server advances mechanical stages automatically and displays
their durable checkpoints. Closing the tab does not stop a running operation.

Where ordinary sign-in or application correctness cannot be established by a
configured check, pause with one clear validation form. Its primary action is
**Confirm checks and continue**. The server then performs any required test stop,
records the scoped attestations and advances. The operator should never need to
discover a separate Stop button to enable validation.

Choose the downtime policy before starting:

- Complete migration with source downtime and cutover authorized at Start.
- Prepare and test automatically, then authorize downtime once at the cutover gate.

Both choices finish with verified destination activation and record closure.
Network scope is selected separately; unqualified profiles remain restricted to
isolated runs. An isolated run does not automatically roll back.

Keep live guest/workload verification distinct from permission to perform future
work. Upfront authorization cannot attest that a not-yet-booted image has passed.
Never silently select crash consistency after an application-consistency failure.

## Server ownership and recovery

Persist an immutable run plan, captured environment, run identity, stage cursor,
each stage's job identity and the operator's scoped approvals. Stage actions use
the existing controller, identity checks, ownership checks, disk verification,
CLI receipts and source-task receipts. Source capture, ordinary sync and final
sync need distinct job identities: their task nonces and sync-input records must
not collide inside a shared journal.

Journal stage intent before dispatch. Advance only after the stage's durable
success result and required postcondition. Failed or interrupted operations stop
the run; ambiguous writes are inspected and never automatically repeated. A
service restart exposes interrupted execution and its exact stage. A validation
pause is durable and does not hold a worker thread open.

Use the existing request-ID contract for Start and Continue so a repeated click
or lost HTTP response returns the same run/continuation. Reject concurrent manual
mutations against a run-owned migration. Read-only inspection remains available.
Recheck recorded environment and migration identity before a continuation.

## Presentation

One primary action per run state: Start, Confirm checks and continue, inspect a
blocker, or view the completion report. Show the current stage, elapsed time,
completed checkpoints and the next genuine operator decision. Keep individual
stage controls under advanced operations for migrations without an active run.
An old unrelated successful job must not look like the current run completed.

## Acceptance checks

- A new run advances from preflight through verified baseline and isolated boot
  without individual stage clicks.
- Continuing guest validation stops the isolated clone before marking it tested.
- Closing/reopening the UI preserves progress and a waiting validation checkpoint.
- Duplicate Start/Continue requests do not create duplicate stage jobs.
- A failing preflight, failed capture, unknown CLI result or failed identity check
  prevents subsequent stages and exposes a concrete blocker.
- Cutover respects the selected downtime authorization boundary and still verifies
  source-off before final synchronization and destination activation.
- No generated input fabricates guest/workload validation or production qualification.
- An existing SEEDED record is adopted without repeating baseline capture or seed.
- Final completion retains recovery material. Automatic rollback is not part of
  the guided completion plan.

## Current recovery limits

A failed or interrupted run blocks additional mutations. Inspect the owning run,
then explicitly resume only when the retained child receipts permit it. Successful
child receipts are consumed without repeating their operations. Unknown CLI
results and orphan stage intents remain blocked. Terminal source failures and
completed stages whose postcondition failed require corrective investigation;
the console does not discard them or silently construct a replacement plan.

Windows inspection still requires a working guest agent and prepared drivers.
Guest setup/driver failures pause progress for correction; no automatic Sysprep,
identity reset, driver choice or production qualification is introduced.

Existing SEEDED migrations can start a guided continuation. This adopts the live
owned destination and keeps the baseline. A source already off can remain off
through authorization and final synchronization; it is never restarted merely
to shut it down again.
