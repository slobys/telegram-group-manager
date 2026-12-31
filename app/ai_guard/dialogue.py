"""Short-lived Q&A context owned by the existing polling thread. Never persisted."""

import time
from collections import OrderedDict
from dataclasses import dataclass

PRESETS = {
    "dialogue_turns": (1, 3, 5, 8),
    "dialogue_minutes": (5, 15, 30, 60),
    "dialogue_chars": (1000, 2000, 4000),
}
SETTINGS = frozenset(("dialogue", "followups", *PRESETS))
MAX_SESSIONS = 512
MAX_PER_GROUP = 128


@dataclass(frozen=True, slots=True)
class Turn:
    question_id: int
    answer_id: int
    parent: int
    origin: tuple[int, int]
    expires: float
    question: str
    answer: str


class Dialogues:
    """One bounded set of turns per group, sender and topic. Follow only explicit reply edges."""

    def __init__(self):
        self.rows = OrderedDict()
        self.next_sweep = 0

    def _live(self, key, now):
        turns = self.rows.get(key, ())
        if turns and turns[0].expires <= now:
            turns = [turn for turn in turns if turn.expires > now]
            if turns:
                self.rows[key] = turns
            else:
                del self.rows[key]
        return turns

    def sweep(self):
        now = time.monotonic()
        if self.rows and now >= self.next_sweep:
            self.next_sweep = now + 30
            for key in list(self.rows):
                self._live(key, now)

    def clear(self, cid, uid=None, topic=None, ids=None):
        """Also invalidate descendants of messages edited or removed by the bot."""
        if not self.rows:
            return
        for key in list(self.rows):
            if not matches(key, cid, uid, topic):
                continue
            if ids is None:
                del self.rows[key]
                continue
            invalid = set(ids)
            kept = []
            for turn in self.rows[key]:
                if turn.question_id in invalid or turn.answer_id in invalid or turn.parent in invalid:
                    invalid.add(turn.answer_id)
                else:
                    kept.append(turn)
            if kept:
                self.rows[key] = kept
            else:
                del self.rows[key]

    def history(self, key, parent):
        """Newest first during traversal. Return oldest first for validation and projection."""
        chain = []
        for turn in reversed(self._live(key, time.monotonic())):
            if turn.answer_id == parent:
                chain.append(turn)
                parent = turn.parent
                if not parent:
                    break
        return chain[::-1]

    def remember(self, key, question_id, answer_id, parent, question, answer, config):
        if type(answer_id) is not int or answer_id <= 0 or not question or not answer:
            return
        now = time.monotonic()
        turns = list(self._live(key, now))
        if any(t.question_id == question_id or t.answer_id == answer_id for t in turns):
            return
        # A normal supergroup may identify a reply thread by its first post.
        # Keep only its IDs as the text of old turns rolls out of the window.
        origin = (question_id, answer_id)
        if parent:
            previous = next((t for t in turns if t.answer_id == parent), None)
            if previous is None:
                return
            origin = previous.origin
        budget = config["dialogue_chars"]
        question = question[: min(600, budget - 1)]
        answer = answer[: budget - len(question)]
        if not answer:
            return
        turns.append(
            Turn(
                question_id,
                answer_id,
                parent,
                origin,
                now + 60 * config["dialogue_minutes"],
                question,
                answer,
            )
        )
        turns = turns[-config["dialogue_turns"] :]
        total = sum(len(t.question) + len(t.answer) for t in turns)
        while total > budget:
            oldest = turns.pop(0)
            total -= len(oldest.question) + len(oldest.answer)
        if key not in self.rows:
            peers = [k for k in self.rows if k[0] == key[0]]
            if len(peers) >= MAX_PER_GROUP:
                del self.rows[peers[0]]
        self.rows[key] = turns
        self.rows.move_to_end(key)
        while len(self.rows) > MAX_SESSIONS:
            self.rows.popitem(last=False)


def matches(key, cid, uid=None, topic=None):
    return key[0] == cid and (uid is None or key[1] == uid) and (topic is None or key[2] == topic)
