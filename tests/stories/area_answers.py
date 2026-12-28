"""Area "answers": requests and answers, compared after every step with `threads`, `status`, `check` and a
wrapped agent's turns."""

import contextlib
import io
import json
import re
from pathlib import Path

from story_common import AGENTS, ANSWER, BACK, KINDS, LEAD, Team  # first: it sets the paths
from _wrap_loop import run_wrapped_loop
from agenttalk.store import Store

# Behaviour the record follows on purpose. "not taken" means the story leaves that step out.
KNOWN = [
    ("#1310", "a withdrawn question gets no turn"),
    ("#252", "a withdrawn task, review or proposal not yet read still gets one"),
    ("#1165", "a question sent back to a group does not move the turn, and the wrapper hands the question out again"),
    ("#1019", "a turn that leaves its request unanswered tells the asker in a note"),
    (None, "after a question sent back, the one who cancels also gets a copy of the cancel"),
    (None, "a review sent back before it was read is still handed out"),
    ("#287", "a request to or from somebody who left cannot be answered, and nobody is named to act"),
    ("#287", "after somebody sent a request back and left, the asker is still told to answer, and cannot"),
    (None, "a replaced task gets no missing-answer note"),
    (None, "not taken: a second replacement of one task, and a work order sent twice under one number (refused)"),
    ("#287", "not taken: cancelling a group request after a member left stops halfway"),
    ("#1386", "a request sent again after its answer gets no note when its turn ends unanswered"),
    ("#1386", "not taken: a review request sent again after needs-info does not give the turn back"),
    ("#1386", "a request sent twice before one answer is still handed out as its second copy"),
]


