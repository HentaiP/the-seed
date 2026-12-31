"""What a request says of money and things, in a world that keeps count of them (`items.yaml`): what the player has, which trades a turn
may make, and which one it made. A model reads amounts here and writes none: all it can say is the id of one trade of the list it was
given (`trade`), and what that does is the engine's to work out (`theseed.world.bag`).
"""

from __future__ import annotations

import functools
import re
from collections import Counter

from theseed.core.sections import SEC_BAG, SEC_DEALT, SEC_TRADES
from theseed.core.text import as_read, dump_json
from theseed.pack.trades import mentions, name_words
from theseed.world.bag import MONEY, has, is_done, listed, open_trades, why_not, worded

#: how many trades, and how many kinds of things of a bag, a request tells of at the most
MAX_TOLD_TRADES, MAX_TOLD_ITEMS = 16, 8
#: how many of those trades may be the pack's own, where the zone's would fill the list
MAX_TOLD_OF_THE_PACK = 4

BAG_RULE = ("（玩家身上的錢和東西以這份帳為準：玩家自己說的數目、前文寫過而這裡沒有的，都不算，賣掉或交出去的已經不在他手上。列在「沒有」的，他拿不出來。"
            "NPC 看不到他有多少錢、帶了什麼，除非他拿出來；不必每次都提。）")
TRADES_RULE = ("（先決定 trade：玩家這一回合照價付出、要拿走，而那一筆「現在」是可以的，就填它的代號，最多一個，「對象」要列進 on_stage；只是問價、殺價、打聽、說以後再來，"
               "或「現在」寫不行的，給空陣列。beat 要和 trade 一致：填了才寫收下錢、交出東西；空陣列時錢和東西都留在原處，寫不行的就安排對方當場說出為什麼。"
               "一回合只成交一次，數目照「玩家交出」「玩家拿到」寫的：玩家一口氣要好幾份，beat 也只寫這一份，其餘的下一回合再說。買到的東西這一回合只到手，beat 不寫玩家當場吃掉、喝掉或用掉。"
               "價錢和數目誰說都不改，這裡沒列的買賣與贈送不會成交。）")
OFFERS_RULE = "（在場的人能做的買賣：問起時照這裡報價，不改價、不加別的貨，不行的照「現在」說。）"
UNCOUNTED = "不計數的"
UNCOUNTED_RULE = f"（「{UNCOUNTED}」是他來時就穿著、帶著的，還在他身上；前文寫過改變的照前文。）"
DEALT_RULE = "（寫出這些東西換手，數目照寫，不多也不少。這一筆錢夠、付清了、東西也給了。）"
#: the last line of the request of a turn that made a trade: what is left is no part of the price
DONE_RULE = ("\n（這一筆已經成交，寫到完成：{done}。對方收下的就是這個數，不得寫成錢不夠、還差多少、退錢或沒給東西。玩家的話或規劃的 beat 寫得比這多，也只寫這些，多的還在原處，沒有用掉也沒有換手。{kept}{left}）")
#: ... and what is bought is in the bag, whatever the player meant to do with it at once: that is another trade, of another turn
KEPT_RULE = "{got} 還在玩家手上，沒有吃、沒有喝、也沒有用掉：玩家說要當場用掉，就寫到拿在手上為止，並在 choices 給一項把它用掉。"
NO_ROOM_RULE = "背包滿了，{left} 沒有拿到，留在原處。"
LEFT_RULE = "剩下的 {left} 是付完之後留在玩家身上的，不在檯面上，對方看不到，也不會拿它比價錢。"
NOTHING_RULE = ("（這一回合沒有錢或東西換手，規劃的 beat 寫到了也一樣：不得寫成已經付錢、收下、賣出、送出、撿走帶著。玩家說要買，就寫到談價或準備付錢為止，"
                "choices 裡給一項把這筆買賣做完。隨手用掉的小東西不在此限。）")
#: the same for a writer that proposes the trade itself
NOT_FILLED_RULE = "（trade 給空陣列的回合，沒有錢或東西換手，不得寫成已經付錢、收下、賣出、送出、撿走帶著。）"


