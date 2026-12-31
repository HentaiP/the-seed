"""The engine's own telling of a round: a sentence for what the player did, one for what came back, and now and then one for how somebody stands.

Most rounds of a fight are told here, at once and by nobody's model. Which sentence is taken follows from the fight's seed and the round, so a
round that is sent again reads the same; one that was used in a fight is not used in it again while another is left. An author's own lines
(`foes.json`: `lines`, and a move's `lands`, `blocked`, `broken`) go before these, which have to suit anybody: they name no weapon, no part of a
beast and no ground. `{foe}` is what the foe is called and `{it}` how it is spoken of.
"""

from __future__ import annotations

import hashlib
import re
from typing import NamedTuple

from theseed.core.types import Foe
from theseed.world.combat import DRINK, FLED, FLEE, GUARD, HEAVY, STRIKE, WON, Round, roll

#: what an author may write lines of their own for, and what is told where there are none (left)
LINES: dict[str, tuple[str, ...]] = {
    # the player strikes: from a distance, close by, and at a foe that is off balance. What comes back may stand behind any of these: they
    # leave the foe where it is
    "rush_in": ("你搶上兩步就出手，這一下打得很實。", "你斜著切進去，不走正面，{it}只來得及偏一下頭。", "你壓低身子欺近，趁{it}還沒轉過來，在側面打了一下。",
                "你沒有喊，也沒有停，直接到了{it}面前，先打了再說。", "兩步，一擊，正中肩膀。", "距離一下子沒了，先到的是你。"),
    "strike": ("你沒有拉開，就著這個距離又是一下。", "你盯著剛才打中的地方，再來一次。", "{it}往左轉，你就打右邊。", "這一下不好看，但是打中了。",
               "你讓過{it}的肩，反手就打。", "你踩穩後腳，把力氣順著腰送出去。", "短短的一擊，打完你就收手。", "差一點就落空，還是留下一道。",
               "你又往前擠了半步，打在{it}來不及護的地方。", "你先虛晃一下，等{it}上當了才真的出手。", "你跟著{it}的步子走，慢了半拍才打，剛剛好。",
               "{it}縮了一下，你追上去補了一記。"),
    # ... and is hit in the same breath: the whole of a round in one
    "trade": ("你打中{it}，{it}也打中你。誰先誰後，說不清楚。", "{it}比你先動。你咬牙挨了，手上的那一下照樣送出去。", "你們幾乎撞在一起，分開的時候兩邊都帶了傷。",
              "你只顧著往前，中了一下才想起來要躲。你自己那一擊倒是打實了。", "{it}迎著你的攻擊上來，一點都沒讓。你也沒有。", "一人一下。你數不清這是第幾次了。",
              "挨打的時候你沒有鬆手，順勢還了{it}一下。", "你想打了就走。打是打到了，走沒走成。"),
    "strike_open": ("{foe}還在找重心，你這一下正好送到。", "{it}腳下是亂的，你挑了最軟的地方下手。", "難得{it}不還手，你打得比平常準。", "你繞到{it}背後，那裡什麼防備也沒有。",
                    "你走上前，不急，挑好了位置才動手。", "{it}剛撐起來，又被你打了回去。", "{it}看著你過來，身體卻跟不上，只能硬吃這一下。", "你趁亂補了一下，又退回來。"),
    "heavy": ("你把整個人的重量都壓了上去。", "你掄圓了打下去，自己也被帶得往前一踉蹌。", "這一擊又慢又重，{it}看見了，還是沒能讓開。",
              "你咬著牙使出全力，打中的那一瞬間虎口發麻。", "你什麼也不留，全給了這一下。", "你高高舉起，狠狠落下，收回來時手臂都是酸的。",
              "很沉的一聲，連地面都跟著震了一下。", "你吼了一聲才打下去，連自己都沒想到會這麼大聲。"),
    "heavy_open": ("{foe}站都還沒站穩，你的全力已經到了。", "你吸飽一口氣，對準{it}露出來的地方，整個人砸下去。", "沒有人來打斷你，這一擊你從頭到尾做完了。",
                   "{it}連躲的姿勢都擺不出來，被你打得橫著滑出去。",
                   "你多踏了一步，把力氣全接上去。{it}被打得離了原地。", "這種機會不多，你把剩下的力氣都用在這裡。", "你瞄了一眼，深吸一口氣，砸了下去。",
                   "{foe}正要起身，你已經舉到最高的地方。"),
    # The kind of blow, in the words of the engine.
    "kick": ("你抬腳就踹，踹在{it}身上，腳底震得發麻。", "你一腳踢在{it}身上，聲音悶悶的。", "你借著前衝的力氣蹬出去，鞋印留在{it}身上。", "你踢了{it}一腳。腳趾很痛，不過值得。",
             "你側過身，腳跟狠狠磕在{it}身上。", "你沒有多想，抬腿就是一下，踢得{it}歪了歪。"),
    "fist": ("你一拳打在{it}身上，指節都麻了。", "你空著手就上，拳頭落在{it}身上。", "你掄起拳頭捶了{it}兩下，手比{it}還痛。", "拳頭打在{it}身上，像打在一袋濕沙子上。", "你連打幾拳，有一拳打得很實。"),
    "ram": ("你整個人撞過去，撞在{it}身上，兩邊都晃了一下。", "你低頭就撞，撞完自己也眼冒金星。", "你拿身體去撞，骨頭響了一聲，不知道是誰的。", "你撞上去的時候沒有收力，{it}被頂得退了半步。",
            "這一撞沒有什麼技巧，就是比誰站得穩。"),
    "throw": ("你手一甩，丟出去的東西砸在{it}身上，彈開了。", "你丟得很準，打在{it}身上。", "東西脫手飛出去，{it}沒料到，挨了個正著。", "你掂了掂重量，對準{it}扔過去。中了。",
              "咚的一聲。你丟的東西打中{it}，滾到一邊去了。"),
    "grapple": ("你撲上去，跟{it}扭成一團，總算讓{it}吃了點苦頭。", "你空著手纏上去，弄得{it}又痛又煩。", "你手腳並用，{it}甩了兩下才把你甩開。", "你靠上去就不放手，把全身的重量都用上了。"),
    # ... or how they kept it off: with something held up, whole; aside, and not quite
    "parried": ("你迎上去一擋，順勢往旁邊一帶，{it}整個身子從你旁邊滑過去。", "你擋得正是時候。{it}的力氣被你撥開，自己歪了出去。", "你站定了才擋，角度剛好，{it}收不住，腳下全亂了。",
                "輕輕一碰就卸掉了。{it}撲了個空，差點栽倒。"),
    "dodged": ("你往旁邊閃，慢了一點，還是被{it}擦到。", "你讓開了大半，剩下的一小半落在手臂上。", "你躲得不算好看，好在也傷得不重。", "你閃開的時候被{it}帶了一下，踉蹌兩步。",
               "你動得快，{it}追得也快，衣服上多了一道口子。"),
    # the blow that ends it
    "finish": ("你看準了才出手。{it}晃了晃，腿撐不住了。", "最後這一下不快，也不需要快。", "{it}還想再來，身體已經不聽話了。你沒有給{it}那個機會。", "你往前一步，補上最後一下。",
               "你這一下落得很準，{it}的力氣像水一樣漏光了。"),
    # the player is on guard: something came, or nothing did
    "guard": ("你不搶了，先把要害護住。", "你側過身，只留肩膀給{it}。", "你把重心沉下去，等{it}過來。", "你看著{it}的肩，不看臉，早一步擋在那裡。",
              "你收緊手肘，下巴壓低。", "你退半步，讓力道落空一半。", "你站定了，不讓。", "你把手舉高，護著頭跟脖子。", "你一步一步往後，每一步都踩穩。"),
    "guard_idle": ("你沒有急著上前，先把呼吸找回來。", "{it}沒有過來，你也沒有。兩邊都在喘。", "你守在原地，讓這個空檔過去了。", "你換了個站的位置，眼睛沒離開{it}。",
                   "你甩了甩手，等知覺回來。", "你繞了小半圈，把背後留給空的地方。"),
    "stuck": ("你轉身要走，{it}已經繞到前面。", "你退了幾步，沒退出去，{it}跟得很緊。", "你找了個縫往外衝，被逼了回來。", "背後的動靜越來越近，你只好停下來回頭。", "你往左，{it}也往左。這條路走不通。"),
    # what came back: after a blow, after one with all their might, in the back
    "lands": ("{it}也沒閒著，回頭就給了你一下。", "你還沒收手，{it}已經到了，打在你肋下。", "{it}馬上還了回來，你躲掉一半，另一半結結實實吃了下來。",
              "你以為占了便宜，過了一會兒才開始痛。", "你想退開，慢了一點，被帶得轉了半圈。", "等你退開，才發現腿上熱熱的，也挨了一下。", "{it}不退反進，你硬吃了這一下。",
              "{it}頂著痛撞上來，你退了一步，差點踩空。", "{it}從你沒想到的地方打回來。", "換來的是肩膀挨了一記，整條手臂都麻了。"),
    "lands_hard": ("你還沒收手，{it}已經到了。等你回過神，人在好幾步外，耳朵嗡嗡響。", "{it}還的這一下比什麼都重，你整個人飛出去，半天吸不進氣。",
                   "你看見了，身體沒跟上，結結實實挨了，嘴裡一下子全是血。", "{it}沒有給你退開的時間，這一下打得你單膝跪地。", "你被打翻在地，又爬起來。中間那一段記不清楚，只記得很痛。"),
    "lands_heavy": ("你收不回來，{it}就挑這個時候，打得你眼前一白。", "力氣用老了，你只能硬挨，很重。", "你的手還沒抬起來，胸口先挨了，氣都岔了。",
                    "{it}撞進你空著的那一側，你聽見自己悶哼了一聲。", "你整個人是開的，這一下全吃了。"),
    "lands_behind": ("你背對著{it}，這一下躲不掉。", "後背挨了一記，你往前撲了兩步。", "你剛回頭，就被打中了。"),
    "blocked": ("力道卸掉大半，剩下的讓你手臂發麻。", "擋是擋住了，手背上還是多了一道。", "你晃了晃，沒有倒。", "你悶哼一聲，咬牙撐住了。", "你的腳跟往後滑了一截。"),
    "broken": ("你早就看出來了。{foe}衝過你剛才站的地方，什麼也沒碰到。", "你只讓了一步，{it}收不住，自己歪了出去。", "風從你身邊刮過去，等{it}回頭，腳下已經亂了。",
               "你順著那股力道一帶，{it}就失了腳。", "來得很兇，也來得很直。你讓開，{it}自己把自己絆了一下。", "你忍到最後一刻才動，{it}的力氣全用在空氣上。",
               "同樣的動作你見過一次了。{it}撲空，愣了一下。", "你轉了半個身，{foe}從你旁邊跌了出去。"),
    # the player drinks what heals, and is hit for it
    "drink": ("你退開半步，仰頭灌了下去。味道很糟，人倒是清醒了。", "你一口氣喝完，喉嚨到胸口都熱了起來。", "你喝得太急，嗆了一下，手腳慢慢有了力氣。", "你眼睛盯著{it}，喝到見底。",
              "你抹了抹嘴，呼吸順了一點。", "你趁這個空檔喝了下去，痛的地方慢慢鬆開。"),
    "lands_drinking": ("你還沒放下手，{it}已經到了。", "{it}可不等你喝完。", "剛喝下去就挨了一下，差點吐出來。", "你的手還舉著，這一下躲不掉。"),
    # how somebody stands
    "weary": ("{foe}慢下來了。", "{it}喘得比剛才重。", "{it}第一次往後挪了一點。", "{it}開始繞圈，不肯直接過來。"),
    "failing": ("{it}站得歪歪的，還是不肯走。", "{it}撐著，腳在抖。", "只差一點了，{it}好像也知道。"),
    "winded": ("你的呼吸亂了。", "汗流進眼睛，你眨了一下。", "你的手有點沉。", "你換了口氣，胸口還是悶。"),
    "faltering": ("你的膝蓋發軟，看東西有點晃。", "再挨一下會怎樣，你不敢想。", "你嘴裡都是鐵鏽味。", "你得靠一口氣撐著才站得住。"),
    "felled": ("倒了一隻，剩下的沒有停。", "腳邊躺下一隻，你跨了過去。", "少了一隻，空出來的位置馬上又補上。", "又倒一隻，圍著你的圈子鬆了一點。"),
    "away": ("你沒有回頭，一直跑到聽不見{it}的聲音才停。", "你抓住一個空檔退了出去，{foe}沒有追。", "你邊退邊看，直到{it}不再往前。"),
}
#: how often, in percent, a round says how somebody stands beside what happened
STANDS_OFTEN = 35
#: ... and a round in which both were hit is told as one thing, not as one after the other
TRADE_OFTEN = 45
#: a blow that takes this much of a player, in percent, is told as one that does
A_LOT = 20
#: the most a fight remembers of what it used: past it the oldest may come again
MOST_USED = 160


