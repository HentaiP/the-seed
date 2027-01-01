"""A fight as a player writes it and reads it: which lines begin one and what a line does in one, what the writer is told of a round
that is worked out already, and the engine's own words of it.

Rules belong to `theseed.world.combat`. Only an affirmative move plays a round, and a writer
is asked to describe it only after it has been resolved.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache

from theseed.core.sections import SEC_FIGHT, SEC_FOES
from theseed.core.text import IN_TRADITIONAL, as_read, dump_json
from theseed.core.types import SHIELD, Foe, Hero, Item
from theseed.pack.trades import name_words
from theseed.world.bag import carried, in_hand, worn
from theseed.world.combat import DRINK, FELL, FLED, FLEE, GUARD, HEAVY, MAX_TOLD, STRIKE, WON, Round, coming
from theseed.world.state import World

from .fight_prose import Manner, Teller
from .gate import ROUND, message_body
from .trading import _named

#: a move by the word a player presses or writes
MOVE_NAMES = {STRIKE: "攻擊", GUARD: "防守", HEAVY: "重擊", FLEE: "逃跑"}
NAMES = {**MOVE_NAMES, DRINK: "喝藥"}
#: what the engine's lines say where a fight is over: a blow at nobody after them is no new one
OVER_MARKS = WON_MARK, FELL_MARK, FLED_MARK = "〔勝利〕", "〔你倒下了〕", "〔戰鬥結束〕"
#: what a player is told whose line is none of them
ASK_MOVE = "一次說一件事就好，請再選一招。"
#: why a line in a fight plays no round -> what the player is told: it is no move; it drinks, and they are whole, or have none of it, or drank just now
NO_ROUND = {"fight_move": ASK_MOVE, "fight_unhurt": "你沒有受傷，現在不用喝。", "fight_no_drink": "你身上沒有這種藥。",
            "fight_drink_wait": "剛喝過，要再過幾回合才能喝。"}

# Match names before verbs. Only the scanner emits F and I (input is case-folded).
@lru_cache(maxsize=8)
def _dictionary(foes, items):
    words = [(as_read(name), kind, (i, name)) for kind, group in (("F", foes), ("I", items))
             for i, names in enumerate(group) for name in names if as_read(name)]
    index = {}
    for entry in sorted(words, key=lambda row: -len(row[0])):
        index.setdefault(entry[0][0], []).append(entry)
    return index


def objects(world):
    return tuple((i.name, *i.aliases) for i in (world.zone.items or {}).values()) + ((world.hero.wields,),) if world.hero else ()


def _scan(line, foes, items):
    names = _dictionary(tuple((f.name, *f.aliases) for f in foes), items)
    text, joined = name_words(line)
    out, targets, gear = [], [], []
    at = 0
    while at < len(text):
        for word, kind, value in names.get(text[at], ()):
            if at not in joined and at + len(word) not in joined and text.startswith(word, at):
                (targets if kind == "F" else gear).append(value)
                out.append(kind)
                at += len(word)
                break
        else:
            out.append(text[at])
            at += 1
    return "".join(out), targets, gear


_BLOWS_TOLD = re.compile("倒[下地在]|撲倒|打倒|砍|刺|劈|斬|捅|打中|擊[中倒敗退殺]|命中|傷|血|死|斃|屍|不動了|沒了(?:氣|動靜)|逃|竄|趕走|退回")
_STRIKE = ("攻擊|解決|反擊|還手|出手|挺槍|揮[劍刀槍斧棍拳砍斬擊]|一[刀劍槍拳]|出[劍刀拳槍]|"
           "擊倒|打倒|偷襲|迎戰|挑戰|狩獵|獵殺|再來一次|再來|劈砍|"
           "[打砍斬劈刺捅戳揍踢踹蹬踩撞搥捶敲削剁割射殺宰推絆掐咬摔丟扔擲投砸]")
_HEAVY = "重擊|重斬|跳劈|劍技|蓄力攻擊|全力攻擊"
_BLOW = re.compile(f"{_HEAVY}|{_STRIKE}")
_GUARD = "防[守禦備住]|擋住?|格擋|架住|招架|彈反|閃避?|閃開|躲開?|避開|側身|翻滾|舉盾|後退|退後|守住|戒備"
_FLEE = "逃跑?|跑開|撤[退離走]|溜走|閃人|脫[離身]|離開這[裡里]|離開|退出|往後跑|全力逃跑|轉身就跑"
_MOVE = re.compile(
    rf"我?(?:現在|馬上|立即|立刻|先|直接|要|想|又|再)?"
    rf"(?:(?:[用拿]I)?(?P<hit>(?:{_HEAVY}|{_STRIKE})[F牠]?|[朝向對][F牠](?:{_HEAVY}|{_STRIKE}))(?:一[刀劍槍拳腳下次])?"
    rf"|(?P<guard>{_GUARD})|(?P<flee>{_FLEE}))")
_EDGES = " ,。.!、;~啊呀吧啦"


@dataclass(frozen=True)
class _Order:
    move: str
    words: str
    target: tuple[int, str] | None
    weapon: str = ""


def _weapon(world, gear, text):
    kinds = set(re.findall("[揮出一挺]([劍刀槍斧棍])", text))
    technique = "劍技" in text
    if technique:
        kinds.add("劍")
    if len(kinds) > 1:
        return None
    items = list((world.zone.items or {}).values())
    if not any(i.weapon is not None for i in items):
        held = as_read(world.hero.wields)
        if technique and not held.endswith("劍"):
            return None
        named = as_read(gear[0][1]) if gear else ""
        return "" if (not named or held == named) and (not named or not kinds or named.endswith(tuple(kinds))) else None
    weapons = [i for i in items if i.weapon is not None and world.bag["items"].get(i.id)]
    if gear:
        i, name = gear[0]
        chosen = next((w for w in weapons if (i < len(items) and w == items[i] and name in (w.name, *w.aliases)) or
                       (i == len(items) and as_read(name) == as_read(f"一{w.unit}{w.name}"))), None)
        if chosen is None or kinds and not any(as_read(n).endswith(tuple(kinds)) for n in (chosen.name, *chosen.aliases)):
            return None
        return chosen.name
    matches = [w for w in weapons if any(as_read(n).endswith(tuple(kinds)) for n in (w.name, *w.aliases))]
    if len(matches) > 1 or (technique and not matches):
        return None
    return matches[0].name if matches else ""


def _order(line, foes=(), items=(), world=None):
    # A button has a fixed verb, even if a name shares it.
    line = line.strip()
    for move, label in MOVE_NAMES.items():
        if line == label:
            return _Order(move, label, None)
    if line.startswith(MOVE_NAMES[STRIKE]):
        for i, foe in enumerate(foes):
            if line == MOVE_NAMES[STRIKE] + foe.name:
                return _Order(STRIKE, MOVE_NAMES[STRIKE] + "F", (i, foe.name))
    text, targets, gear = _scan(line, foes, items)
    text = text.strip(_EDGES)
    if not (m := _MOVE.fullmatch(text)):
        return None
    move = GUARD if m["guard"] else FLEE if m["flee"] else HEAVY if re.search(_HEAVY, m["hit"]) else STRIKE
    weapon = _weapon(world, gear, text) if world and move in (STRIKE, HEAVY) else ""
    if weapon is not None:
        return _Order(move, text, targets[0] if targets else None, weapon)


def read_move(line: str, foe: Foe | None = None) -> str | None:
    order = _order(line, [foe] if foe else [])
    return order.move if order else None


#: a word for drinking, anywhere in a line: out of a fight, where nothing hangs on it but who tells the turn
_SIPS = re.compile("[喝灌吞飲]")


def _drunk(line: str, items) -> Item | None:
    """Only an entire drink order may spend a bottle. Prefer the literal name before stripping a unit."""
    if len(line.strip().splitlines()) != 1:
        return None
    said, cures = as_read(line.strip()).strip(_EDGES).removeprefix("我"), [item for item in (items or {}).values() if item.heals]
    return next((item for some in ("", "一{}") for item in cures for name in (item.name, *item.aliases) if re.fullmatch(
        "喝" + re.escape(some.format(as_read(item.unit)) + as_read(name)) + rf"(?:\(剩\d+{re.escape(as_read(item.unit))}\))?[.。!~]*", said)), None)


def in_fight(world: World, line: str) -> tuple[str | None, Item | None, str]:
    """(what a line does in the fight the player is in, None where no round is played of it; what they drink with it; why there is none, of NO_ROUND)"""
    fight, foe = world.fighting()
    drink = _drunk(line, world.zone.items)
    if drink is None:
        foes = [foe, *(other for other in world.foes.values() if other.id != foe.id)]
        order = _order(line, foes, objects(world), world)
        valid = order and (not order.target or order.target[0] == 0)
        return order.move if valid else None, None, "fight_move"
    if drink not in carried(world) or fight["hp"] >= world.hero.hp:
        return None, None, "fight_no_drink" if drink not in carried(world) else "fight_unhurt"
    return (None, None, "fight_drink_wait") if _too_soon(fight, drink) else (DRINK, drink, "")


def _too_soon(fight: dict, item: Item) -> bool:
    """Whether it is not yet so many rounds since the player drank (`Item.wait`)."""
    deadline = fight.get("drink_at")
    if isinstance(deadline, int):
        return fight["round"] < deadline
    # Older saves use the wait of the *next* drink.
    last = deadline["last"] if deadline else last_drink(fight)
    return last is not None and fight["round"] - last <= min(item.wait, MAX_TOLD)


def last_drink(fight: dict) -> int | None:
    """The last round with a drink, before clearing a legacy log."""
    return next((fight["round"] - age for age, word in enumerate(reversed(fight["told"]["log"]), 1)
                 if age < fight["round"] and word.startswith(_DONE[DRINK])), None)


def unhurt(world: World, line: str) -> tuple[str, list[str]] | None:
    """(what one is told who is in no fight and speaks of drinking what they have that heals, what they may do): nobody is hurt outside of one, so nothing
    of it is used up, and the engine says so whatever else is in the line: a writer would have it drunk, and it is there still. One who says that they
    do not drink it is told so too, and loses nothing by it."""
    said = line.translate(IN_TRADITIONAL)
    if not _SIPS.search(said) or not any(item.heals for item in carried(world)):
        return None
    named = _named(world.zone, line)
    drink = next((item for item in carried(world) if item.heals and item.id in named), None)
    if drink is None:
        return None
    more = "" if _drunk(line, world.zone.items) else "其他的事請再寫一次。"
    return f"{NO_ROUND['fight_unhurt']}{drink.name}{_left(world, drink)}還在。{more}", ["四處看看", "找附近的人說說話"]


def _left(world: World, item: Item) -> str:
    return f"（剩 {world.bag['items'][item.id] - (item.id == world.drunk)} {item.unit}）"


#: how a player may say that they do it (`fight_prose.LINES`), the first that is said; the engine tells it in its own words
_HOW = {"throw": "丟|扔|擲|投|砸", "kick": "踢|踹|蹬|踩|一腳", "ram": "撞", "fist": "拳|揍|搥|捶", "grapple": "推|絆|掐|咬|摔"}
_HOW_OFF = {"parried": "擋|架住|招架|彈反|盾", "dodged": "閃|躲|避|側身|翻滾|後退|退後"}


def manner(line: str, foe: Foe, items=()) -> Manner:
    """How a line says that it does its move: by lists of what may be said, never a word of the line itself."""
    order = _order(line, [foe], items)
    move, clause = (order.move, order.words) if order else (None, "")
    said = _HOW if move in (STRIKE, HEAVY) else _HOW_OFF if move == GUARD else {}
    kind = min(((at.start(), kind) for kind, words in said.items() if (at := re.search(words, clause)) is not None), default=(0, None))[1]
    bare = kind == "dodged" if move == GUARD else kind is not None
    return Manner(kind, bare or "盾" in clause)


def _attacked(line, foes, items=(), world=None):
    order = _order(line, foes, items, world)
    if not order or order.move not in (STRIKE, HEAVY):
        return None
    return order.target


def begins(world: World, line: str) -> tuple | None:
    if world.hero is None:
        return None
    foes = list(world.foes.values())
    target = _attacked(line, foes, objects(world), world)
    return next((entry for entry in world.foes_here() if entry[0] == foes[target[0]]), None) if target else None


def named_here(world: World, line: str) -> str | None:
    foes = list(world.foes.values())
    targets = _scan(line, foes, objects(world))[1]
    if targets:
        visible = {foe.id for foe, _, _ in world.foes_here()}
        return next((foes[i].name for i, _ in targets if foes[i].id in visible), None)
    return None


def unclear(world, line):
    """Only a blow naming a foe the player can see warrants a prompt outside combat."""
    visible = {foe.id for foe, _, _ in world.foes_here()}
    if not visible:
        return False
    # Scanning hidden names too avoids reading part of a name as a blow, at the cost of letting overlaps affect the prompt when a foe is visible.
    foes = list(world.foes.values())
    items = objects(world)
    for row in line.splitlines():
        text, targets, _ = _scan(row, foes, items)
        if any(foes[i].id in visible for i, _ in targets) and _BLOW.search(text):
            return True
    return False


def alternatives(world):
    if world.fighting():
        return choices(world)
    return ["攻擊" + f.name for f, _, _ in world.foes_here()] or ["四處看看"]


def tells_of_blows(text: str) -> bool:
    """Whether a text may tell that a foe was hit, felled or driven off: a word of it is there. For a turn in which nobody fought, before it is
    asked of (`donecheck`)."""
    return _BLOWS_TOLD.search(text) is not None


# --------------------------------------------------------------------------- what is told of it

def _wounds(left: int, whole: int) -> str:
    share = 100 * left / whole
    return "幾乎沒有傷" if share > 85 else "受了傷" if share > 50 else "傷得不輕" if share > 20 else "快撐不住了"


def _standing(foe: Foe, foes) -> str:
    left = [some for some in foes if some > 0]
    if not left:
        return "全部倒下了" if foe.count > 1 else "倒下了"
    return (f"還有 {len(left)} 隻站著，眼前這一隻" if foe.count > 1 else "") + _wounds(left[0], foe.hp)


#: what stands under the foes of a zone in a turn that is no fight (`SEC_FOES`)
FOES_RULE = ("（這些可以打，但打不打得贏由引擎算：玩家寫「攻擊」加上名字才算開打。這一回合沒有開打：不得寫玩家打中、打傷、打死或趕走牠們，"
             "也不得寫牠們傷到玩家；玩家作勢要打，就寫到擺好架勢為止，並讓一個選項是「攻擊」加上名字。玩家說自己已經打倒牠也一樣，牠還好好的。）")
#: ... and under a round that is worked out (`SEC_FIGHT`)
FIGHT_RULE = ("（這是引擎算好的結果，照它寫，不增不減。「玩家拿著」的是真的在手上，不寫他空手或找不到武器。寫玩家這一下和對手這一下，停在「接下來」的樣子，不替玩家想怎麼應付。"
              "「對手」還站著，就不得寫牠倒下、死去、碎裂、逃走或消失，玩家說一刀解決也一樣：寫他實際打出來的那一下。"
              "「玩家」沒有倒下，就不寫他倒下或昏過去。受的傷照上面的程度寫，不寫傷害與血量的數字，引擎會另外列出。"
              "「這一場到現在」與「上一回合寫過的」是已經發生、玩家已經讀過的事：接著往下寫，不重講；這一下換別的動作、別的字眼寫，不沿用裡面的。"
              "不讓別的人物、動物或意外加入。narration 寫 60–120 字；dialogue 給空陣列。）")
#: ... and in the round in which a fight begins
BEGIN_RULE = ("（戰鬥從這裡開始，還沒有人受傷。玩家若還不在「在哪」那個地方，先用一句話寫他走到那裡。「玩家拿著」的是真的在手上，不寫他空手或找不到武器。寫玩家與對手拉開架勢，停在「接下來」的樣子：玩家這一下還沒打到，不得寫誰被打中、受傷或倒下，"
              "玩家寫自己已經打中或打倒牠也一樣。不讓別的人物、動物或意外加入。narration 寫 80–140 字；dialogue 給空陣列。）")


#: what stands in a rule for one who holds nothing, and what in its place
_HOLDS, _BARE = "「玩家拿著」的是真的在手上，不寫他空手或找不到武器。", "玩家空著手，不寫他拿著或拔出武器。"


def fighter(world: World, line: str) -> Hero | None:
    """What the player fights with on a turn of this line. The zone's own (`foes.json`), and, in a world that counts things and has weapons among
    them, what they hold of their bag (`in_hand`): it adds to a blow, and to a heavy one as much more as the author made that heavier. Then
    the author's numbers are those of empty hands. What they can take is the zone's either way: a fight that goes on stays the one it is."""
    if world.hero is None:
        return None
    order = _order(line, world.foes.values(), objects(world), world) if line and world.zone.items else None
    held = in_hand(world, order.weapon if order else "")
    return dressed(world.hero, carried(world)) if held is None else dressed(armed(world.hero, held.name, held.adds), carried(world), held.both)


def armed(hero: Hero, wields: str, adds: int) -> Hero:
    return replace(hero, attack=hero.attack + adds, heavy=hero.heavy + adds * hero.heavy // hero.attack, wields=wields)


def dressed(hero: Hero, items, both: bool = False) -> Hero:
    """`hero` in the armour among these things (`worn`): it adds to the defense the author wrote. `both`: their weapon takes both hands,
    and there is none for a shield."""
    on = [item for item in worn(items) if not (both and item.part == SHIELD)]
    return replace(hero, defense=hero.defense + sum(item.armor for item in on), wears="、".join(item.name for item in on)) if on else hero


def _ruled(board: dict, hero: Hero, rule: str) -> tuple[dict, str]:
    """A board with what the player holds first, and the rule for it."""
    return {"玩家拿著": hero.wields or "什麼也沒有，空手", **({"玩家的護具": hero.wears} if hero.wears else {}), **board}, rule if hero.wields else rule.replace(_HOLDS, _BARE)


def fight_sections(world: World) -> list[str]:
    """What a request says of fighting in a zone that has foes: the round that is told, or whom one may fight; [] in every other zone."""
    if world.told_round is not None:
        board, rule = world.told_round
        return [SEC_FIGHT, dump_json(board, 1), rule]
    here = world.foes_here()
    return [SEC_FOES, dump_json([{"對手": foe.name, **({"在哪": at} if at else {}), **({"看得到": look} if look else {})} for foe, at, look in here], 1),
            FOES_RULE] if here else []


def tell(fight: dict, foe: Foe) -> str | None:
    """What is seen of what the foe is about to do, in one of its author's ways to say it (`_seen`); None while they are off balance."""
    move, tells = coming(fight, foe), fight["told"]["tells"]
    name, _, at = tells[-1].rpartition(":") if tells else ("", "", "0")
    return None if move is None else move.tell[int(at) % len(move.tell)] if name == move.id and at.isdecimal() else move.tell[0]