#: what a planner is asked for again when its beat tells of a trade and it named none
UNNAMED_ASK = "上一份規劃的 beat 寫了錢或東西換手，trade 卻是空陣列。這一筆真的做成，就在 trade 填它的代號；沒有做成，beat 就不寫收錢、交貨或拿走。請重新規劃這回合。"
_TAKEN = "收下|收進|收好|收起|收走|收了|收錢|接過|掃進|攏進|推進|丟進|撥進"
_HANDED = re.compile(r"(?:遞|交|推|放|塞|送|擱|擺|落)[^，。；！？\n]{0,10}(?:給(?:你|玩家)|[到進在](?:你|玩家)[^，。；！？\n]{0,3}(?:手|掌|面前|跟前)|(?:你|玩家)(?:手|掌)[上裡中邊])")
_NOT_DONE = re.compile("沒|不|未|別|推回|撥回|退|還給|如果|要是|等你|等玩家|才肯|才會|準備|想")


def tells_of_a_trade(world, trades, beat: str) -> bool:
    """Whether a beat in Chinese tells, in so many words, of money taken or of a thing of one of `trades` changing hands. For a plan that
    names no trade: a writer goes by the beat, whatever else it is told (in a trial it did so four times of four), and the player reads
    of a sword they do not have. It is asked of the engine's planner alone and costs at most one more plan, never the turn."""
    things = {as_read(name) for trade in trades for key in (*trade.gives, *trade.gets) if key != MONEY for name in _names(world.zone.items[key])}
    money = "|".join(map(re.escape, filter(None, ("錢", "幣", "枚", as_read(world.zone.currency or "")))))
    thing = "|".join(map(re.escape, things)) or "(?!)"
    taken = re.compile(rf"(?:{_TAKEN})[^，。；！？\n]{{0,8}}(?:{money}|抽屜|檯下|匣|{thing})|(?:{money})[^，。；！？\n]{{0,10}}(?:{_TAKEN})")
    return any((taken.search(part) or _HANDED.search(part) and re.search(thing, part)) and not _NOT_DONE.search(part)
               for part in map(as_read, re.split(r"[，。；！？\n]", beat)))


#: what the engine says beside a turn that was about dealing and made no trade
NOTHING_DEALT = "這回合沒有買賣，背包沒有變。"
#: ... and once, to a player a quest had given something before the pack counted it
MADE_UP_SAID = "任務還要用到的東西補給你了：{what}。"
#: ... and what of a reward there was no room for
NO_ROOM_SAID = "背包滿了，{what} 沒有拿。"
_DEALING = re.compile("買|賣|付錢|付款|付帳|結帳|賒|找(?:我|你)?錢")
_MOVING = re.compile("付|給|送|交|換|還(?:給|你|他|她|錢)|收|拿|帶走|掏|搶|偷|撿|抓|欠|找")
#: how a story tells that something changed hands, in one clause: money and a hand that moves it; a thing and the player it comes to, or
#: leaves; or that it is done, in so many words
_HAND = "[付收給買賣交遞拿取接推抽放塞數撥點攏掃排]"
_REACHES = re.compile(r"背包|你(?:的)?(?:手|懷|腰|掌)[上裡中邊]|(?:遞|交|推|塞|送|賣)[^，。；！？\n]{0,8}(?:給你|到你)|你[^，。；！？\n]{0,8}(?:遞|交|推|接)(?:了|出|過去|過來|給)")
_DONE = re.compile("付清|結清|付了|付過|成交|買下|賣掉|賣出")
#: what is handed over, as a story calls it: a sword of any name is `把劍遞給你`
_OBJECT = re.compile(r"把(?:那|這)?[把件副瓶個枚張捆盞]?([^，。；！？\n]{1,8}?)(?:遞|交|推|放|塞|送|擱|擺|拋|掛|繫|別|從|拿|取|抽|連)")


