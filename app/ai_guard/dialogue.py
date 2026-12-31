"""Short-lived Q&A context owned by the existing polling thread. Never persisted."""

import time
from collections import OrderedDict
from dataclasses import dataclass

PRESETS = {
    "dialogue_turns": (1, 3, 5, 8),
    "dialogue_minutes": (5, 15, 30, 60),
    "dialogue_chars": (1000, 2000, 4000),
}
MODES = {
    "personal": ("👤 独立记忆", "👤 Personal"),
    "reply": ("👥 回复共享", "👥 Shared replies"),
    "topic": ("💬 话题共享", "💬 Shared topic"),
}
DEFAULT_MODE = "reply"
SETTINGS = frozenset(("dialogue", "followups", "dialogue_mode", *PRESETS))
MAX_SESSIONS = 512
MAX_PER_GROUP = 128


@dataclass(frozen=True, slots=True)
class Turn:
    uid: int
    question_id: int
    answer_id: int
    parent: int
    origin: tuple[int, int]
    # Bounded provenance of the input, for clearing after earlier text has rolled off.
    dependencies: tuple[tuple[int, int, int], ...]
    topic_candidate: bool
    expires: float
    question: str
    answer: str


class Dialogues:
    """Store text once per author. Index answers for bounded cross-author traversal."""

    def __init__(self):
        self.rows = OrderedDict()
        self.answers = {}
        self.next_sweep = 0

    def _replace(self, key, turns):
        cid, _, topic = key
        for old in self.rows.get(key, ()):
            self.answers.pop((cid, topic, old.answer_id), None)
        if turns:
            self.rows[key] = turns
            for turn in turns:
                self.answers[cid, topic, turn.answer_id] = turn
        else:
            self.rows.pop(key, None)

    def _answer(self, key, answer_id, mode, now):
        cid, uid, topic = key
        turn = self.answers.get((cid, topic, answer_id))
        if turn and turn.expires <= now:
            self._live((cid, turn.uid, topic), now)
            return None
        if turn and (mode in ("reply", "topic") or turn.uid == uid):
            return turn
        return None

    def latest(self, key):
        """Most recently delivered answer in this forum topic, never a group transcript."""
        cid, _, topic = key
        now = time.monotonic()
        # Clearing a branch may expose an older last turn in a recently used row.
        # All turns in this group have the same TTL until settings clear them.
        newest = None
        for peer in self.rows:
            if peer[0] == cid and peer[2] == topic:
                for turn in reversed(self.rows[peer]):
                    if turn.topic_candidate:
                        if turn.expires > now and (newest is None or turn.expires >= newest.expires):
                            newest = turn
                        break
        return newest.answer_id if newest else 0

    def _live(self, key, now):
        turns = self.rows.get(key, ())
        if turns and turns[0].expires <= now:
            turns = [turn for turn in turns if turn.expires > now]
            self._replace(key, turns)
        return turns

    def sweep(self):
        now = time.monotonic()
        if self.rows and now >= self.next_sweep:
            self.next_sweep = now + 30
            for key in list(self.rows):
                self._live(key, now)

    def clear(self, cid, uid=None, topic=None, ids=None):
        """Invalidate linked answers across members while keeping sibling branches intact."""
        invalid = set(ids or ())
        if not self.rows:
            return invalid
        candidates = {}
        children = {}
        for key, turns in self.rows.items():
            if not matches(key, cid, topic=topic):
                continue
            candidates[key] = turns
            for turn in turns:
                if (ids is None and (uid is None or key[1] == uid)) or turn.question_id in invalid:
                    invalid.add(turn.answer_id)
                if turn.parent:
                    children.setdefault(turn.parent, []).append(turn.answer_id)
                    for author, qid, aid in turn.dependencies:
                        if (ids is None and author == uid) or qid in invalid or aid in invalid:
                            invalid.add(turn.answer_id)
                            break
        pending = list(invalid)
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in invalid:
                    invalid.add(child)
                    pending.append(child)
        for key, turns in candidates.items():
            kept = [turn for turn in turns if turn.answer_id not in invalid]
            if len(kept) != len(turns):
                self._replace(key, kept)
        return invalid

    def history(self, key, parent, config=None):
        """Follow exactly one branch and enforce limits across all participating authors."""
        now = time.monotonic()
        mode = config["dialogue_mode"] if config else "personal"
        budget = config["dialogue_chars"] if config else max(PRESETS["dialogue_chars"])
        limit = config["dialogue_turns"] if config else max(PRESETS["dialogue_turns"])
        chain = []
        while parent and len(chain) < limit:
            turn = self._answer(key, parent, mode, now)
            if not turn:
                break
            budget -= len(turn.question) + len(turn.answer)
            if budget < 0:
                break
            chain.append(turn)
            parent = turn.parent
        return chain[::-1]

    def remember(
        self, key, question_id, answer_id, parent, question, answer, config, *, topic_candidate=False
    ):
        if type(answer_id) is not int or answer_id <= 0 or not question or not answer:
            return
        now = time.monotonic()
        turns = list(self._live(key, now))
        if any(t.question_id == question_id or t.answer_id == answer_id for t in turns):
            return
        # A normal supergroup may identify a reply thread by its first post.
        # Keep only its IDs as the text of old turns rolls out of the window.
        origin = (question_id, answer_id)
        dependencies = ()
        if parent:
            previous = self._answer(key, parent, config["dialogue_mode"], now)
            if previous is None:
                return
            origin = previous.origin
            topic_candidate = previous.topic_candidate
            dependencies = (
                *previous.dependencies,
                (previous.uid, previous.question_id, previous.answer_id),
            )[-config["dialogue_turns"] :]
        budget = config["dialogue_chars"]
        question = question[: min(600, budget - 1)]
        answer = answer[: budget - len(question)]
        if not answer:
            return
        turns.append(
            Turn(
                key[1],
                question_id,
                answer_id,
                parent,
                origin,
                dependencies,
                topic_candidate,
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
                self._replace(peers[0], [])
        self._replace(key, turns)
        self.rows.move_to_end(key)
        while len(self.rows) > MAX_SESSIONS:
            self._replace(next(iter(self.rows)), [])


def project(turns, uid):
    """Label speakers only for shared context. Never send Telegram names or identifiers."""
    people = {}
    shared = any(turn.uid != uid for turn in turns)
    history = []
    for turn in turns:
        pair = {"question": turn.question, "answer": turn.answer}
        if shared:
            pair["speaker"] = (
                "current" if turn.uid == uid else people.setdefault(turn.uid, f"other{len(people) + 1}")
            )
        history.append(pair)
    return history


def matches(key, cid, uid=None, topic=None):
    return key[0] == cid and (uid is None or key[1] == uid) and (topic is None or key[2] == topic)