def _seen(fight: dict, foe: Foe) -> list[str]:
    """`tells` with the way what comes now is seen: the one that was seen longest ago, or never."""
    move, tells = coming(fight, foe), fight["told"]["tells"]
    if move is None:
        return tells
    ways = [f"{move.id}:{at}" for at in range(len(move.tell))]
    last = {way: n for n, way in enumerate(tells)}
    return [*tells, min(ways, key=lambda way: last.get(way, -1))][-MAX_TOLD:]


def _shares(done: Round, foe: Foe, hero: Hero) -> tuple[int, int]:
    """What is left of the foe, all of them together, and of the player, in percent."""
    return 100 * sum(done.foes) // (foe.hp * foe.count), 100 * done.hp // hero.hp


#: where a fight takes a turn, each once in it: the foe's big move came to nothing, one side has half of what it had, and a quarter
BROKE, HALF, LAST = BEATS = ("broke", "half", "last")
_DONE = {STRIKE: "s", HEAVY: "h", GUARD: "g", FLEE: "f", DRINK: "c"}
#: the ends of a word of the log: a writer told it
_WRITTEN_TURN = "w"


def turning(fight: dict, done: Round, foe: Foe, hero: Hero) -> list[str]:
    """Where the fight takes a turn in this round (BEATS), for the first time in it; [] in a round like any other. One that a writer told the round
    before of waits for the next, but for a big move that came to nothing: that is seen then or never."""
    told, least = fight["told"], min(_shares(done, foe, hero))
    came = [beat for beat, holds in ((BROKE, done.kept_off), (HALF, least <= 50), (LAST, least <= 25)) if holds and beat not in told["beats"]]
    return came if BROKE in came or not (told["log"] and told["log"][-1].endswith(_WRITTEN_TURN)) else []