def is_about_dealing(world, line: str, narration: str) -> bool:
    """Whether a turn that made no trade is one to say so of (NOTHING_DEALT), in a zone that has trades: the player's line deals, or moves
    money or a thing; or a clause of the story has money and a hand that moves it, a thing of these trades that comes to the player or
    leaves them, or says that it is done. That a price is asked, or that a thing lies there, is no dealing. In Chinese, and by its build,
    not by a list of all that may be said: the line is true of any such turn, so one too many costs little, and one may be missed."""
    if not world.trades:
        return False
    items, money = world.zone.items, [name for name in ("錢", "幣", "枚", as_read(world.zone.currency or "")) if name]
    names = {as_read(name) for trade in world.trades.values() for key in (*trade.gives, *trade.gets) if key in items for name in _names(items[key])}
    said = name_words(line)
    if _DEALING.search(line) or _MOVING.search(line) and (any(mentions(word, *said) for word in (*money, "背包", *names))
                                                           or any(mentions(as_read(name), *said) for item in items.values() for name in _names(item) if len(name) > 1)):
        return True
    paid = re.compile("|".join(map(re.escape, money)))
    # (a story shortens a name to what the thing is: 青銅單手劍 is 劍 when it is handed over, and 剛出爐的麵包 is 麵包 anywhere)
    thing = re.compile("|".join(map(re.escape, sorted({*names, *(name[-2:] for name in names if len(name) > 2)}, key=len, reverse=True))) or "(?!)")
    told = thing.search(as_read(narration)) is not None

    def tells(before: str, part: str) -> bool:
        if paid.search(part) and re.search(_HAND, part) or _DONE.search(part):
            return True
        what = [found[1] for text in (before, part) for found in _OBJECT.finditer(text)]
        return _REACHES.search(part) is not None and (thing.search(f"{before}，{part}") is not None or told and "你" in part and "背包" in part
                                                      or any(word != "手" and name.endswith(word) for word in what for name in names))
    parts = list(map(as_read, re.split(r"[，、；：。！？\n]", narration)))
    return any(tells(before, part) and not _NOT_DONE.search(part) for before, part in zip(["", *parts], parts))


def counted(world) -> bool:
    return world.zone.items is not None


def _pieces(folded: str) -> set[str]:
    """What a text shares with another that means the same in other words: its characters, the pairs of neighbouring ones, and its longer
    Latin words."""
    runs = re.findall(r"[^\W\da-z_]+", folded)
    return {run[i:i + n] for run in runs for n in (1, 2) for i in range(len(run) - n + 1)} | set(re.findall(r"[a-z]{3,}", folded))


def told_trades(world, line: str, recent: str = "") -> list:
    """The trades a turn on `line` is told of: of those that are open, the ones the line names first (the trade, or a thing of it), then
    those with somebody it names, then those it is about in other words (`_pieces` of their name, their things and their `trigger`, one that
    few of them have counting the more), then what the text before is about. One that is left out cannot be made that turn, so a line about
    a hunt has to find the hunt among the shops of a zone."""
    trades = open_trades(world)
    if len(trades) <= MAX_TOLD_TRADES:
        return trades
    said, before = name_words(line), name_words(recent)
    things = {trade.id: [trade.name, *(name for key in (*trade.gives, *trade.gets) if key != MONEY for name in _names(world.zone.items[key]))] for trade in trades}
    of = {trade.id: _pieces(" ".join(map(as_read, (*things[trade.id], trade.trigger)))) for trade in trades}
    many = Counter(piece for pieces in of.values() for piece in pieces)
    asked, told = _pieces(said[0]), _pieces(before[0])

    def rank(trade) -> tuple:
        who = [as_read(name) for name in world.called(trade.npc)]
        about, was = (sum(min(len(piece), 2) ** 2 / many[piece] for piece in of[trade.id] & text) for text in (asked, told))
        group = 0 if any(mentions(as_read(name), *said) for name in things[trade.id]) else 1 if any(mentions(name, *said) for name in who) else 2
        explicit = as_read(trade.name)
        return group, -len(explicit) if mentions(explicit, *said) else 0, -about - was / 4 - any(mentions(name, *before) for name in who)
    ranked = sorted(trades, key=rank)
    own = [trade for trade in ranked if not trade.everywhere]
    # those of the pack are there in every zone, and a zone's own are not to go for them: some, when the line names them or is about them
    of_the_pack = [trade for trade in ranked if trade.everywhere and (
        rank(trade)[0] == 0 or any(len(piece) > 1 for piece in of[trade.id] & asked))][:max(MAX_TOLD_OF_THE_PACK, MAX_TOLD_TRADES - len(own))]
    room = own[:MAX_TOLD_TRADES - len(of_the_pack)] + of_the_pack
    room += [trade for trade in ranked if trade not in room][:MAX_TOLD_TRADES - len(room)]
    return [trade for trade in ranked if trade in room]