class Answers(Team):
    def __init__(self, root: Path):
        super().__init__(root)
        self.requests: dict[str, dict] = {}  # number -> kind, asker, to {name: owes|back|done}, group, cancelled
        self.inbox: dict[str, list[dict]] = {a: [] for a in AGENTS}  # unread, oldest first

    def sent(self, to: str, rid: str, what: str, sender: str, kind: str, out: str = "") -> None:
        found = re.search(r"^ +id +(\S+)", out, re.M)
        self.inbox[to].append({"rid": rid, "what": what, "from": sender, "kind": kind, "id": found and found[1]})

    # -- the steps --

    def moves(self) -> list:
        here = self.present
        found = [(("ask", k), "ask", a, b, k) for a in here for b in here if a != b
                 for k in KINDS if k != "task" or a == LEAD]
        found += [(("group", k), "group", a, k) for a in here for k in ("question", "review-request")]
        for rid, r in self.requests.items():
            if r["asker"] not in here:
                continue
            kind, size = r["kind"], "group" if r["group"] else "single"
            if r["cancelled"]:
                found += [(("again", kind, "withdrawn"), "again", rid)] if not r["group"] else []
                continue
            for to, state in r["to"].items():
                if to not in here:
                    continue
                since = r["since"].get(to, "first round")
                if state == "owes":
                    found.append((("answer", kind, size, since), "answer", rid, to))
                    if kind in BACK:
                        found.append((("back", kind, size, since), "back", rid, to))
                if state == "back":
                    found.append((("clarify", kind, size), "clarify", rid, to))
            states = set(r["to"].values())
            left = set(r["to"]) - set(here)
            if any(s != "done" and to in here for to, s in r["to"].items()) and not (r["group"] and left):
                now = "sent back" if "back" in states else "partly answered" if "done" in states else "unanswered"
                found.append((("cancel", kind, size, now), "cancel", rid))
                if kind == "task" and not r.get("replaced"):
                    found += [(("replace",), "replace", rid, to) for to in here if to != LEAD]
            sent_back = kind == "review-request" and "back" in states  # #1386
            if not r["group"] and not sent_back and kind != "task" and not left and r["asker"] in here:
                found.append((("again", kind, next(iter(r["to"].values()))), "again", rid))
        for a in here:
            if self.inbox[a]:
                item = self.inbox[a][0]
                about = self.requests[item["rid"]]
                size = "group" if about["group"] else "single"
                gone = "withdrawn" if about["cancelled"] else "live"
                found.append((("turn", item["what"], about["kind"], size, gone), "turn", a))
                found.append((("read",), "read", a))
        withdrawn = any(r["cancelled"] for r in self.requests.values())
        found.append((("cleanup", "with withdrawn requests" if withdrawn else "nothing withdrawn"), "cleanup"))
        if len(here) > 2:
            found += [(("leave", self.holds(a)), "leave", a) for a in here if a != LEAD]
        return found

    def holds(self, agent: str) -> str:
        live = [r for r in self.requests.values() if not r["cancelled"]]
        if any(r["to"].get(agent) in ("owes", "back") for r in live):
            return "owing an answer"
        if any(r["asker"] == agent and set(r["to"].values()) != {"done"} for r in live):
            return "waiting for an answer"
        return "with unread messages only" if self.inbox[agent] else "with nothing"

    def send(self, rid: str, asker: str, to: str, kind: str, ok: tuple = (0,)) -> tuple[int, str, str]:
        head = ["task", "--force", "--work-item", f"w-{rid}", "--stage", "build"]
        if kind != "task":
            head = ["send", "--kind", kind]
        return self.run(*head, "--from", asker, "--to", to, "--meta", f"request_id={rid}", "-m", "go", ok=ok)

    def new_request(self, rid: str, kind: str, asker: str, to: list, group: bool, **more) -> None:
        self.requests[rid] = {"kind": kind, "asker": asker, "to": dict.fromkeys(to, "owes"), "since": {},
                              "group": group, "cancelled": False, **more}

    def ask(self, asker: str, to: str, kind: str) -> None:
        rid = f"r{len(self.requests) + 1}"
        _, out, _ = self.send(rid, asker, to, kind)
        self.new_request(rid, kind, asker, [to], False)
        self.sent(to, rid, "request", asker, kind, out)

    def group(self, asker: str, kind: str) -> None:
        _, out, _ = self.run("broadcast", "--from", asker, "--all", "--kind", kind, "-m", "go", "--print-id")
        rid = out.split()[-1]
        others = [a for a in self.present if a != asker]
        self.new_request(rid, kind, asker, others, True)
        for to in others:
            self.sent(to, rid, "request", asker, kind)

    def answer(self, rid: str, who: str) -> None:
        r = self.requests[rid]
        _, out, _ = self.run("reply", "--from", who, "--to-request", rid, *ANSWER[r["kind"]], "-m", "answer")
        r["to"][who] = "done"
        seen_again = r["kind"] == "review-request" and who in r.get("asked", {})  # sent back unread: handed out
        for item in self.inbox[who]:  # a follow-up already answered gets no turn of its own; a second copy does
            covered = item["rid"] == rid and not item.get("second")
            covered = covered and not (seen_again and item["what"] != "reply")
            item["answered"] = item.get("answered") or covered
        self.sent(r["asker"], rid, "reply", who, ANSWER[r["kind"]][1], out)

    def back(self, rid: str, who: str) -> None:
        r = self.requests[rid]
        _, out, _ = self.run("reply", "--from", who, "--to-request", rid, *BACK[r["kind"]], "-m", "which?")
        r["to"][who] = "back"
        if r["kind"] == "question" and not r["group"]:  # the copies sent so far have their reply
            for item in self.inbox[who]:
                item["answered"] = item.get("answered") or (item["rid"] == rid and not item.get("second"))
        self.sent(r["asker"], rid, "reply", who, BACK[r["kind"]][1], out)
        r.setdefault("asked", {})[who] = re.search(r"^ +id +(\S+)", out, re.M).group(1)

    def clarify(self, rid: str, to: str) -> None:
        r = self.requests[rid]
        _, out, _ = self.run("reply", "--from", r["asker"], "--to-id", r["asked"][to], "--kind", "message",
                             "-m", "this")
        r["to"][to], r["since"][to] = "owes", "after a clarification"
        for item in self.inbox[r["asker"]]:  # nor does a question sent back that has its answer
            item["answered"] = item.get("answered") or (item["id"] == r["asked"][to] and item["kind"] == "question")
        self.sent(to, rid, "reply", r["asker"], "message", out)

    def cancel(self, rid: str) -> None:
        r = self.requests[rid]
        self.run("rescind", "--from", r["asker"], "--to-request", rid)
        r["cancelled"] = True
        for to in r["to"]:
            if to in self.present:
                self.sent(to, rid, "cancel", r["asker"], "rescind")
        if r["kind"] == "question" and "asked" in r:  # after a question sent back the canceller gets a copy too
            self.sent(r["asker"], rid, "cancel", r["asker"], "rescind")

    def replace(self, rid: str, to: str) -> None:
        old = self.requests[rid]
        new, item = f"r{len(self.requests) + 1}", old.get("item", rid)
        _, out, _ = self.run(
            "task", "--force", "--work-item", f"w-{item}", "--stage", "build", "--from", old["asker"], "--to", to,
            "--supersedes", rid, "--meta", f"request_id={new}", "-m", "instead",
        )
        # A replacement does not withdraw the old task: the lead is told to do that.
        self.new_request(new, "task", old["asker"], [to], False, item=item)
        self.sent(to, new, "request", old["asker"], "task", out)
        old["replaced"] = True

    def again(self, rid: str) -> None:
        r = self.requests[rid]
        to = next(iter(r["to"]))
        if r["cancelled"]:  # refused since #1104
            rc, _, _ = self.send(rid, r["asker"], to, r["kind"], ok=())
            if rc == 0:
                self.wrong.append(f"{r['kind']} under a withdrawn number was accepted")
            return
        _, out, _ = self.send(rid, r["asker"], to, r["kind"])
        state, r["to"][to] = r["to"][to], "owes"
        r["since"][to] = "sent again"
        self.sent(to, rid, "request", r["asker"], r["kind"], out)
        self.inbox[to][-1]["follows"] = state != "owes"  # after a response, threads shows it as news to read first
        self.inbox[to][-1]["second"] = state == "owes"

    def cleanup(self) -> None:
        self.run("compact", "--keep-count", "0", "--keep-age-days", "0")

    def leave(self, agent: str) -> None:
        self.run("roster", "retire", agent)
        self.present.remove(agent)

    def read(self, agent: str) -> None:
        self.run("drain", "--for", agent, "-n", "1000")
        self.inbox[agent] = []

    def next_for(self, agent: str) -> dict | None:
        """The oldest unread message that still gets a turn. No turn for a request already answered, for a
        withdrawn question (#1310), or for a single question already sent back."""
        while self.inbox[agent]:
            item = self.inbox[agent].pop(0)
            r = self.requests[item["rid"]]
            state, question = r["to"].get(agent), r["kind"] == "question"
            answered = state == "done" or (state == "back" and question and not r["group"])
            answered = answered and not (r["kind"] == "review-request" and agent in r.get("asked", {}))
            answered = answered and not item.get("second")
            spent = answered or (question and r["cancelled"])
            if not item.get("answered") and (item["what"] != "request" or not spent):
                return item
        return None

    def turn(self, agent: str) -> None:
        """The agent is wrapped and works until nothing is left; every turn ends well but answers nothing."""
        handed: list[dict] = []

        def drive(record):
            handed.append(record)
            return True

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            run_wrapped_loop(Store(self.root), agent, drive, max_polls=30)
        got = [(x["kind"], x["from"], None if x["kind"] == "note" else x["meta"].get("request_id")) for x in handed]
        wanted = []
        while want := self.next_for(agent):
            wanted.append((want["kind"], want["from"], None if want["kind"] == "note" else want["rid"]))
            # #1019: a turn that leaves its request unanswered tells the one who asked, in a note.
            r = self.requests[want["rid"]]
            mine = r["to"].get(agent)
            owes = mine == "owes" or (r["group"] and r["kind"] == "question" and mine == "back")
            told = r["cancelled"] or want.get("follows") or r.get("replaced")
            told = told or (agent in r.get("asked", {}) and r["kind"] != "question")
            if want["what"] == "request" and owes and not told and r["asker"] in self.present:
                self.sent(r["asker"], want["rid"], "note", agent, "note")
        if got != wanted:
            def words(rows):
                return ", ".join(f"{k} for {self.about(r)}" for k, _, r in rows) or "nothing"

            self.wrong.append(f"next turn: record {words(wanted)}; wrapper {words(got)}")

    # -- the record: who must act next, what each agent still has to read --
    def about(self, rid: str) -> str:
        r = self.requests.get(rid)
        if not r:
            return "an unknown number"
        return ("group " if r["group"] else "") + r["kind"] + (" (cancelled)" if r["cancelled"] else "")

    def rows(self, agent: str) -> set[tuple]:
        """(number, state, who acts) for every request that still asks something of ``agent`` or of a peer."""
        out = set()
        for rid, r in self.requests.items():
            asker = r["asker"]
            if r["cancelled"] or (agent != asker and agent not in r["to"]):
                continue
            unread = any(m["rid"] == rid and (m["what"] == "reply" or m.get("follows")) for m in self.inbox[agent])
            if agent == asker:
                pending = [t for t, s in r["to"].items() if s != "done" and t in self.present]
                # #287: somebody who sent a single request back and left still leaves the asker told to answer
                sent_back = any(s == "back" for t, s in r["to"].items() if t in self.present or not r["group"])
                if unread:
                    out.add((rid, "reply-waiting", asker))
                elif sent_back and not (r["group"] and r["kind"] == "question"):
                    out.add((rid, "owed-inbound", asker))
                elif pending:
                    out.add((rid, "open-outbound", " ".join(sorted(pending))))
                elif not r["group"] and any(s != "done" for s in r["to"].values()):
                    out.add((rid, "open-outbound", ""))  # the one asked has left: nobody can act
                continue
            mine = r["to"][agent]
            if r["group"] and (r["kind"] == "question" or not unread):
                if mine == "owes" or (mine == "back" and r["kind"] == "question"):  # #1165
                    out.add((rid, "owed-inbound", agent))
                elif mine == "back":
                    out.add((rid, "open-outbound", asker if asker in self.present else ""))
            elif unread:
                out.add((rid, "reply-waiting", agent))
            elif mine == "owes":
                out.add((rid, "owed-inbound", agent))
            elif mine == "back":
                out.add((rid, "open-outbound", asker if asker in self.present else ""))
        return out

    def after(self, args: tuple, new: set) -> None:
        touched = next(iter(new), None) or next((w for w in args if w in self.requests), None)
        for agent in self.present:
            _, out, _ = self.run("threads", "--for", agent, "--json")
            got = set()
            for t in json.loads(out)["threads"]:
                owner = t.get("next_owner") or ""
                owner = " ".join(sorted(owner)) if isinstance(owner, list) else owner
                got.add((t["request_id"], t["state"], owner))
            want = self.rows(agent)
            for side, rows in (("only in the record", want - got), ("only in threads", got - want)):
                for rid, state, owner in sorted(rows):
                    role = "asker" if self.requests.get(rid, {}).get("asker") == agent else "asked"
                    who = "nobody" if not owner else "self" if owner == agent else "others"
                    self.wrong.append(f"threads, {side}: {role} of {self.about(rid)}: {state}, next {who}")
        _, out, _ = self.run("status", "--json")
        for row in json.loads(out)["agents"]:
            if row["unread"] != len(self.inbox[row["name"]]):
                diff = row["unread"] - len(self.inbox[row["name"]])
                last = self.about(touched) if touched else "no request"
                self.wrong.append(f"status: unread {diff:+d} after a step on {last}")
        for rid, r in self.requests.items():
            for to in r["to"]:
                if to in self.present and (rid == touched or r["cancelled"]):
                    rc, _, _ = self.run("check", "--for", to, "--to-request", rid, "--json", ok=())
                    want_rc = 3 if r["cancelled"] else 0
                    if rc != want_rc:
                        self.wrong.append(f"check: {self.about(rid)}: record exit {want_rc}, agenttalk exit {rc}")
