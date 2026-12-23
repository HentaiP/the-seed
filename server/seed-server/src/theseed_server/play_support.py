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

from .play import SupportUnavailable, segments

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


def _check_ancestors(path: str) -> None:
    """(POSIX) Every directory above an absolute persona path is root's or the server user's, and none but its owner
    may change what it holds, unless it is sticky (no one else may then rename or remove the server's entries): no
    other user can swap a directory of the path for one of theirs."""
    me = os.geteuid()
    directory = os.path.dirname(path)
    while True:
        try:
            info = os.stat(directory)
        except OSError as failure:
            raise PersonaError(f"play.support.persona_file: a directory above it cannot be read "
                               f"({failure.strerror or 'error'})") from None
        if info.st_uid not in (0, me) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise PersonaError("play.support.persona_file: a directory above it may be changed by another user "
                               "(keep it in directories only the server's user or root may write)")
        parent = os.path.dirname(directory)
        if parent == directory:
            return
        directory = parent


def load_persona(data, name: str) -> str:
    """The persona text: `name` relative to `<data>/secrets/` (read as privately as a secret), or, on POSIX, an
    absolute path to a regular file that only the server's user may read: owned by it, no group or other permission,
    one link, no link as its last part, in directories no other user may change (`_check_ancestors`), opened without
    waiting (a FIFO never holds the start). Elsewhere a persona is a file below `<data>/secrets/` alone (its privacy is
    checked there as a secret's)."""
    if os.path.isabs(name):
        if os.name != "posix":
            raise PersonaError("play.support.persona_file is a file name below <data>/secrets/ on this system (an "
                               "absolute path's privacy cannot be checked here)")
        _check_ancestors(name)
        try:
            fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError as failure:
            raise PersonaError(f"play.support.persona_file cannot be opened ({failure.strerror or 'error'})") from None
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

    def messages(self, identity: dict, text: str, context) -> list[dict]:
        facts = {"玩家": {"角色名": identity.get("character_name"), "語言": identity.get("locale")},
                 "狀態": context.me, "世界": context.world, "公告": list(context.announcements),
                 "最近的回合": list(context.turns)}
        out = [{"role": "system", "content": self.persona + "\n\n" + RULES},
               {"role": "user", "content": "玩家資料：\n" + json.dumps(facts, ensure_ascii=False)}]
        for earlier in context.conversation:
            if earlier.get("text") and earlier.get("reply"):
                out.append({"role": "user", "content": earlier["text"]})
                out.append({"role": "assistant", "content": json.dumps({"reply": earlier["reply"]},
                                                                       ensure_ascii=False)})
        out.append({"role": "user", "content": text})
        return out

    def answer(self, identity: dict, text: str, context) -> list[str]:
        """The reply, or SupportUnavailable, which says whether the model answered at all (`answered`): an answer that is
        not what was asked for, or is no JSON, cost a call and was no outage's."""
        messages, answered = self.messages(identity, text, context), False
        for _ in range(self.attempts):
            found, trouble = None, None
            with judged() as verdict:             # (JSON without a reply in it is a call nothing came of)
                try:
                    found = self.model.chat_json(messages, REPLY_SCHEMA, "support_reply")
                except Exception as failure:      # noqa: BLE001 - the transport's failure: the message fails
                    trouble = failure
                reply = found.get("reply") if isinstance(found, dict) else None
                verdict.failed = not isinstance(reply, str) or not reply.strip()
            # only now that the call is told is the service, whose lock a stop may hold as it writes what calls used
            if trouble is None or isinstance(trouble, DECODE_ERRORS) and not isinstance(trouble, TRANSPORT_ERRORS):
                answered = True
                self.heard()
            if trouble is not None:
                raise SupportUnavailable(type(trouble).__name__, answered=answered)
            if not verdict.failed:
                return segments(reply.strip())
        raise SupportUnavailable("no reply", answered=answered)
