"""The built-in support of the play API (RFC-0004 §2.11): a text model given a persona and what one player may see.

    support = ModelSupport(text_model, persona_text)
    parts = support.answer(identity, text, context)      # the reply, as segments

What goes into the model is the persona (a file of the deployment, `play.support.persona_file`), the asking player's
`SupportContext` (their own state, turns, the world's public summary and announcements, their own earlier support
conversation) and their message. Nothing else: no tool, no other player, no memory across players. What comes back is
one JSON object `{"reply": text}`; the service cuts it to a length afterwards (`PlayService._reply`).

The persona is never in the repository: `server/examples/support-persona.example.md` is a neutral example of its form.
`load_persona` reads it from `<data>/secrets/<name>` (private to the server's user, like a secret) or from an absolute
path whose file only the server's user may read.
"""

from __future__ import annotations

import json
import os
import stat

from theseed.llm import DECODE_ERRORS, TRANSPORT_ERRORS, judged

from .play import SUPPORT_REPLY_MAX, SupportUnavailable, segments
from .play_outside import OthersMayChange, way_in

MESSAGES_MAX_BYTES = 128 * 1024
HISTORY_ITEM_MAX_BYTES = 16 * 1024
PERSONA_MAX_BYTES = 64 * 1024
REPLY_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["reply"],
                "properties": {"reply": {"type": "string"}}}
RULES = """\
你是這個遊戲的客服。只根據下面「玩家資料」回答這位玩家的問題，用玩家的語言、簡短而具體。
- 你看得到的只有這位玩家自己的狀態、回合、世界的公開摘要與公告、這位玩家先前和你的對話。不知道的事就說不知道，不要編造。
- 不提任何其他玩家，也不要猜測其他玩家做了什麼。
- 不替玩家行動、不改變世界；玩家不知道要做什麼時，根據他的狀態與任務給一兩個具體的建議。
- 只輸出一個 JSON 物件：{"reply": "回覆內容"}。"""


class PersonaError(ValueError):
    """The persona file cannot be used (the message says where and why, never what it holds)."""


def _directory_of(path: str) -> int:
    """(POSIX) The directory of an absolute persona path, open: every directory on the way to it, itself too, is root's or the
    server user's, and none but its owner may change what it holds, unless it is sticky (no one else may then rename or
    remove the server's entries): no other user can swap a directory of the path for one of theirs (`way_in`)."""
    try:
        return way_in(os.path.dirname(path), whole=True)[0]
    except OthersMayChange as found:
        raise PersonaError(f"play.support.persona_file: on the way to it, {found.path} {found.why} (keep it in directories only "
                           "the server's user or root may change)") from None
    except OSError as failure:
        raise PersonaError(f"play.support.persona_file: its directory cannot be reached ({failure.strerror or 'error'})") from None


