"""#879, the two safety behaviours: a Codex seat out of allowance waits; resolving never makes a dead letter."""

import re

import pytest

from agenttalk import attention, cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, run, session
from agenttalk.wrapper.obligations import DetectionCommitGate
from test_usage_park_loop import Clock, Spawner, T0

SEAT = "beta"
LIMIT = ("You’ve hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more "
         "credits or try again at Dec 12th, 2026 10:23 AM.")
# What a real Codex seat was told on 9 December 2026, word for word.
REAL = ("You've hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase more credits "
        "or try again at Dec 12th, 2026 10:23 AM.")
# Every sentence Codex builds when a plan's allowance is used up, as its public source words them
# (openai/codex 47deeeb15bb1, codex-rs/protocol/src/error.rs); the second part depends on the account.
SAYS = "You’ve hit your usage limit."
SENTENCES = {
    "plus": " Upgrade to Pro (https://chatgpt.com/explore/pro), visit https://chatgpt.com/settings/usage to "
            "purchase more credits or try again at Jan 1st, 2027 9:05 AM.",
    "team-and-business": " To get more access now, send a request to your admin or try again at "
                         "Dec 22nd, 2026 12:00 PM.",
    "free-and-go": " Upgrade to Plus to continue using Codex (https://chatgpt.com/explore/plus), or try again at "
                   "Jan 3rd, 2027 10:23 AM.",
    "pro": " Visit https://chatgpt.com/settings/usage to purchase more credits or try again at "
           "Dec 12th, 2026 10:23 AM.",
    "enterprise-edu-unknown": " Try again at Dec 12th, 2026 10:23 AM.",
}
ENDINGS = {"other-day": lambda said: said, "same-day": lambda said: re.sub(r"at \w+ \w+, \d+ ", "at ", said),
           "no-time": lambda said: re.sub(r"ry again at .*", "ry again later.", said)}
WHEN = "Dec 12th, 2026 10:23 AM"
QUOTED = 'Permanent policy denial: request contained the quoted text "You\'ve hit your usage limit".'