#: a sentence that speaks of what is held: none for whoever kicked
HOLDS = re.compile("[劍刀刃斧槍矛棍棒錘鎚弓箭鞭柄鞘砍]")


class Manner(NamedTuple):
    """The kind of move, if specified, and whether it leaves the weapon out."""

    kind: str | None = None
    bare: bool = False


def _mark(key: str, line: str) -> str:
    """What a fight remembers a sentence by: short, for it is written with every round."""
    return hashlib.sha256(f"{key}:{line}".encode()).hexdigest()[:10]


def _filled(foe: Foe, line: str) -> str:
    return line.replace("{foe}", foe.name).replace("{it}", foe.it)


class Teller:
    """The sentences of one round (`tell`), and what the fight has used after it (`used`)."""

    def __init__(self, foe: Foe, seed: int, number: int, used, manner: Manner = Manner()):
        self.foe, self.seed, self.number, self.used, self.manner, self.bare = foe, seed, number, list(used), manner, manner.bare
        self.own = dict(foe.lines)

    def line(self, key: str, own=()) -> str:
        """A sentence of a kind: one of `own` or of the author's for it that this fight had not, else one of the engine's, else, when
        all were told, the one that was told longest ago. None that speaks of what is held, for a deed without it."""
        mark = f"{key}.{self.number % 97}" if own else key
        theirs = [(_mark(key, line), line) for line in (own or self.own.get(key, ())) if not (self.bare and HOLDS.search(line))]
        ours = [(_mark(key, line), line) for line in LINES.get(key, ())]
        for some in (theirs, ours):
            fresh = [one for one in some if one[0] not in self.used]
            if fresh:
                name, line = fresh[roll(self.seed, self.number, f"say {mark}", len(fresh))]
                break
        else:
            name, line = min(theirs + ours, key=lambda one: self.used.index(one[0]))
            self.used.remove(name)
        self.used = [*self.used, name][-MOST_USED:]
        return _filled(self.foe, line)

    def _said(self) -> str:
        """What the player said they do, where a sentence is for it; else nothing."""
        return self.line(self.manner.kind) if self.manner.kind is not None else ""

    def chance(self, what: str, percent: int) -> bool:
        return roll(self.seed, self.number, what, 100) < percent

    def _traded(self, done: Round, cost: int) -> bool:
        """Whether a round is told by one sentence for both. Not where an author wrote what a blow or its answer is like, and nothing for the two."""
        if self.manner != Manner() or done.did != STRIKE or done.foe_move is None or not done.taken or cost >= A_LOT or done.felled or done.end is not None:
            return False
        return ("trade" in self.own or not ("strike" in self.own or done.foe_move.lands)) and self.chance("trade", TRADE_OFTEN)

    def tell(self, done: Round, *, apart: bool, foe_share: int, own_share: int, cost: int = 0) -> str:
        """The round `done`. `apart`: whether the two sides stood apart before it; the shares are what each has
        left and `cost` what this round took of the player, in percent."""
        move, said = done.foe_move, []
        if done.end == FLED:
            return self.line("away")
        if done.did == DRINK:
            return self.line("drink") + (self.line("lands_drinking") if done.taken else "")
        if done.did == GUARD:
            if self.manner.kind == "dodged" and done.taken:
                return self.line("dodged")
            said.append(self.line("guard_idle") if move is None else self.line("parried") if done.kept_off and self.manner.kind == "parried"
                        else self.line("broken", move.broken) if done.kept_off else self.line("guard"))
        elif done.did == FLEE:
            said.append(self.line("stuck"))
        elif self._traded(done, cost):
            return self.line("trade")
        elif how := self._said():
            said.append(how)
            if done.end == WON:
                self.bare = True                  # (it ends as they said, and not by another blow)
                said.append(self.line("finish"))
        else:
            how = "finish" if done.end == WON else "heavy" if done.did == HEAVY else "rush_in" if apart else "strike"
            said.append(self.line(how if move is not None or done.end == WON else ("heavy_open" if done.did == HEAVY else "strike_open")))
        if done.felled and done.end is None:
            said.append(self.line("felled"))
        if done.end == WON:
            return "".join(said)
        if done.taken:
            said.append(self.line("blocked", move.blocked) if done.did == GUARD else self.line("lands_hard" if cost >= A_LOT else "lands", move.lands) if done.did != HEAVY and done.did != FLEE
                        else self.line("lands_heavy" if done.did == HEAVY else "lands_behind"))
        stands = [key for key, holds in (("faltering", own_share <= 25), ("failing", foe_share <= 25), ("winded", 25 < own_share <= 50), ("weary", 25 < foe_share <= 50)) if holds]
        if stands and not done.felled and not done.kept_off and self.chance("stands", STANDS_OFTEN):
            said.append(self.line(stands[roll(self.seed, self.number, "who stands", len(stands))]))
        return "".join(said)