def load_persona(data, name: str) -> str:
    """The persona text: `name` relative to `<data>/secrets/` (read as privately as a secret), or, on POSIX, an
    absolute path to a regular file that only the server's user may read: owned by it, no group or other permission,
    one link, no link as its last part, in directories no other user may change (`_directory_of`), opened without
    waiting (a FIFO never holds the start). Elsewhere a persona is a file below `<data>/secrets/` alone (its privacy is
    checked there as a secret's)."""
    if os.path.isabs(name):
        if os.name != "posix":
            raise PersonaError("play.support.persona_file is a file name below <data>/secrets/ on this system (an "
                               "absolute path's privacy cannot be checked here)")
        directory = _directory_of(name)
        try:
            fd = os.open(os.path.basename(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        except OSError as failure:
            raise PersonaError(f"play.support.persona_file cannot be opened ({failure.strerror or 'error'})") from None
        finally:
            os.close(directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise PersonaError("play.support.persona_file is not a regular file")
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PersonaError("play.support.persona_file must be the server's alone (its owner, mode 0600)")
            if info.st_nlink != 1:
                raise PersonaError("play.support.persona_file has another name (a hard link): keep one")
            raw = os.read(fd, PERSONA_MAX_BYTES + 1)
        finally:
            os.close(fd)
    else:
        if "\\" in name or name.startswith(".") or any(part in ("", ".", "..") for part in name.split("/")):
            raise PersonaError("play.support.persona_file is a file name below <data>/secrets/")
        try:
            raw = data.read_private(f"secrets/{name}", limit=PERSONA_MAX_BYTES + 1)
        except FileNotFoundError:
            raise PersonaError(f"play.support.persona_file: <data>/secrets/{name} does not exist") from None
        except PermissionError:
            raise PersonaError(f"play.support.persona_file: <data>/secrets/{name} is not private to the server's "
                               "user (mode 0600, in a directory of mode 0700)") from None
        except OSError as failure:
            raise PersonaError(f"play.support.persona_file cannot be read ({failure.strerror or 'error'})") from None
    if len(raw) > PERSONA_MAX_BYTES:
        raise PersonaError(f"play.support.persona_file is larger than {PERSONA_MAX_BYTES} bytes")
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise PersonaError("play.support.persona_file is not UTF-8 text") from None
    if not text:
        raise PersonaError("play.support.persona_file is empty")
    return text


class ModelSupport:
    """Support answered by a text model (`chat_json`) with a persona. One call per message, a second only when the
    first answer is not the JSON object asked for."""

    def __init__(self, model, persona: str, *, attempts: int = 2):
        self.model, self.persona, self.attempts = model, persona, attempts
        #: called as soon as the model answered, of use or not (the service sets it): a later call may outlast the message
        self.heard = lambda: None
        #: each request goes through it (the service sets it, one for all messages): it says when one may go out, and only then calls
        #: what it is given, which gives the request to make
        self.paced = lambda prepare: prepare()()

    def messages(self, identity: dict, text: str, context) -> list[dict]:
        def dump(value):
            return json.dumps(value, ensure_ascii=False)

        def size(value):
            return len(dump(value).encode("utf-8"))

        facts = {"玩家": {"角色名": identity.get("character_name"), "語言": identity.get("locale")},
                 "狀態": context.me, "世界": context.world, "公告": [], "最近的回合": []}
        system = {"role": "system", "content": self.persona + "\n\n" + RULES}
        question = {"role": "user", "content": text}

        def data():
            return {"role": "user", "content": "玩家資料：\n" + dump(facts)}

        remaining = MESSAGES_MAX_BYTES - size([system, data(), question])
        if remaining < 0:
            raise SupportUnavailable("support input too large")
        history = []
        for earlier in reversed(context.conversation):
            if not earlier.get("text") or not earlier.get("reply"):
                continue
            pair = [{"role": "user", "content": earlier["text"]},
                    {"role": "assistant", "content": dump({"reply": earlier["reply"]})}]
            cost = size(pair)  # the two brackets cost as much as the extra ", "
            if cost > min(remaining, HISTORY_ITEM_MAX_BYTES):
                break
            remaining -= cost
            history[:0] = pair
        for key, items in (("公告", context.announcements), ("最近的回合", context.turns)):
            for item in reversed(items):
                cost = size(dump(item)) - 2 + (2 if facts[key] else 0)  # JSON within a message
                if cost > HISTORY_ITEM_MAX_BYTES:
                    continue
                if cost > remaining:
                    break
                remaining -= cost
                facts[key].insert(0, item)
        return [system, data(), *history, question]

    def answer(self, identity: dict, text: str, context) -> list[str]:
        """The reply, or SupportUnavailable, which says whether the model answered at all (`answered`): an answer that is
        not what was asked for, or is no JSON, cost a call and was no outage's."""
        answered = False

        def prepare():
            """The request, of what is so right before it goes out (`SupportContext.fresh`)."""
            now = (identity, context) if context is None or context.fresh is None else context.fresh()
            if now is None:
                raise SupportUnavailable("the message is over")
            messages = self.messages(now[0], text, now[1])

            def request():
                with judged() as verdict:  # count a refusal before pacing the next request
                    found = self.model.chat_json(messages, REPLY_SCHEMA, "support_reply")
                    reply = found.get("reply") if isinstance(found, dict) else None
                    verdict.failed = not isinstance(reply, str) or not reply.strip()
                    return None if verdict.failed else reply.strip()
            return request

        for _ in range(self.attempts):
            try:
                reply = self.paced(prepare)
            except Exception as failure:      # noqa: BLE001 - the transport's failure: the message fails
                if isinstance(failure, DECODE_ERRORS) and not isinstance(failure, TRANSPORT_ERRORS):
                    answered = True
                    self.heard()
                raise SupportUnavailable(type(failure).__name__, answered=answered) from None
            answered = True
            self.heard()
            if reply:
                return segments(reply[:SUPPORT_REPLY_MAX])
        raise SupportUnavailable("no reply", answered=answered)
