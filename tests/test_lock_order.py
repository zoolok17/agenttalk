"""The acceptance/bus lock order must reject inversions before waiting."""
import contextlib

import pytest

from agenttalk.store import Store


def test_retirement_cannot_nest_config(tmp_path):
    store = Store(tmp_path)
    store.init(["lead"])
    with store._retirement_lock():
        with pytest.raises(TimeoutError, match="lock order"):
            with store.config_lock(timeout=0.1):
                pass


@pytest.mark.parametrize("outer", [".acceptance-write.lock", "retirement"])
def test_reset_and_retry_publication_order(tmp_path, outer):
    store = Store(tmp_path)
    store.init(["lead"])
    with _take(store, outer), store._message_publication_lock(timeout=0.1):
        pass
    with store._message_publication_lock(timeout=0.1):
        with pytest.raises(TimeoutError, match="lock order"):
            with _take(store, outer):
                pass


# Concrete paths exercise the same classification as every production caller.
ORDERED_PATHS = [
    "assurance/coverage.lock", "assurance/coverage-handoff.lock",
    "supervisor-lifecycle.lock", "powershell-host.lock", "supervisor.instance.lock",
    "locks/lane-reset.lock", "locks/lane-one.transaction.lock", "state/lane-one.cleanup.lock",
    "state/operation-publication.lock", ".acceptance-write.lock", "closes/.attempt.lock",
    "config.lock", "lane-deliveries/.worktree-integrity-secret.lock", "retirement", "message-publication",
    "state/owed-action/ledger.lock", "state/owed-action/proof-health.lock",
    "state/lead.lead-loop-lease.lock", "state/lead.waiting.lock", "work-board-verify.lock",
    "state/awaiting/lead.lock",
]


def _take(store, path):
    if path == "retirement":
        return store._retirement_lock(timeout=0.1)
    if path == "message-publication":
        return store._message_publication_lock(timeout=0.1)
    return store._exclusive_lock(store.dir / path, timeout=0.1)


def test_total_store_lock_order(tmp_path):
    store = Store(tmp_path)
    store.init(["lead"])
    with contextlib.ExitStack() as stack:
        for path in ORDERED_PATHS:
            stack.enter_context(_take(store, path))


@pytest.mark.parametrize("index", range(1, len(ORDERED_PATHS)))
def test_reverse_store_lock_order_is_refused(tmp_path, index):
    store = Store(tmp_path)
    store.init(["lead"])
    with _take(store, ORDERED_PATHS[index]):
        with pytest.raises(TimeoutError, match="lock order"):
            with _take(store, ORDERED_PATHS[index - 1]):
                pass