def told_after(done: Round, foe: Foe, *, beats, used, written: bool) -> dict | None:
    """The fight after a round, with what was told of it, by a writer (`written`) or by the engine."""
    if done.fight is None:
        return None
    told = done.fight["told"]
    word = _DONE[done.did] + ("*" if done.kept_off else "x" if done.taken else "-") + "d" * done.felled + _WRITTEN_TURN * written
    return {**done.fight, "told": {"beats": [*told["beats"], *beats], "log": [*told["log"], word][-MAX_TOLD:], "used": list(used), "tells": _seen(done.fight, foe)}}


def round_said(fight: dict, done: Round, foe: Foe, hero: Hero, line: str = "", items=()) -> tuple[str, list[str]]:
    """(the engine's own telling of a round, in which the player wrote `line`; the sentences the fight has used after it)"""
    log, teller = fight["told"]["log"], Teller(foe, fight["seed"], done.number, fight["told"]["used"], manner(line, foe, items) if hero.wields else manner(line, foe, items)._replace(bare=True))
    theirs, own = _shares(done, foe, hero)
    text = teller.tell(done, apart=not log or log[-1][0] == _DONE[GUARD] and log[-1][1] != "*", foe_share=theirs, own_share=own, cost=100 * done.taken // hero.hp)
    return text, teller.used


def _some(n: int) -> str:
    return "好幾" if n > 10 else "零一兩三四五六七八九十"[n]


def so_far(fight: dict) -> str:
    """The rounds of a fight until now, as a writer is told them who tells none of them: in words, for a number it reads it writes."""
    log = fight["told"]["log"]
    count = {"玩家打中 {} 下": sum(word[0] in "sh" for word in log), "挨了 {} 下": sum(word[1] == "x" for word in log), "看準大招躲開 {} 次": sum(word[1] == "*" for word in log),
             "想逃沒逃掉 {} 次": sum(word[0] == "f" for word in log), "喝了 {} 次藥": sum(word[0] == "c" for word in log), "打倒 {} 隻": sum("d" in word for word in log)}
    return "，".join(what.format(_some(n)).replace(" ", "") for what, n in count.items() if n)


def last_told(history: list[dict]) -> str:
    """The engine's own telling of the round before, without its lines, from the dialogue as it is kept; "" when that turn was no such round, or is
    not kept any more."""
    return message_body(history[-1]).partition("\n\n〔")[0] if history and history[-1].get(ROUND) else ""


def begun(fight: dict, lately) -> dict:
    """A fight that begins, with the engine's sentences the player read lately (`Session.told_lately`) as used: else every boar of the day would fall into
    the same mud."""
    return {**fight, "told": {**fight["told"], "used": list(lately)}}


def begin_board(foe: Foe, hero: Hero, at: str, look: str) -> tuple[dict, str]:
    return _ruled({"對手": foe.name + (f"（{foe.count} 隻）" if foe.count > 1 else ""), **({"在哪": at} if at else {}), **({"看得到": look} if look else {}),
                   "接下來": foe.moves[0].tell[0]}, hero, BEGIN_RULE)


_DID = {STRIKE: "打中了對手", HEAVY: "用盡全力打中了對手", GUARD: "專心防守，沒有出手", FLEE: "想逃"}


def round_board(fight: dict, done: Round, after_it: dict | None, foe: Foe, hero: Hero, wakes: str, lately: str = "") -> tuple[dict, str]:
    """A round of `fight` as the writer is told it: in words alone, for a number it reads it writes, and with the engine's own telling of the
    round before (`lately`, `last_told`), which no history of a request has."""
    if done.end == FLED:
        theirs = "沒有追上來"
    elif done.end == WON:
        theirs = "來不及再出手，玩家這一下沒有受傷"
    elif done.foe_move is None:
        theirs = "站不穩，沒有出手，玩家這一下沒有受傷"
    else:
        theirs = f"照先前的樣子動手（{tell(fight, foe)}）：" + (
            "被玩家完全避開，自己站不穩" if done.kept_off else "沒有傷到玩家" if not done.taken else "被擋下大半，仍傷到玩家" if done.did == GUARD else "打中了玩家")
    after = {WON: foe.won, FELL: f"玩家倒下，然後醒來：{wakes}", FLED: "玩家脫身了，戰鬥結束"}.get(done.end)
    if after is None:
        after = tell(after_it, foe) or "對手站不穩，露出破綻"
    before = so_far(fight)
    return _ruled({**({"這一場到現在": before} if before else {}), **({"上一回合寫過的": lately} if lately else {}), "玩家這一下": "成功脫身" if done.end == FLED else "想逃，沒有成功" if done.did == FLEE else f"喝下{done.drunk.name}，傷好了一些，沒有出手" if done.did == DRINK else _DID[done.did]
            + ("，收招慢，來不及防備" if done.did == HEAVY and done.taken else "") + ("，那一隻倒下了" if done.felled and done.end is None else ""),
            "對手這一下": theirs, "對手": f"{foe.name}：{_standing(foe, done.foes)}",
            "玩家": "倒下了" if done.end == FELL else _wounds(done.hp, hero.hp), "接下來": after}, hero, FIGHT_RULE)


def _life(foe: Foe, foes, hp: int, hero: Hero) -> str:
    left = "、".join(str(some) for some in foes if some > 0) or "0"
    return f"{foe.name}　{left}／{foe.hp}" + (f"（剩 {sum(some > 0 for some in foes)} 隻）" if foe.count > 1 else "") + f"　　你　{hp}／{hero.hp}"


def _next_line(fight: dict, foe: Foe) -> str:
    return "接下來：" + (tell(fight, foe) or f"{foe.name}站不穩，這一回合不會出手。")


def begin_lines(fight: dict, foe: Foe, hero: Hero) -> str:
    """The engine's lines under the text of a fight that begins."""
    return f"〔戰鬥開始〕{foe.name}（Lv.{foe.level}）\n" + (f"護具：{hero.wears}\n" if hero.wears else "") + f"{_life(foe, fight['foes'], fight['hp'], hero)}\n{_next_line(fight, foe)}"


def round_lines(done: Round, after: dict | None, foe: Foe, hero: Hero, wakes: str, line: str = "", items=()) -> str:
    """The engine's lines under the text of a round: what each side lost, what they have left and what comes next. They are true whatever stands above.
    `line` is what the player wrote."""
    said = [f"你的{MOVE_NAMES[done.did]}造成 {done.dealt} 傷害。" if done.did in (STRIKE, HEAVY) else f"你喝了{done.drunk.name}，回復 {done.healed} 血。" if done.did == DRINK else "",
            "你逃掉了。" if done.end == FLED else "沒能逃掉。" if done.did == FLEE else "", "你看準了，完全避開。" if done.kept_off else "",
            f"你受到 {done.taken} 傷害。" if done.taken else ""]
    if foe.count > 1 and done.felled and done.end is None:
        said.append("打倒一隻。")
    end = {WON: WON_MARK + foe.won, FELL: FELL_MARK + wakes, FLED: FLED_MARK}.get(done.end)
    head = f"〔第 {done.number} 回合〕" + "".join(said)
    return "\n".join([head, _life(foe, done.foes, done.hp, hero), _next_line(after, foe) if end is None else end])


def begin_told(foe: Foe, look: str) -> str:
    """The engine's own telling, where no model's can be used."""
    return f"你朝{foe.name}擺好架勢。" + (look if not look or look[-1] in "。！？…" else look + "。")


def choices(world: World, fight: dict | None = None) -> list[str]:
    """What a player may do next in a fight that goes on: the four moves, and, of what they have that heals, to drink the first of the pack, with how much of
    it is left (after the round that is played, too), unless it is too soon for another. `fight`: as it goes on (None: as it is). Each of them is a line as it stands."""
    if (fight or world.fight)["hp"] >= world.hero.hp:
        return list(MOVE_NAMES.values())
    drink = next((item for item in carried(world) if item.heals and world.bag["items"][item.id] > (item.id == world.drunk) and not _too_soon(fight or world.fight, item)), None)
    return [*MOVE_NAMES.values(), *([] if drink is None else [f"喝{drink.name}{_left(world, drink)}"])]


# --------------------------------------------------------------------------- what a writer may not say of it

_DEAD = ("斷氣|斃命|死了|死去|死透|倒地不起|倒地身亡|癱倒在地|不再動彈|一動也?不動|屍體|身亡|一命嗚呼|化[成為作](?:碎片|光點|光芒|多邊形|無數)|碎[裂散]成|"
         "(?:徹底|應聲|轟然|就此)倒[下地]|倒下了|殺死了?|斬殺了?|擊殺了?|打死了?|秒殺了?|解決了|一分為二|劈成兩[半截]|砍成兩[半截]|身首")
_HURT_NOT = re.compile(r"(?:沒有?|並未|未|不|尚未|還沒|沒能|差點|險些|幾乎|彷彿|好像|像是|以為|想要|試圖|等著|等你|直到|才會)[^，。]{0,6}$")
_YOU_DOWN = re.compile("你(?:的身體|整個人|終於|當場|就這樣)?(?:倒下|倒地不起|昏[了過死]|失去意識|暈過去|死了|斷氣|沒了呼吸)")
_TAKEN_TOLD = re.compile("硬[接扛]|(?:撞|咬|打|刺|劃|抓)[中傷到]了?你|撞[上在]你|咬[進住]你|你[^，。]{0,4}(?:挨了|吃了)一?|震得你?(?:虎口|手臂|手腕)|(?:虎口|手臂)[^，。]{0,3}(?:發麻|一麻)")
_AWAY_TOLD = re.compile(r"你(?:終於|成功|順利|已經)?(?:逃[脫走掉出]|甩[開掉]了|脫[身離]了|跑遠了)|(?:逃走|跑走|離開|消失)了")
_HIT_TOLD = re.compile(r"(?:砍中|刺中|劈中|打中|擊中|命中|撞[中飛翻]|咬[中住]|濺[出起]?血|鮮血|傷口)")
_NUMBERS = re.compile(r"\d+\s*(?:點|傷害|hp|／|/\s*\d)|(?:傷害|血量|hp|生命值)[^，。\d]{0,6}\d+", re.I)


#: the offered actions, which a writer puts at the end of its text though they have a field of their own
_OFFERS = re.compile(r"\s*(?:你(?:現在|此刻|接下來)?可以[：:]|選項[：:]|choices).*", re.S | re.I)
#: what speaks of the answer, not of the fight
_ABOUT = re.compile(r"json|schema|narration|選項|正文|字數|輸出|本回合|這段話|系統說明", re.I)
#: more than this, and it is no telling of one round
MOST_CHARS = 400


def told_part(text: str) -> str:
    """The part of a writer's text that tells: without the actions it offers at its end, for what may be done next is the engine's to say."""
    return _OFFERS.sub("", text).strip()


def _said(pattern: re.Pattern, text: str) -> bool:
    """Whether a text says it, in a clause that does not take it back."""
    return any(not _HURT_NOT.search(clause[:found.start()]) for clause in re.split("[，。！？；\n]", text) for found in pattern.finditer(clause))


#: how a text says that somebody is off balance
_OFF = re.compile("站[不沒]|晃|歪|滑|跌|踉蹌|撐|打轉|失[去了]|重心|絆|翻|露出")


def _comes_to(last: str, coming: str | None, foe: Foe) -> bool:
    """Whether a text (`last`: what comes last in it) ends at what is to be seen now, of a foe that fights on: two characters of `coming` (`tell`; None: that they are off balance)
    in it. Whatever words it has for a death, one that tells of it has no more to tell of what they do next."""
    if coming is None:
        return _OFF.search(last) is not None
    for name in sorted((foe.name, *foe.aliases), key=len, reverse=True):
        coming, last = coming.replace(name, "，"), last.replace(name, "。")
    return any(re.fullmatch(r"\w\w", pair) and pair not in ("你的", "牠的", "一下", "起來") and pair in last for pair in map("".join, zip(coming, coming[1:])))


def contradiction(text: str, done: Round | None, coming: str | None = None, foe: Foe | None = None) -> str | None:
    """What a retry asks for where a text says what did not happen in the round (None: a fight that begins), or None. A list of ways to say
    it, and, with the `foe`, the one fact that needs none: they are alive, and the text has to come to what they do now (`coming`: `_comes_to`). What it
    misses the engine's own lines under the text still put right."""
    if _ABOUT.search(text) or len(text) > MOST_CHARS:
        return "上一段太長，或寫了敘事以外的說明。narration 只寫這一下發生的事，80–140 字；請重新輸出。"
    if _NUMBERS.search(unicodedata.normalize("NFKC", text)):
        return "上一段寫了傷害或血量的數字。數字由引擎列出，敘事裡不要寫；請重寫。"
    if foe is not None and (done is None or done.end is None) and not _comes_to(text[len(text) // 4:], coming, foe):       # (how it began may be how they stood before)
        return "上一段沒有寫到對手接下來的樣子。牠還活著，還在打；請重寫，停在「接下來」的樣子。"
    if done is None:
        if _said(re.compile(_DEAD), text) or _said(_YOU_DOWN, text) or _said(_HIT_TOLD, text):
            return "上一段寫成已經打中或分出勝負了。戰鬥才剛開始，還沒有人被打中；請重寫，停在「接下來」的樣子。"
        return None
    if done.end != WON and not done.felled and _said(re.compile(_DEAD), text):
        return "上一段寫成對手倒下或死了，但牠還站著。請照【引擎判定的戰鬥】重寫，寫牠還在、還要動手。"
    if done.end != FELL and _said(_YOU_DOWN, text):
        return "上一段寫成玩家倒下了，但他還站著。請照【引擎判定的戰鬥】重寫。"
    if done.kept_off and _said(_TAKEN_TOLD, text):
        return "上一段寫成玩家擋下或挨了這一下，但他完全避開了，什麼也沒碰到。請照【引擎判定的戰鬥】重寫。"
    if done.end is None and _said(_AWAY_TOLD, text):
        return "上一段寫成有人離開了戰鬥，但戰鬥還在繼續。請照【引擎判定的戰鬥】重寫。"
    return None


def view(world: World) -> dict | None:
    """The fight a player is in, as a page may show it (`shown`), or None when there is none."""
    on = world.fighting()
    return None if on is None else shown(*on, world.hero, choices(world, on[0]))


def shown(fight: dict, foe: Foe, hero: Hero, moves: list[str]) -> dict:
    """A fight as a page may show it, with what may be done in it (`choices`): names and numbers, and neither an id nor anything of what is still to come but what is seen of it."""
    return {"foe": foe.name, "level": foe.level, "round": fight["round"], "hp": fight["hp"], "hp_max": hero.hp, "foes": list(fight["foes"]),
            "foe_hp_max": foe.hp, "coming": tell(fight, foe), "moves": moves}
