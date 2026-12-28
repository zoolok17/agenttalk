"""Area "reset": what `agenttalk reset` warns about, after a story of requests, answers and people leaving."""

import re
from pathlib import Path

from story_common import AGENTS, ANSWER, BACK, KINDS, LEAD, Team
from agenttalk.store import Store

# Where the record departs from "an opener is owed by the one it was sent to until it is answered". #1165: a question
# sent back hands the turn to the asker until the asker replies, as does a review asking for more. A cancelled request
# is nobody's work, though its messages stay unread. An unread reply is reported first. After a question sent back, the
# canceller gets its own copy. #1215: work of all who left is one line. #287: who waits for one who left cannot cancel.


class Reset(Team):
    steps = (6, 16)
    kinds = 35  # 33 steps and the two ways a story ends
    always = {814: ("end", "nothing open")}  # the other 400 stories all end with open work

    def __init__(self, root: Path):
        super().__init__(root)
        self.left: list[str] = []
        self.requests: dict[str, dict] = {}  # number -> kind, asker, other, ball, news (who has a reply unread)
        self.unread = dict.fromkeys(AGENTS, 0)
        self.drafts = dict.fromkeys(AGENTS, 0)
        self.saved: set[str] = set()

    def moves(self) -> list:
        here = self.present
        found = [(("open", k), "open", a, b, k) for a in here for b in here if a != b
                 for k in KINDS if k != "task" or a == LEAD]
        for rid, r in self.requests.items():
            if r["ball"] not in ("other", "asker") or r["asker"] not in here or r["other"] not in here:
                continue
            kind = r["kind"]
            if r["ball"] == "other":
                found.append((("answer", kind, r["sent"]), "answer", rid))
                if kind in BACK:
                    found.append((("back", kind, r["sent"]), "back", rid))
            else:
                found.append((("followup", kind), "followup", rid))
            found.append((("cancel", kind, "waiting" if r["ball"] == "other" else "sent back"), "cancel", rid))
        found += [(("read",), "read", a) for a in here if self.unread[a]]
        unsent = "a reply left unsent" if len(self.log) % 2 == 0 else "nothing left unsent"  # of step len + 1
        found += [(("restart", unsent), "restart", a) for a in here]
        if len(self.left) < 2:
            before = f"{len(self.left)} left before"
            found += [(("leave", self.holds(a), before), "leave", a) for a in here if a != LEAD]
        return found

    def holds(self, agent: str) -> str:  # what a person has when leaving, the most telling first
        if self.open_for(agent):
            return "with open requests"
        if self.unread[agent]:
            return "with unread messages only"
        return "with a draft or saved notes only" if self.drafts[agent] or agent in self.saved else "with nothing"

    def open(self, asker: str, other: str, kind: str) -> None:
        rid = f"r{len(self.requests) + 1}"
        head = ["task", "--force"] if kind == "task" else ["send", "--kind", kind]
        self.run(*head, "--from", asker, "--to", other, "--meta", f"request_id={rid}", "-m", "go")
        self.requests[rid] = {"kind": kind, "asker": asker, "other": other, "ball": "other", "news": set(),
                              "sent": "first round", "sent_back": False}  # "news": who has a reply unread
        self.unread[other] += 1

    def answer(self, rid: str) -> None:
        r = self.requests[rid]
        self.run("reply", "--from", r["other"], "--to-request", rid, *ANSWER[r["kind"]], "-m", "answer")
        r["ball"] = "answered"
        r["news"].add(r["asker"])
        self.unread[r["asker"]] += 1

    def back(self, rid: str) -> None:
        r = self.requests[rid]
        self.run("reply", "--from", r["other"], "--to-request", rid, *BACK[r["kind"]], "-m", "which?")
        r["ball"] = "asker"
        r["news"].add(r["asker"])
        r["sent_back"] |= r["kind"] == "question"
        self.unread[r["asker"]] += 1

    def followup(self, rid: str) -> None:
        r = self.requests[rid]
        self.run("reply", "--from", r["asker"], "--to-request", rid, "--kind", "message", "-m", "this one")
        r["ball"], r["sent"] = "other", "after a follow-up"
        r["news"].add(r["other"])
        self.unread[r["other"]] += 1

    def cancel(self, rid: str) -> None:
        r = self.requests[rid]
        self.run("rescind", "--from", r["asker"], "--to-request", rid)
        r["ball"] = None
        self.unread[r["other"]] += 1
        self.unread[r["asker"]] += r["sent_back"]

    def read(self, agent: str) -> None:
        self.run("drain", "--for", agent, "-n", "1000")
        self.unread[agent] = 0
        for r in self.requests.values():
            r["news"].discard(agent)

    def restart(self, agent: str) -> None:
        """An agent's session ends: it saves its conversation state, and sometimes leaves a reply unsent."""
        self.run("checkpoint", "save", "--for", agent)
        self.saved.add(agent)
        if len(self.log) % 2:  # every other story position leaves a draft behind
            folder = self.root / ".agenttalk" / "state" / "reply-drafts" / agent
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"draft-{len(self.log)}.md").write_text("not sent\n", encoding="utf-8")
            self.drafts[agent] += 1

    def leave(self, agent: str) -> None:
        self.run("roster", "retire", agent)
        self.present.remove(agent)
        self.left.append(agent)

    def open_for(self, agent: str) -> list[tuple[str, str]]:
        out = []
        for rid, r in self.requests.items():
            if agent not in (r["asker"], r["other"]) or r["ball"] is None:
                continue
            if agent in r["news"]:
                out.append((rid, "has a reply it has not read"))
            elif r["ball"] != "answered":
                out.append((rid, "owes the answer" if r[r["ball"]] == agent else "is waiting for the answer"))
        return out

    def expected(self) -> set[str]:
        """The warning lines the record says a reset must print."""
        lines = set()
        for agent in self.present:
            lines |= {f"request {rid}: {agent} {words}" for rid, words in self.open_for(agent)}
            if self.unread[agent]:
                lines.add(f"{agent} has {self.unread[agent]} unread message(s)")
            if self.drafts[agent]:
                lines.add(f"{agent} has {self.drafts[agent]} unsent reply draft(s)")
            if agent in self.saved:
                lines.add(f"{agent} has a saved conversation state")
        gone = [a for a in self.left if self.open_for(a) or self.unread[a] or self.drafts[a] or a in self.saved]
        if gone:
            requests = {rid for a in self.left for rid, _ in self.open_for(a)}
            lines.add(
                f"{len(gone)} agent(s) no longer on the team also have open work: {len(requests)} request(s), "
                f"{sum(self.unread[a] for a in self.left)} unread message(s), "
                f"{sum(self.drafts[a] for a in self.left)} unsent reply draft(s), "
                f"{sum(a in self.saved for a in self.left)} saved conversation state(s)"
            )
        return lines

    def kept(self) -> tuple:  # the session and every message, byte for byte
        messages = (self.root / ".agenttalk" / "messages").glob("*.json")
        return Store(self.root).load_config()["session_id"], {p.name: p.read_bytes() for p in messages}

    def finish(self) -> tuple:
        want, before = self.expected(), self.kept()
        rc, _, warned = self.run("reset", ok=())
        after = self.kept()
        if rc != (2 if want else 0):
            self.wrong.append(f"reset: record exit {2 if want else 0}, agenttalk exit {rc}")
        if want and after != before:
            self.wrong.append("reset warned, and the session or a message did not stay where it was")
        if not want and (after[0] == before[0] or after[1]):
            self.wrong.append("reset with nothing open did not start a fresh session")
        got = {line[4:] for line in warned.splitlines() if line.startswith("  - ")}
        for words, lines in (("not warned about: ", want - got), ("warned about, not in the record: ", got - want)):
            self.wrong += [words + re.sub(r"\d+", "N", line) for line in lines]
        return (("end", "open work" if want else "nothing open"),)