def limit_turn(text=LIMIT, model_text=None):
    said = [] if model_text is None else [
        {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": model_text}}]
    return [{"type": "thread.started", "thread_id": "t-1"}, {"type": "turn.started"}, *said,
            {"type": "error", "message": text}, {"type": "turn.failed", "error": {"message": text}}]


GOOD_TURN = [{"type": "thread.started", "thread_id": "t-1"}, {"type": "turn.started"},
             {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "done"}},
             {"type": "turn.completed", "usage": {}}]


def make_store(tmp_path, *bodies):
    store = Store(tmp_path)
    store.init(["claude", SEAT])
    store.set_operator_facing("claude")
    for body in bodies:
        store.send(sender="claude", recipient=SEAT, body=body)
    return store


def serve(store, spawner, clock, *, polls, state=None, park=True, generation="g1", cli_name="codex", gate=None):
    """The real drive, loop and notifier; only the program and the clock are fakes."""
    emit = cli._dead_letter_notifier(store, SEAT)
    state = state or session.SessionState(cli=cli_name, claude_session_id="sid-1")
    drive = run.make_drive(
        store, SEAT, cli_name, state, [cli_name], spawn=spawner,
        clock=clock.now, render=False, heartbeat=lambda: None, usage_limit_park=park)
    return loop.run_loop(
        store, SEAT, drive, clock=clock.now, sleep=clock.sleep, now_iso=clock.iso, max_polls=polls,
        wrapper_generation=generation, usage_limit_park=park, commit_gate=gate,
        on_escalate=lambda info: emit(info, disposed=False),
        on_dead_letter=lambda info: emit(info, disposed=True))


def resolve(root, mid, *args):
    return cli.main(["--root", str(root), "dead-letter", "resolve", "--from", "claude", "--agent", SEAT,
                     "--id", mid, "--reason", "handled", *args])


def notices(store):
    return [m for m in store.messages_for("claude") if m.sender == SEAT]


# ---------------------------------------------------------------- 1: out of allowance means wait


class Reader(Spawner):
    """Also keeps the prompt of every turn, so a test can see which message the seat worked on."""

    def __init__(self, *steps):
        super().__init__(*steps)
        self.prompts = []

    def __call__(self, argv, stdin):
        self.prompts.append(" ".join(map(str, argv)) + str(stdin))
        return super().__call__(argv, stdin)

    def worked_on(self, *bodies):
        return [body for prompt in self.prompts for body in bodies if body in prompt]


@pytest.mark.parametrize("text", [REAL, LIMIT, "You've hit your usage limit."], ids=["real", "curly", "short"])
@pytest.mark.parametrize("resumed", [False, True], ids=["fresh", "resumed"])
def test_codex_out_of_allowance_keeps_the_task_then_does_it(tmp_path, text, resumed):
    store = make_store(tmp_path, "one", "two")
    state = session.SessionState(cli="codex", codex_thread_id="t-1" if resumed else None)
    clock, spawner = Clock(T0), Spawner(*[limit_turn(text)] * 30, GOOD_TURN)
    serve(store, spawner, clock, polls=300, state=state)
    assert store.dead_lettered_count(SEAT) == 0
    assert store.cursor(SEAT) == "" and [m.body for m in store.messages_for(SEAT)] == ["one", "two"]
    rec = store.attempt_record(SEAT, store.messages_for(SEAT)[0].id)
    assert rec["park_state"] == "parked"
    assert rec["ambiguous_failures"] == rec["infra_failures"] == rec["poison_eligible_failures"] == 0
    waited = notices(store)
    assert len(waited) == 1 and "needs_operator" not in waited[0].meta
    clock.t += 3600                                                  # the longest gap between two tries
    serve(store, Spawner(GOOD_TURN), clock, polls=12, state=state, generation="g2")
    assert store.dead_lettered_count(SEAT) == 0
    assert store.cursor(SEAT) == store.messages_for(SEAT)[-1].id     # both tasks done, in order


def test_one_notice_for_the_whole_wait_however_often_it_tries(tmp_path):
    store, clock = make_store(tmp_path, "one"), Clock(T0)
    spawner, first = Spawner(limit_turn(REAL)), store.messages_for(SEAT)[0].id
    for tries in range(1, 6):                                        # the first try and four retries
        serve(store, spawner, clock, polls=10, generation=f"g{tries}")   # a restart is not a new wait either
        assert spawner.calls == tries
        clock.t = store.attempt_record(SEAT, first)["wake_epoch"] + 1
    assert len(notices(store)) == 1 and store.dead_lettered_count(SEAT) == 0


def test_the_wait_ends_by_itself_also_after_a_restart(tmp_path):
    store, clock = make_store(tmp_path), Clock(T0)
    for body in ("first-task", "second-task"):
        store.send(sender="claude", recipient=SEAT, kind="task", body=body)
    sent = [m.id for m in store.messages_for(SEAT)]
    out = Reader(limit_turn(REAL))
    serve(store, out, clock, polls=10)
    assert out.worked_on("first-task", "second-task") == ["first-task"]
    wake = store.attempt_record(SEAT, sent[0])["wake_epoch"]
    back = Reader(GOOD_TURN)                                         # the allowance is back, the wrapper is new
    serve(store, back, clock, polls=10, generation="g2")
    assert back.calls == 0 and clock.t < wake                        # a restart does not try sooner
    clock.t = wake + 1
    serve(store, back, clock, polls=20, generation="g3")
    assert back.worked_on("first-task", "second-task") == ["first-task", "second-task"]
    assert store.cursor(SEAT) == sent[-1] and store.dead_lettered_count(SEAT) == 0
    assert [m.id for m in store.messages_for(SEAT)] == sent          # nobody had to send anything


@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("plan", SENTENCES)
def test_every_plans_own_sentence_starts_the_wait(tmp_path, plan, ending):
    text = SAYS + ENDINGS[ending](SENTENCES[plan])
    assert ("later" in text) == (ending == "no-time") and ("202" in text) == (ending == "other-day")
    store = make_store(tmp_path, "one")
    serve(store, Spawner(limit_turn(text)), Clock(T0), polls=40)
    assert store.attempt_record(SEAT, store.messages_for(SEAT)[0].id)["park_state"] == "parked"
    assert store.dead_lettered_count(SEAT) == 0 and len(notices(store)) == 1


@pytest.mark.parametrize("text", [
    QUOTED, "Error: " + REAL, REAL + " This request was denied for good.",
    "You've hit your usage limit. This request was denied for good.",
    SAYS + " Try our new plan today, or try again at 10:23 AM.",              # a promotion text from the server
    "You’ve hit your usage limit for gpt-x. Switch to another model now, or try again at 10:23 AM.",
    REAL.replace(WHEN, "your own risk"), REAL.replace("settings/usage", "denied"),
    SAYS + SENTENCES["plus"] + SENTENCES["team-and-business"]],
    ids=["quoted", "words-before", "words-after", "other-second-sentence", "promotion", "one-model",
         "words-for-a-time", "other-address", "two-in-one"])
def test_a_text_that_only_contains_the_sentence_never_waits(tmp_path, text):
    store = make_store(tmp_path, "one")
    first = store.messages_for(SEAT)[0].id
    serve(store, Spawner(limit_turn(text)), Clock(T0), polls=40)
    assert [d["message_id"] for d in store.list_dead_letters(SEAT)] == [first]


@pytest.mark.parametrize("time", [
    "Xyz 99th, 0000 99:99 PM", "99:99 PM", "Xyz 12th, 2026 10:23 AM", "Dec 32nd, 2026 10:23 AM",
    "Dec 11st, 2026 10:23 AM", "Dec 1th, 2026 10:23 AM", "Dec 0th, 2026 10:23 AM", "Dec 12th, 0000 10:23 AM",
    "0:23 AM", "13:00 PM", "09:05 AM", "10:60 AM", "10:23 am", "10:23"])
def test_a_time_codex_never_writes_does_not_wait(tmp_path, time):
    store = make_store(tmp_path, "one")
    serve(store, Spawner(limit_turn(REAL.replace(WHEN, time))), Clock(T0), polls=3)
    assert "park_state" not in store.attempt_record(SEAT, store.messages_for(SEAT)[0].id)


def test_every_time_codex_can_write_is_known():
    """The same shape as Codex's format_retry_timestamp: "%b %-d<suffix>, %Y %-I:%M %p", or the time alone."""
    suffix = {1: "st", 2: "nd", 3: "rd", 21: "st", 22: "nd", 23: "rd", 31: "st"}
    days = [f"{month} {day}{suffix.get(day, 'th')}, 2027 " for day in range(1, 32) for month in (
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")]
    times = [f"{hour}:{minute:02} {half}" for hour in range(1, 13) for minute in range(60) for half in ("AM", "PM")]
    for when in [day + "9:05 AM" for day in days] + times:
        assert run._CODEX_USAGE_LIMIT.fullmatch(REAL.replace(WHEN, when)), when


@pytest.mark.parametrize("events", [
    limit_turn("rate limit exceeded"), limit_turn("an unrelated failure", model_text=REAL)],
    ids=["other-words", "only-the-model-said-it"])
def test_only_codexs_own_final_error_starts_the_wait(tmp_path, events):
    store = make_store(tmp_path, "one")
    serve(store, Spawner(events), Clock(T0), polls=3)
    rec = store.attempt_record(SEAT, store.messages_for(SEAT)[0].id)
    assert "park_state" not in rec and rec["ambiguous_failures"] >= 1


def test_the_same_words_from_claude_change_nothing(tmp_path):
    store = make_store(tmp_path, "one")
    event = {"type": "result", "subtype": "error_during_execution", "is_error": True, "result": REAL}
    serve(store, Spawner([event]), Clock(T0), polls=3, cli_name="claude")
    assert "park_state" not in store.attempt_record(SEAT, store.messages_for(SEAT)[0].id)


def test_with_the_wait_switched_off_nothing_changes(tmp_path):
    store = make_store(tmp_path, "one")
    serve(store, Spawner(limit_turn(REAL)), Clock(T0), polls=3, park=False)
    rec = store.attempt_record(SEAT, store.messages_for(SEAT)[0].id)
    assert "park_state" not in rec and rec["ambiguous_failures"] >= 1


def unknown_lines(capsys):
    marker = "Codex error not in the usage-limit list"
    return [line.split(marker)[1] for line in capsys.readouterr().err.splitlines() if marker in line]


def test_an_unknown_wording_is_logged_once_and_handled_as_before(tmp_path, capsys):
    new = "Your Plus allowance is used up. It resets at {} for jo{}@example.org."
    store = make_store(tmp_path, "one", "two")
    sent = [m.id for m in store.messages_for(SEAT)]
    times = ["9:05 AM", "12:00 PM", "Jan 1st, 2027 9:05 AM", "Dec 22nd, 2026 10:59 PM"]
    spawner = Spawner(*[limit_turn(new.format(time, n)) for n, time in enumerate(times * 2)],
                      limit_turn("No credits available"))
    serve(store, spawner, Clock(T0), polls=80)
    assert [d["message_id"] for d in store.list_dead_letters(SEAT)] == sent       # no wait, as before
    first, second = unknown_lines(capsys)                            # once each, however many tries and times
    assert first != second and second.endswith(", 20 characters)")


@pytest.mark.parametrize("text", [
    "Your workspace is Will", "Your workspace is acme, for jo@example.org", "limit", "", "Acme\n\x1b[31m",
    "Incorrect key sk-made-up-secret: see https://chatgpt.com/org/8f2Kq", "Acme " * 5000])
def test_no_word_of_an_unknown_error_reaches_the_log(tmp_path, capsys, text):
    store = make_store(tmp_path, "one")
    serve(store, Spawner(limit_turn(text)), Clock(T0), polls=1)
    (line,) = unknown_lines(capsys)
    assert re.fullmatch(rf" \(wording [0-9a-f]{{8}}, {len(text.strip())} characters\)", line)


def test_the_log_stays_quiet_otherwise(tmp_path, capsys):
    claude = {"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "Allowance used up"}
    for n, (event, options) in enumerate([(limit_turn(REAL), {}), (limit_turn("Allowance used up"), {"park": False}),
                                          ([claude], {"cli_name": "claude"})]):
        store = make_store(tmp_path / str(n), "one")
        serve(store, Spawner(event), Clock(T0), polls=3, **options)
    assert unknown_lines(capsys) == []


# ---------------------------------------------------------------- 2: resolving never makes a new one


def broken_turn():
    return limit_turn("an unrelated failure")


def dead_letters(store):
    return [d["message_id"] for d in store.list_dead_letters(SEAT)]


def resolved_store(tmp_path, *args):
    """One dead letter, resolved; its notes to the seat are still unread. Returns (store, clock, letter, notes)."""
    store, clock = make_store(tmp_path, "one"), Clock(T0)
    first = store.messages_for(SEAT)[0].id
    serve(store, Spawner(broken_turn()), clock, polls=40)
    assert resolve(tmp_path, first, *args) == 0
    notes = [m for m in store.messages_for(SEAT) if m.meta.get("dead_letter_resolved") == "true"]
    assert dead_letters(store) == [first] and len(notes) == 2
    return store, clock, first, notes


def test_resolving_a_dead_letter_never_makes_a_new_one(tmp_path, capsys):
    store, clock = make_store(tmp_path, "one"), Clock(T0)
    first = store.messages_for(SEAT)[0].id
    serve(store, Spawner(broken_turn()), clock, polls=40)            # any lasting fault, not the allowance
    assert [d["message_id"] for d in store.list_dead_letters(SEAT)] == [first]
    asked = len(notices(store))
    assert resolve(tmp_path, first) == 0
    sent = [m.id for m in store.messages_for(SEAT) if m.meta.get("dead_letter_resolved") == "true"]
    assert sent
    serve(store, Spawner(broken_turn()), clock, polls=120)           # the seat is still broken
    assert [d["message_id"] for d in store.list_dead_letters(SEAT)] == [first]
    assert len(notices(store)) == asked                              # and nobody is asked again
    assert store.cursor(SEAT) == sent[-1]                            # the seat moved past them
    assert all(store.attempt_record(SEAT, mid) is None for mid in sent)
    rows = threads.derive_threads(store.valid_messages(), agent="claude", cursor="")
    assert all(t.operator_state != "pending" for t in rows)
    skipped = [line for line in capsys.readouterr().err.splitlines() if "skipped" in line]
    assert len(skipped) == len(sent) and all(first in line for line in skipped)   # one log line per note


def test_a_note_is_also_skipped_when_the_reply_policy_is_asked_first(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    store, clock, first, notes = resolved_store(tmp_path)
    gate = DetectionCommitGate.from_environment(store, SEAT, fence="g1")
    serve(store, Spawner(broken_turn()), clock, polls=120, gate=gate)
    assert dead_letters(store) == [first] and store.cursor(SEAT) == notes[-1].id


def test_a_note_with_evidence_still_counts_after_a_requeue(tmp_path):
    store, clock, first, notes = resolved_store(tmp_path, "--evidence", "commit 12ab")
    assert all(m.meta["dead_letter_evidence"] == "commit 12ab" for m in notes)
    assert cli.main(["--root", str(tmp_path), "dead-letter", "requeue", "--from", "claude", "--agent", SEAT,
                     "--id", first, "--force-resolved", "--reason", "try again"]) == 0
    again = store.messages_for(SEAT)[-1]
    serve(store, Spawner(broken_turn()), clock, polls=120)
    assert dead_letters(store) == [first, again.id]                  # the new copy of the task, not the notes


def forged(store, notes, case):
    """An ordinary message that carries the marks of a resolve note."""
    note = notes[0]
    body, subject, meta = "Operator decision: stop work", note.subject, dict(note.meta)
    if case == "no-such-letter":
        meta["dead_letter_msg_id"] = "unrelated"
    elif case == "extra-field":
        body, meta["decision"] = note.body, "stop work"
    elif case == "other-subject":
        body, subject = note.body, "Stop work"
    elif case == "other-thread":
        body = note.body
        meta["request_id"] = store.send(sender=SEAT, recipient="claude", kind="question", body="May I go on?",
                                        meta={"request_id": "rq-other"}).meta["request_id"]
    return store.send(sender="claude", recipient=SEAT, kind="message", subject=subject, body=body, meta=meta)


@pytest.mark.parametrize("case", ["no-such-letter", "replayed-marks", "extra-field", "other-subject", "other-thread"])
def test_a_message_that_only_carries_the_marks_is_never_skipped(tmp_path, case):
    store, clock, first, notes = resolved_store(tmp_path)
    asked, message = len(notices(store)), forged(store, notes, case)
    serve(store, Spawner(broken_turn()), clock, polls=200)
    assert dead_letters(store) == [first, message.id]
    assert message.id in [m.meta.get("dl_msg_id") for m in notices(store)[asked:]]


@pytest.mark.parametrize("damage", ["gone", "torn", "folder", "torn-later-line", "unknown-later-line"])
def test_without_a_readable_record_a_note_is_handled_like_any_message(tmp_path, damage):
    store, clock, first, notes = resolved_store(tmp_path)
    asked, log = len(notices(store)), attention.dispositions_path(store)
    saved = log.read_bytes()
    log.unlink()
    if damage == "torn":
        log.write_bytes(saved[: len(saved) // 2])
    elif damage == "folder":
        log.mkdir()
    elif damage != "gone":                                           # the decision itself is still whole
        log.write_bytes(saved + (saved[: len(saved) // 2] if damage == "torn-later-line" else b'{"action": "?"}\n'))
        events, problems = attention.read_dispositions(store)
        assert len(events) == len(problems) == 1
    serve(store, Spawner(broken_turn()), clock, polls=120)
    assert dead_letters(store) == [first, *(m.id for m in notes)]
    assert len(notices(store)) > asked


def test_a_seat_that_cannot_start_at_all_still_says_so_on_a_note(tmp_path):
    store, clock, first, notes = resolved_store(tmp_path)
    asked = len(notices(store))
    serve(store, Spawner(PermissionError(13, "Access is denied")), clock, polls=300)
    assert store.attempt_record(SEAT, notes[0].id)["last_failure_class"] == loop.CLASS_CONFIG_BLOCKED
    assert [m.meta.get("config_blocked") for m in notices(store)[asked:]] == ["true"]


def test_a_long_outage_is_still_reported_when_a_note_is_first(tmp_path):
    store, clock, first, notes = resolved_store(tmp_path)
    asked = len(notices(store))
    down = {"type": "result", "subtype": "error_during_execution", "is_error": True, "api_error_status": 500}
    serve(store, Spawner([down]), clock, polls=60, cli_name="claude", generation="g2")
    assert store.attempt_record(SEAT, notes[0].id)["last_failure_class"] == loop.CLASS_INFRA
    assert [m.meta.get("dl_msg_id") for m in notices(store)[asked:]] == [notes[0].id]   # one notice, not one per try
    assert dead_letters(store) == [first] and store.cursor(SEAT) < notes[0].id          # still retried, not skipped


def test_a_healthy_seat_still_reads_the_notice(tmp_path):
    store, clock = make_store(tmp_path, "one"), Clock(T0)
    first = store.messages_for(SEAT)[0].id
    serve(store, Spawner(broken_turn()), clock, polls=40)
    resolve(tmp_path, first)
    spawner = Spawner(GOOD_TURN)
    serve(store, spawner, clock, polls=10)
    assert spawner.calls >= 1 and store.dead_lettered_count(SEAT) == 1


def test_an_ordinary_message_to_a_broken_seat_is_still_dead_lettered(tmp_path):
    store, clock = make_store(tmp_path), Clock(T0)
    sent = store.send(sender="claude", recipient=SEAT, body="work", meta={"operator_answer": "true"})
    serve(store, Spawner(broken_turn()), clock, polls=40)
    assert [d["message_id"] for d in store.list_dead_letters(SEAT)] == [sent.id]