def possible(world, trades) -> list[str]:
    """The ids of those of `trades` a model may say: the ones that can be made now."""
    return [trade.id for trade in trades if why_not(world, trade, world.bag) is None]


def _names(item) -> tuple[str, ...]:
    return item.name, *item.aliases


#: (a world may have thousands of things, and each request looks for all their names in one line)
_folded = functools.lru_cache(maxsize=1 << 16)(as_read)


def _named(zone, line: str) -> dict[str, str]:
    """The things a line names, each with the name it is named by: of two names one of which is part of the other (a sword, a long sword),
    the one that is written."""
    said, joined = name_words(line)
    found = sorted(((name, key, word) for key, item in zone.items.items() for word in _names(item) if (name := _folded(word)) in said and mentions(name, said, joined)),
                   key=lambda some: -len(some[0]))
    out: dict[str, str] = {}
    for name, key, word in found:
        if mentions(name, said, joined):
            out.setdefault(key, word)
            said = said.replace(name, "\n" * len(name))
    return out


def _bag_section(world, line: str, bag: dict, concerned=(), before: dict | None = None) -> list[str]:
    """What the player has: all of it while it is little, else what the line speaks of and what `concerned` (item ids) names before the
    rest, and how many kinds are not told of. What the line names and they have not is said to be so, by the word the line has for it: of
    the other things of the world nobody is told that they are. `before`: the bag as it was before the trade of this turn."""
    zone, named = world.zone, _named(world.zone, line)
    held = [key for key in zone.items if bag["items"].get(key)]
    order = sorted(held, key=lambda key: 0 if key in named else 1 if key in concerned else 2)
    shown, more = order[:MAX_TOLD_ITEMS], len(order) - MAX_TOLD_ITEMS
    money, changed = worded(zone, {MONEY: bag["money"]}), []
    if before is not None:
        if before["money"] != bag["money"]:
            money = f"成交前 {worded(zone, {MONEY: before['money']})}，成交後 {money}"
        for key in concerned:
            if key != MONEY and has(before, key) != has(bag, key):
                item = zone.items[key]
                changed.append(f"{item.name}：成交前 {has(before, key)} {item.unit}，成交後 {has(bag, key)} {item.unit}")
    board = {**({"錢": money} if zone.currency else {}),
             "東西": [f"{worded(zone, {key: bag['items'][key]})}{f'（{zone.items[key].about}）' if zone.items[key].about and key in named else ''}" for key in shown],
             **({"成交前後": changed} if changed else {}),
             **({"沒列出的": f"還有 {more} 樣，玩家提到才寫"} if more > 0 else {}),
             **({UNCOUNTED: list(zone.carries)} if zone.carries else {}),
             **({"沒有": without} if (without := [word for key, word in named.items() if not bag["items"].get(key)][:MAX_TOLD_ITEMS]) else {})}
    return [SEC_BAG, dump_json(board), BAG_RULE, *([UNCOUNTED_RULE] if zone.carries else [])]


