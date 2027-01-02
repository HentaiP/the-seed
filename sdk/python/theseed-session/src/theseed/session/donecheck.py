"""Whether a text tells as done what did not happen in its turn: a step whose flag was not established, a foe nobody fought, a trade nobody made.

A writer is told so (`gate.undone_beat`, `fighting.FOES_RULE`, `trading.NOTHING_RULE`) and mostly goes by it; where it does not, the player
reads that they did it, and nothing came of it. So where the host has flags looked at (`Session.check_flags`), a text of such a turn is asked
of once, as a yes or no, of the Decision model. No other turn is: one that sets its flag, makes its trade or has nothing of the kind costs no
call more. What becomes of a yes is the engine's (`Session._act`): the text is written again once, and one that still says so, or of which
nobody could tell, goes out with a word of the engine's own that it does not count.
"""

from __future__ import annotations

from typing import NamedTuple

FLAG, FOE, TRADE = "flag", "foe", "trade"
QUESTION = "done"
INSTRUCTIONS = {
    FLAG: ("只看「敘事」：它有沒有寫成「條件」（沒有條件時看「任務」）裡這個旗標所要的事，已經在這一回合做成了？只寫到開始、一半、差一步、被攔下，或根本沒有提，答否。說不準，答否。"),
    FOE: "只看「敘事」：它有沒有寫成玩家已經打中、打傷、打倒、殺死或趕走了「對手」？只寫到擺好架勢、靠近、對峙，或對手自己離開，答否。說不準，答否。",
    TRADE: "只看「敘事」：它有沒有寫成玩家和別人之間，錢或東西已經換手了（付了錢、收下、買到、賣掉、送出）？只寫到問價、談價、拿起來看、準備付錢，答否。說不準，答否。"}
#: how sure of a yes, where the model says how sure it is. Low, for one too many costs a text and one missed is a player told of what is not so
#: (in a trial of 40 texts those that had it done were at 0.48 and more, and those that had not at 0.16 and less)
SURE = 0.3

#: what a writer is asked for again. `what`: the step as far as the player may be told of it, or the name of the foe
ASKS = {FLAG: "上一段寫成{what}已經做到了，但這一回合還沒有完成。請重寫：停在還沒做成的地方，讓玩家看得出做到哪裡、還差什麼，不要寫成已經做到。",
        FOE: "上一段寫成{what}被打中、倒下或趕走了，但這一回合沒有開打，牠還好好的。請重寫：停在擺好架勢為止，並讓一個選項是「攻擊{what}」。",
        TRADE: "上一段寫成錢或東西已經換手了，但這一回合沒有成交，錢和東西都還在原處。請重寫：停在談價或準備付錢為止，不寫收下、付清、交給誰。"}
#: what the engine says under a text that still tells it, where the turns after it read it too (`flagcheck.turns_before`); of a trade a host
#: has words of its own (`TurnResult.no_trade`)
SAID = {FLAG: "（這件事還沒有完成。）", FOE: "（{what}還好好的。要打，就寫「攻擊{what}」。）"}


def without_the_word(scene: dict) -> dict:
    """What a model wrote, without the engine's own word of a step (`says_so`). A quoted line alone is still dialogue."""
    def cut(text: str) -> str:
        return "\n".join(line for line in text.splitlines() if line != SAID[FLAG]).strip()
    return {**scene, "narration": cut(scene["narration"]), "dialogue": [{**said, "line": cut(said["line"]) or said["line"]} for said in scene["dialogue"]]}


def says_so(text: str) -> bool:
    """Whether the engine's word that a step is not finished stands under a turn's text: a line of its own, which no model's text has
    (`without_the_word`); one that quotes it in a sentence says nothing."""
    return SAID[FLAG] in text.splitlines()


class Undone(NamedTuple):
    """What did not happen in a turn: `kind`, what the Decision model is told of it, and what a player may read of it."""

    kind: str
    state: dict
    what: str = ""


def tells_it(decision, undone: Undone, text: str) -> bool | None:
    """Whether `text` tells it as done; None when that could not be found out, whatever the reason."""
    try:
        result = decision.evaluate({**undone.state, "敘事": text}, {QUESTION: {"type": "yes_no", "instructions": INSTRUCTIONS[undone.kind], "criteria": {}}})
    except Exception:                             # noqa: BLE001 - a Decision should not raise; if it does, nothing was found out
        return None
    return sure_yes(result, QUESTION, SURE)


def sure_yes(result, question: str, threshold: float) -> bool | None:
    answers = result.get("answers") if isinstance(result, dict) and result.get("status") == "selected" else None
    answer = answers.get(question) if isinstance(answers, dict) else None
    if not isinstance(answer, dict) or not isinstance(answer.get("yes"), bool):
        return None
    sure = answer.get("probability")
    if isinstance(sure, bool):
        return None
    return answer["yes"] and not (isinstance(sure, (int, float)) and sure < threshold)
