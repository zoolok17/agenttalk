# Package lock order

Audience: maintainers changing publication, store or lifecycle operations.
Acquire locks in increasing rank. Release them before calling an earlier rank.
Skipping ranks is allowed. Never fix an inversion by retrying while retaining
the later lock. Store locks are scoped to one authoritative store; operations
must not hold locks from two different stores at once.

| Rank | Lock / acquisition sites |
| --- | --- |
| 1 | Process-local outer guards: wrapper heartbeat stamp/stop, runtime state, gateway permits, watchdog PowerShell cache. These protect callbacks into store/host operations; store transactions do not call back to acquire these guards. |
| 2 | Gateway lifecycle local-map guard (released before taking its per-path mutex). |
| 3 | Gateway lifecycle per-path thread mutex, then its cross-process OS lock (`lifecycle_lock`, `ovh_gateway_service`). |
| 10 | Comprehension `scan.lock` (`comprehension/lock`, scan pipeline/publish). No store path acquires this lock while holding a store lock. |
| 20 | Assurance `coverage.lock`, held over coverage execution. |
| 30 | Assurance `coverage-handoff.lock`, coordinates scan release and gate commit. It may remain held after rank 20 is released; it never reacquires rank 20. |
| 40 | `supervisor-lifecycle.lock`: supervisor, lifecycle helpers, CLI launch/refresh, store instance management. |
| 50 | `powershell-host.lock`: supervisor lifecycle and watchdog host selection, and the read-only host check of `agenttalk doctor` (it takes no other ordered lock under it). |
| 60 | `supervisor.instance.lock` file family (legacy instance coordination). |
| 70 | `locks/lane-reset.lock`: lane delivery/reset. |
| 80 | `locks/lane-*.transaction.lock`: delivery, resume and recovery. |
| 90 | `state/lane-*.cleanup.lock`: serialized lane cleanup. |
| 95 | `state/*.unsent-drafts.lock`: serializes a seat's unsent draft state and notices. |
| 100 | `state/operation-publication.lock`: wrapper intent persistence and deduplicated send. |
| 110 | `.acceptance-write.lock`: all close writers, gate and knowledge writes, config transactions and administrative config/reset paths. |
| 120 | `closes/.*.lock`: per-close update. Nested successor creation is serialized by rank 110; same-ID reentry remains refused. |
| 130 | `config.lock`: roster, configuration, knowledge, gate CLI, lane state and wrapper policy/authority transactions. |
| 140 | Lane delivery `.worktree-integrity-secret.lock`: secret creation only; no callback into a store transaction. |
| 150 | Persistent retirement mutex: final send/requeue principal validation and remove/retire/rename/launch-request publication. |
| 160 | Persistent message-publication mutex: canonical bus write/order, wrapper replay and the record of a close by hand (`ack --to-request`). A dead-letter requeue also reads and writes its record (`dead-letter/<seat>/<id>.requeue-state`) and looks up one message by id here, just before publishing; the record and the lookup take no other lock. |
| 170 | `state/owed-action/ledger.lock`: obligation reducer/dispatch/recovery. |
| 180 | `state/owed-action/proof-health.lock`: proof health projection. |
| 190 | Per-agent lead-loop lease lock. Release may clear its waiting mirror. |
| 200 | Per-agent waiting lock. |
| 205 | `work-board-verify.lock`: one `board verify-merges` run at a time, held from the run's first read to its publish (Git probes included). It sits outside `state/`, so a reset cannot remove it mid-run. It may take only the rank-210 facts lock. |
| 210 | Per-agent awaiting locks and other independent leaf store locks, including `state/work-board-facts.lock` (one facts-file read and atomic replace). No lower-rank callback is allowed. |
| 220 | Process-local message-ID lock: updates timestamp/random ID state only. |
| 230 | Ownership generation OS guards used by marker acquisition/release; and underlying OS lock primitives. No application callback runs inside a marker's generation guard. |
| 240 | Process-local diagnostic leaves: wrapper log stream, web rate/timeline state. They perform local state or output operations without store transaction callbacks. |

Equal-rank families are not a license to nest independent keys. Existing nested
close IDs are safe because rank 110 serializes all close writers; same-key
non-reentrancy is still enforced by the underlying mutex. The acceptance outer
lock alone has explicit same-process/thread/store reentrancy. The coverage
handoff's non-LIFO release is intentional and does not reverse acquisition.

