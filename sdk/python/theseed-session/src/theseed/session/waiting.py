"""A player who waits for an hour of the day (「我等到天黑」): what a request says of how long that is.

The clock of a shared world runs by itself and no turn moves it (RFC-0003 §2.2), so nobody's waiting makes it night. What a
writer can do is let them begin to wait and say how long it will be, and it can say that only when it is told: in the
player's own minutes, for a world's hour may be much shorter than theirs. A host says how fast its clock runs
(`World.clock_rate`); without that, and for any line that waits for nothing, a request is what it always was.
"""

from __future__ import annotations

import functools
import re
import unicodedata

from theseed.world.state import World

from .daytime import span_text

_WRITTEN = str.maketrans("时点后还钟阳几么长过开黄来临为会觉离里裏间隔现问让说讲别没应该决备转撑发着晓",
                         "時點後還鐘陽幾麼長過開黃來臨為會覺離裡裡間隔現問讓說講別沒應該決備轉撐發著曉")
#: an hour of the day by its name
_HOUR = ("天[黑亮明]|入夜|日[出落]|太陽(?:下山|升起|出來)|黎明|破曉|黃昏|傍晚|清晨|早[上晨]|[上中下正]午|晚上|夜晚|夜裡|[深半午]夜|"
         "(?:明天|明早|明晚|隔天|隔日|第二天|翌日|今晚)(?:天亮|一早|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜裡)?")
#: what stands after an hour that is waited for: the end of the clause, or what is done then. (「晚上的市集」 is no hour, 「晚上好」 neither)
_THEN = "(?=$|再|才|就|時|的時候|為止|之後|以後|後|了|吧|來臨|降臨)"
#: what one does who lets the time go by, up to an hour
_LET = "等|睡|坐|躺|守|熬|撐|歇|待|留|休息|小睡|打盹|消磨時間|打發時間|快轉|跳"
#: ... unless it is said not to be done
_NOT = "(?<![不別沒])(?<![不別沒][想要用必能會可該])(?<!不[需應打][要該算])"
_ASKED = "多久|多長時間|什麼時候|何時|幾點"
#: a night that is slept through, and nothing else in the clause
_NIGHT = re.compile(r"(?:我們?)?(?:就|先|決定|打算|準備|要|想)*(?:(?:在|找)[^在找問哪]{1,8})?"
                    + _NOT + r"(?:過夜|過一[夜晚]|睡一[覺晚夜]|睡覺|休息一[晚夜])(?:吧|了|再說)?")
_CLAUSES = re.compile(r"[，,。．.！!？?、；;：:…~\s]+")
_SPOKEN = re.compile(r"「[^」]*」?|『[^』]*』?|“[^”]*”?|\"[^\"]*\"?")


@functools.lru_cache(maxsize=64)
def _patterns(names: tuple[str, ...]) -> tuple[re.Pattern, re.Pattern]:
    """(a clause that waits for an hour, a clause that asks how long it is until one), the phases of the zone among the hours."""
    hour = "(?:" + "|".join([_HOUR, *map(re.escape, names)]) + ")"
    return (re.compile(f"{_NOT}(?:(?:{_LET})[^到等不]{{0,8}}到(?:了)?|等著?|直到){hour}{_THEN}"),
            re.compile(f"(?:{_ASKED})(?:才|會|到|能|就|是)*{hour}$|天(?:還要?)?(?:{_ASKED})(?:才|會|要|就)*[黑亮](?:呢|啊)?$|"
                       f"(?:離|距離?)?{hour}(?:還要?|還有|要)?(?:多久|多長時間|(?:什麼時候|何時|幾點)(?:到|來))(?:呢|啊)?$"))


def _written(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().translate(_WRITTEN)


def waits(line: str, phases=()) -> bool:
    """Whether a player's line waits for an hour of the day (「在這裡等到天黑」), or asks how long it is until one (「還要多久才
    天亮？」); `phases` are the hours of the zone, by their names. A list of ways to say it, not a guess: a line that says it in
    another way is told nothing more than any other, where a line that does something else (「在夜市等他回答」) and were taken for
    one would be written as a wait. What is said to somebody is no waiting of one's own, but it may ask."""
    said = _written(line)
    names = tuple(sorted({_written(phase.name) for phase in phases if len(phase.name.strip()) > 1}))
    let, asks = _patterns(names)
    if any(asks.search(re.sub("[「」『』“”\"]", "", clause)) for clause in _CLAUSES.split(said)):
        return True
    return any(let.search(clause) or _NIGHT.fullmatch(clause) for clause in _CLAUSES.split(_SPOKEN.sub("，", said)))


def long_text(minutes: int) -> str:
    """How long `minutes` are, as one says it to somebody who waits: to five of them, and from an hour on as the clock of a
    request is told (`daytime.span_text`)."""
    if minutes < 5:
        return "不到 5 分鐘"
    if minutes < 58:
        return f"大約 {5 * round(minutes / 5)} 分鐘"
    return span_text(minutes).removesuffix("才").removesuffix("後")


def hours_ahead(world: World) -> dict | None:
    """What a request is told: the phase it is, and until each of the others how long in the player's own time. None where
    nobody can say (a clock that stands still, or whose pace the host does not tell), or where it is always the same."""
    ahead = [(phase.name, world.real_minutes(minutes)) for phase, minutes in world.phases_ahead()]
    if not ahead or any(minutes is None for _, minutes in ahead):
        return None
    out: dict[str, str] = {}
    for name, minutes in ahead:
        out.setdefault(name, long_text(minutes))
    return {"現在": world.phase()[0].name, "還要多久": out}


#: what stands under it
WAITING_RULE = ("（世界的時間照自己的速度走，這一回合不會快轉：寫他開始等、過了一小會兒，時段與光線仍是【引擎狀態】的樣子，不寫成已經到了。"
                "他在等或在問的那個時段大約還要多久，由旁白或在場的人照上面的字說出來，不換算成別的說法。）")