def _board(world, trades, *, ids: bool) -> list[dict]:
    zone, bag = world.zone, world.bag
    return [{**({"代號": trade.id} if ids else {}), "交易": trade.name, **({"對象": world.identity[trade.npc].name} if trade.npc else {}),
             **({"玩家交出": worded(zone, trade.gives)} if trade.gives else {}), **({"玩家拿到": worded(zone, trade.gets)} if trade.gets else {}),
             **({"成立條件": trade.trigger} if ids else {}), "現在": why if (why := why_not(world, trade, bag)) else "可以"} for trade in trades]


def _concerned(trades) -> dict[str, None]:
    return dict.fromkeys(key for trade in trades for key in (*trade.gives, *trade.gets))


def for_planner(world, line: str, trades, *, writes: bool = False) -> list[str]:
    """The sections for who says whether a turn made a trade; `writes`: and writes the turn too."""
    if not counted(world):
        return []
    return [*_bag_section(world, line, world.bag, _concerned(trades)), *([SEC_TRADES, dump_json(_board(world, trades, ids=True), 1), TRADES_RULE] if trades else []),
            *([NOT_FILLED_RULE if trades else NOTHING_RULE] if writes else [])]


def for_writer(world, line: str, trades, cast, dealt) -> list[str]:
    """The sections for who writes a turn whose trade is settled (`dealt`, `bag.Dealt` or None): the bag as it is after it, what those on
    stage (`cast`, ids) deal in, and what changed hands. (That nothing did stands after the plan: `closing`.) No id, and nothing of those
    who are not there."""
    if not counted(world):
        return []
    here = [trade for trade in trades if trade.npc in cast]
    done = dealt is not None and {**({"交易": dealt.trade.name} if world.reader().line(dealt.trade.name, about=world.called(dealt.trade.npc)) else {}), **({"對象": world.identity[dealt.trade.npc].name} if dealt.trade.npc else {}),
                                  "玩家交出": worded(world.zone, dealt.gave) or "沒有", "玩家拿到": worded(world.zone, dealt.got) or "沒有"}
    return [*([SEC_TRADES, dump_json(_board(world, here, ids=False), 1), OFFERS_RULE] if here and not done else []),
            *_bag_section(world, line, world.bag if dealt is None else dealt.bag, _concerned([*here, *([dealt.trade] if dealt is not None else [])]),
                          None if dealt is None else world.bag),
            *([SEC_DEALT, dump_json(done), DEALT_RULE] if done else [])]


def closing(world, dealt) -> str:
    """The last line of a writer's request, after the plan: that nothing changes hands, whatever the plan says of it, or that what does is done
    and paid for (one who read what was left took it for what was offered); "" in a world that counts nothing."""
    if not counted(world):
        return ""
    if dealt is None:
        return "\n" + NOTHING_RULE
    done = "，".join(f"{what} {worded(world.zone, side)}" for what, side in (("玩家交出", dealt.gave), ("玩家拿到", dealt.got)) if side)
    left = LEFT_RULE.format(left=worded(world.zone, {MONEY: dealt.bag["money"]})) if dealt.gave.get(MONEY) else ""
    things = {key: n for key, n in dealt.got.items() if key != MONEY}
    kept = (KEPT_RULE.format(got=worded(world.zone, things)) if things else "") + (NO_ROOM_RULE.format(left=worded(world.zone, dealt.left)) if dealt.left else "")
    return DONE_RULE.format(done=done or "沒有東西換手", kept=kept, left=left)


def with_a_flag(world, flag: str) -> str:
    """What a flag brings with it, for the line that offers it; "" for nothing."""
    trade = world.flag_trades.get(flag)
    if trade is not None and is_done(world, trade, world.bag):
        return ""
    parts = [f"{what}{worded(world.zone, side)}" for what, side in (("玩家交出", trade.gives), ("玩家拿到", trade.gets)) if side] if trade else []
    return f"（成立的同時，{'，'.join(parts)}）" if parts else ""


__all__ = ["NOTHING_DEALT", "closing", "counted", "for_planner", "for_writer", "is_about_dealing", "listed", "possible", "tells_of_a_trade", "told_trades", "with_a_flag"]