`lock_order.hold` checks every `Store._exclusive_lock` plus both persistent
retirement/message mutexes before an OS wait. Unknown store lock paths are leaf
rank 210, so they cannot silently acquire acceptance/config afterward. A new
non-leaf lock requires classification and an inventory/test update. Internal
generation guards are implementation leaves, not independent application
transaction locks. Retirement and message publication reuse that OS primitive
as persistent application mutexes and are therefore checked at ranks 150/160,
not as marker-generation leaves. The gateway and scan protocols have independent ownership
implementations; their callers are outer operations, never entered by store
transaction callbacks. Process-local guards likewise do not create a reverse
store-to-outer acquisition edge.

Gate, knowledge and signoff paths have no additional mutex: they use ranks
110/120/130 as appropriate. Lane integrity uses rank 140. Bus sends under a
config transaction can omit retirement because config already excludes roster
mutation; sends otherwise use retirement then publication. An opener also takes publication
once beforehand to take its first number and baseline, and releases it before queuing. Remove, retire,
rename and launch-request writes acquire config **before** retirement. This
preserves principal validation while allowing close publication to retain
acceptance and its ID lock through the release-barrier message.

Reset holds acceptance (110), then publication (160), from before its config read
through the new session and cursor writes. CLI reset first takes lane-reset (70).
A requeue keeps its recovery decision, record writes and publication inside
retirement (150), then publication (160); it always re-reads config there.
Reset never takes acceptance underneath publication. The persistent publication
mutex lives outside the folders reset clears. The list of acquisition sites per file is held by
`test_package_acquisition_site_inventory` (`tests/test_lock_order.py`). Among them are the host check in
`doctor.py` (rank 50), the unsent draft state in `wrapper/unsent_drafts.py` (rank 95), and the seat's rank 210
leaf lock in `wrapper/draft_proof.py` for reading and writing draft proof.
The draft proof caller holds no ordered lock.

Stop agents before reset: every sender waits for its publication hold, and a wait
longer than 10 seconds can fail at its final publication lock. Before it, an opener waits for
its first-number publication lock, and a send waits for retirement, for up to 60 seconds
if other turns finish; each otherwise stops after two quiet 10-second waits. A send
already holding a store lock keeps one wait.
A wrapper answer waits for `state/operation-publication.lock` in the same way; a
compaction batch and a compliance notice keep one wait there. A caller that stops a
child process at a fixed time sets `AGENTTALK_LOCK_WAIT_UNTIL` (seconds since 1970) for
it. Deliberate waits to take or release a store lock in that process stop at that time; slow filesystem calls can still take longer. If release cannot retake its guard in time, it logs the marker path and owner and leaves the marker for later cleanup.
There is no queue, so with eight senders that never pause and very slow turns, a send can still give up.
Wrapper operation sends and compaction batches can
also fail when releasing their `state/operation-publication.lock` marker, which reset moved aside.
Starting an agent with `agenttalk wrap` goes on with an interrupted reset. An older
reset writer that bypasses this barrier is outside the protection.

The acquisition-site census covers `store`, `close`, `cli`, `assurance`,
`attention`, `checkpoint`, `doctor`, `gates`, `knowledge`, `knowledge_pack`, `lanes`,
`lead_routine`, `lesson_context`, `onboarding`, `recovery`, `supervisor`,
`supervisor_lifecycle`, `work_board_facts`, `worktree_release`, `wrapper/loop`, `wrapper/obligations`,
`wrapper/turn_watchdog`, `wrapper/unsent_drafts` and `wrapper/draft_proof`. Other primitives found by the
package scan are the gateway lifecycle, comprehension scan and process-local
guards listed above. Exclusive creation of an evidence/temp file is not a
mutex and is not assigned a transaction rank.

The lane occupancy token (`lane-occupancy/lane-<id>.token`, #659) is not a lock in this order: both sides try once
and never wait (a shared hold by a `wrap --lane-id` session, an exclusive try by a cleanup or a `lane restamp`, made before or while it holds
`config.lock`), so it adds no rank and no edge. A cleanup or restamp that finds it held changes nothing.

Contention is separate from lock order. Lane worktree add/remove still executes
inside config/acceptance ownership. The per-command Git timeout is 30 seconds
in the lane CLI and 60 seconds in worktree release, plus process teardown.
Either can outlast another writer's 10-second wait. That writer fails with a
conflict without stealing locks or corrupting state and must retry after the
removal completes. One hold can span several Git commands (`lane abandon` runs
the removal, the read checks and the branch delete under one hold), so a hold can
exceed one command's timeout. Do not
run lane maintenance concurrently with the final publication when a first-try
success is required. Moving Git outside that transaction would need generation
revalidation and is deferred. No throughput or bounded wall-time guarantee is
claimed.