def test_package_acquisition_site_inventory():
    """A new acquisition site requires a total-order review, not a silent leaf."""
    import ast
    from collections import Counter
    from pathlib import Path
    from agenttalk import store as module

    names = {"_exclusive_lock", "_retirement_lock", "_send_lock", "_message_publication_lock", "_config_lock",
             "config_lock", "_acceptance_writer_lock", "_supervisor_lifecycle_lock",
             "_powershell_selection_lock", "coverage_transaction_lock", "coverage_handoff_lock",
             "_waiting_lock", "_awaiting_lock", "_lead_loop_lease_lock",
             "_operation_lock", "_operation_turn"}  # #171: the two ways to take the operation lock (rank 100)
    found = Counter()
    root = Path(module.__file__).parent
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.Call):
                continue
            name = (node.func.attr if isinstance(node.func, ast.Attribute)
                    else node.func.id if isinstance(node.func, ast.Name) else "")
            if name in names:
                found[path.relative_to(root).as_posix()] += 1
            if name == "_exclusive_lock_unordered":
                assert path.name == "store.py", "bypassed lock rank check"
    # store.py 69 -> 70 (#728 item 2): reset takes publication (160) under acceptance (110),
    # before reading config and until the new session and cursors are written. Total: 215.
    # store.py 67 -> 69 (lead loop slice 1, design section 5): archive_messages_batched takes the publication lock
    # (rank 100) and then the message-publication mutex (rank 160), the order send_operation already uses.
    # lead_routine.py 2: the routine record's read-modify-write lock (a store lock path: a leaf, rank 210) and, for a
    # controller write, the lead-loop lease lock (rank 190) taken first and held through the write (fix round 3), so
    # the ownership check and the write are one step; 190 then 210 is the ascending order.
    # cli.py 31 -> 32 (#659): `lane gc --delete` holds the config lock (acceptance writer, then config) from its last
    # look at a lane until it has removed that lane's worktree and branch, so no lane writer gets in between. It holds
    # no other ordered lock then (the occupancy token is a non-waiting try, not a lock in this order) and lets go
    # before the next lane.
    # cli.py 32 -> 33 (#659): delivery teardown holds transaction (80) and cleanup (90), then takes
    # acceptance-writer (110) and config (130); the non-waiting occupancy claim adds no rank.
    # worktree_release.py 0 -> 1 (#659): release holds only non-waiting occupancy claims, then takes
    # acceptance-writer (110) and config (130) around the final activity check and removal.
    # cli.py 33 -> 34 (#672): `lane restamp` takes acceptance-writer (110) and config (130), then, inside them,
    # the non-waiting occupancy claim, which adds no rank; `lane abandon` takes them in the same order.
    # cli.py 34 -> 35 (#771): `_lane_finalize_delivery` reads the lane row as saved after publication (to build the
    # cleanup warning from it) under acceptance-writer (110) then config (130). The caller already holds the lane's
    # delivery transaction lock (80), and nothing else is held: the cleanup lock (90) is only taken later, after this
    # one is released, and the occupancy claim is non-waiting and adds no rank. 80 -> 110 -> 130 is ascending, the same
    # order as the function's first config-lock read and the teardown above, and the lock is let go before any Git
    # call or checkout change (it only reads lanes.json).
    # doctor.py 0 -> 1 (#716 item 3b): `_check_powershell_host` of an initialized store holds the PowerShell host
    # selection lock (powershell-host.lock, rank 50) over its reads: config.json (`load_config`, no lock), the roster's
    # health markers, the setup files (`lstat`, and one `open` per marker), the PowerShell 7 file search (file
    # existence tests only) and `read_selected_host_locked`, which is the unlocked primitive (a file read, the host's
    # native identity and, past its cache age, one PowerShell probe, a child process and no store lock). It takes no
    # other ordered lock and no store write lock, so it is a leaf for this order, and nothing in doctor holds a lock
    # when it is called (the other checks take none). It is the read side of the same lock `read_selected_host` and
    # the supervisor lifecycle already take at rank 50; it never calls `read_selected_host`, which would take it again.
    # cli.py 35 -> 36 (#1198): when the start-up lease request meets a busy lock, the wrapper takes the lead-loop
    # lease lock (190) on its own, with no other store lock held, to check whether the lease it asked for landed;
    # inside it are only a lease file read and, if the lease is this start-up's, the health write, which takes no
    # lock. The release that follows takes 190 and then 200, as LOCK-ORDER.md describes.
    # store.py 72 -> 73 (#1311, #1312): `_finish_stopped_reset_guarded` finishes a reset that was cut short, under
    # acceptance-writer (110, from its decorator) and then publication (160). Its one caller is
    # `finish_stopped_reset`, called only by the start of `wrap` (`_cmd_wrap_with_logging`), which holds no ordered
    # lock. `reset` does not come through here: it already holds 110 and 160 and calls the unguarded
    # `_finish_stopped_reset_locked` itself, so neither lock is asked for twice. Inside, no lock is taken (config
    # read, folder renames and removals, the new session and cursor files). 110 -> 160 is ascending.
    # cli.py 36 -> 37 (#1339): status takes the selection lock (50) alone for a shorter wait.
    # read_selected_host_locked validates the same host without taking another lock.
    assert found == {
        "assurance.py": 7, "attention.py": 2, "checkpoint.py": 1, "cli.py": 37,
        "close.py": 3, "doctor.py": 1, "gates.py": 1, "knowledge.py": 2, "knowledge_pack.py": 2, "lanes.py": 1,
        "lead_routine.py": 2, "lesson_context.py": 1, "onboarding.py": 2, "recovery.py": 1, "store.py": 73,

        "supervisor.py": 4, "supervisor_lifecycle.py": 14, "work_board_facts.py": 2, "worktree_release.py": 1,
        # Unsent draft state is protected by the rank 95 lock at six sites.
        # wrapper/obligations.py 64 -> 66 (#1258): release_unused_dispatch and nothing_saved each take the owed-action
        # ledger lock (rank 170) alone; the wrapper loop holds no store lock when it calls them, and inside is only the
        # ledger read and write and one lstat of the operation marker, which takes no lock.
        # 66 -> 67 (#1194): delivery_failed takes the config lock (rank 130) for an operator question, before the
        # publication (160) and ledger (170) locks.
        # 67 -> 69 (#1310, #1313): two more places take the owed-action ledger lock (rank 170), each alone.
        # `_record_sent_copy` notes that the answer was already published; the operation marker read and the message
        # search come before the lock. It is called by `_look_again` (below) and by `retry_captured_operation`, after
        # that method's first ledger block has ended; the wrapper loop, its callers, holds no ordered lock.
        # `_look_again` reopens a blocked question. It runs at the top of `admit_or_finalize`, before that method
        # takes anything. `admit_or_finalize` is called by the wrapper loop (also again from `_await_lock` after a
        # busy lock), by `resolve`, and by `validate_no_admission_authority` and `authorize_no_admission_drive` after
        # they have left their publication and ledger locks. The two ledger uses before this one in `_look_again`
        # (`retry_bound_exhausted`, `_record_sent_copy`) have ended by then. Inside both places: only the ledger read
        # and write, no other lock. So each is alone and nothing can be out of order.
        # 69 -> 70 (#1327): `_lift_position_block` takes the owed-action ledger lock (rank 170) alone. It is called by
        # `_look_again` before that method takes anything, so the callers above hold nothing here either; inside is
        # only the ledger read and write.
        # 70 -> 72 (#1327, its second round): `_lift_position_block` and `clear_proof_failure` take the proof-health
        # lock (rank 180).
        # The first holds no ordered lock: it lets 180 go before it takes the ledger lock (170). The second is at the
        # end of a replay, which may hold publication (160) and the ledger (170); 180 after those is ascending.
        # 72 -> 73 (#1165): `note_manual_close` takes message-publication (160) before the ledger (170), so no
        # message is published between its list of unread messages and the record of the close. Its one caller,
        # `ack --to-request`, holds no lock, and nothing inside takes another; the gate's other methods use the same
        # order.
        "wrapper/obligations.py": 73, "wrapper/turn_watchdog.py": 1, "wrapper/unsent_drafts.py": 6,
        "wrapper/draft_proof.py": 1,
        # wrapper/loop.py 0 -> 1 (#1294): `_dispose` sets a message aside under the publication lock (rank 160) when
        # no commit gate has to check it (no gate, a move that is already under way, or no resolution). Every
        # `_dispose` call is in the body of `_run_continuous`, also the one that finishes a set-aside at the next poll
        # or start, and neither it nor its callers (`run_loop`, `_wrap_loop_mode`) hold an ordered lock there; the
        # lead-loop ownership check just before takes its lease lock (190) and lets it go. A contended try leaves the
        # lock before `_await_lock` sleeps and runs `_step` again. Inside, no ordered lock is taken: an ownership
        # read, then the dead-letter move and the cursor, or (a resolve note) the cursor and the attempt record. So it
        # is alone, and nothing can be out of order. The other branch adds no site here: the gate takes publication
        # (160), then the ledger (170), and runs the same function inside them.
        "wrapper/loop.py": 1,
    }


def test_per_id_timeout_releases_acceptance_for_other_id(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from agenttalk import close

    store = Store(tmp_path)
    store.init(["lead"])
    entered, release = threading.Event(), threading.Event()

    def legacy_holder():
        # Fault injection models a competing per-ID-only writer; the publishing
        # thread itself never acquires an ID before its acceptance lock.
        with store._exclusive_lock(close.closes_dir(store) / ".busy.lock", timeout=1):
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(legacy_holder)
        try:
            assert entered.wait(5)
            with pytest.raises(TimeoutError):
                with close._close_update_lock(store, "busy", timeout=0.1):
                    pytest.fail("competing ID lock bypassed")
            assert not (store.dir / ".acceptance-write.lock").exists()
            with close._close_update_lock(store, "other", timeout=1):
                pass
        finally:
            release.set()
        worker.result(timeout=5)
