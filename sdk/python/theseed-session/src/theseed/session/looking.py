"""A player who only looks: which lines do nothing but that, and what the engine itself tells one who did.

A turn is void when the gate refuses all that a model made of it. For a line that asks for nothing (「四處看看」) there is
nothing the player could put otherwise, so such a turn is never void for that: the engine tells it (`look_scene`), with nobody
on stage, no flag and nothing a refused reply said.

What counts is a list, not a guess (`only_looks`): a line made of the words below and of nothing else, to its last
character. A look that is not in the list is judged as any other line is, and void when the models fail it, with its quota
given back; a deed taken for a look would be lost to the player who wrote it. So a word belongs here only when nothing is
done by it. A line that counts goes through the same requests and the same gate as any other, but for one thing: when it
names nothing that is looked at (`looks_at_nothing`) it establishes no flag, whatever a planner proposes.
"""

from __future__ import annotations

import re
import unicodedata

from theseed.world.state import OPENING_CHARS, World, opening_text

from .gate import magic_violations

#: the characters of the words below as they are written in simplified characters or otherwise -> as they are below
_WRITTEN = str.maketrans("处环顾观围张这里裏远边静细头后门东现见视扫赏侧脚顶对气风云雾阳墙楼阶桥广场馆铺摊间内灯笼营柜台宝书图栏单货卫动树丛码迹双装备剑们着随简仓库龙众车马鸟鱼钟屋阁厅",
                         "處環顧觀圍張這裡裡遠邊靜細頭後門東現見視掃賞側腳頂對氣風雲霧陽牆樓階橋廣場館鋪攤間內燈籠營櫃台寶書圖欄單貨衛動樹叢碼跡雙裝備劍們著隨簡倉庫龍眾車馬鳥魚鐘屋閣廳")
_WHO = "(?:我們?)?"
_HOW = "(?:先|再|又|只是|只|想要|想|要)?(?:(?:仔細|慢慢|靜靜|安靜|隨意|隨便|稍微|大致|簡單|好好|認真)[的地]?)?"
_WHERE = ("(?:四[周週處下]|到處|周[圍遭]|附近|左右|[左右前後上下裡外兩]面|[左右前後上下兩旁][邊側方]|[東西南北]邊|對面|身後|背後|頭頂|腳[下邊]|[遠近]處|遠方|"
          "[眼面]前|[窗門屋]外|[這那][裡邊兒]|角落)")
#: what is looked at: things and people that are there for everybody, none of them by name (that a line with somebody's name
#: in it is judged otherwise would tell whether there is such a person)
_THING = ("(?:環境|情況|狀況|動靜|景[色象物]|風景|天[空色氣]|太陽|月亮|星[空星]|雲|霧|雨|雪|海[面邊]?|水面|河[面邊水]?|湖[面邊]?|遠?山|地[面上]|地板|天花板|牆[壁上]?|窗[戶口]|"
          "大?門口?|城[門牆]|[出入]口|樓梯|[台石]階|階梯|走[廊道]|通道|街[道上]|巷子|小?路|道路|橋[面上]?|廣場|市[集場]|港口|碼頭|[酒旅]館|旅店|商?店[鋪內裡]?|攤[位子]|房間|"
          "[屋室]內|屋[子裡]|大廳|教堂|[鐘燈]?塔|鐘樓|燈[籠火]?|火[堆把]|營火|桌[子面上]|椅子|櫃[子台檯]|架子|[木寶]?箱子?|書[架櫃]|地圖|[木石招路]牌|牌子|指示牌|看板|石[碑像頭]|雕像|"
          "[布佈公]告[欄板]?|告示[牌板]?|公布欄|菜單|商品|貨物|人群?|[行路旁]人|大家|眾人|村民|居民|守衛|衛兵|士兵|店主|老[闆板]|商人|客人|旅人|玩家|動物|樹[木林]?|森林|草[地叢原]|花草?|田[野裡]?|"
          "水?井|船隻?|倒影|影子|腳印|痕跡|雙手|自己)")
_THAT = "(?:[這那](?:一?[個塊座間家條棵口面片處道扇棟張根堵尊艘輛隻把些]|位|群)?)"
_PART = "(?:的?(?:[上下裡外]面?|[前後旁]面?|旁邊|附近|四周|周圍))"
#: ... that is everything there is, or nothing in particular
_GENERAL = re.compile("環境|情況|狀況|動靜|景[色象物]|風景|地[面上]|天[空色氣]|人群?|大家|眾人|自己|房間|[屋室]內|屋[子裡]|街[道上]")
_LOOK = "(?:看一看|看一下|看[了著]?看|看|張望|觀望|觀察|環[顧視]|打量|瞧一?瞧|望一?望|掃視|[察查]看|欣賞)"
_ONCE = "(?:[著了])?(?:一[下圈遍眼會])?"
_GAZE = "(?:看[過]?去|望[過]?去|看看|看|張望|觀望|觀察|望)"


def _aim(n: int) -> str:
    """What is looked at, where the `n`th form of a look has it: a direction, a thing (the group `thing<n>`, or `at<n>` beside
    a direction), or somebody who was spoken of (`who<n>`)."""
    return f"(?:{_WHERE}(?:的?(?P<at{n}>{_THING}))?|{_THAT}?(?P<thing{n}>{_THING}){_PART}?|(?P<who{n}>[他她它]們?))"


_STANDS = f"(?:在(?:原地|{_WHERE}(?:的?{_THING})?|{_THAT}?{_THING}{_PART}?))?"      # where they stand is nothing they look at
_CLAUSE = re.compile(
    f"{_WHO}{_HOW}{_STANDS}(?:"
    f"東張西望|"
    f"(?:四[處下周]|到處|左右){_LOOK}{_ONCE}|"                              # 四處看看
    f"[往向朝]{_aim(1)}{_GAZE}{_ONCE}|"                                    # 往遠處望去
    f"(?!看(?:門|店|山|書|井|船|塔|家|雨|火|花|攤|貨|箱|寶|房|屋|[^，]*(?:攤|貨)))(?!望山){_LOOK}{_ONCE}{_aim(2)}|[看望]向{_aim(3)}|"      # 看看那塊木牌; 看門, 看店 and 看貨物 are work
    f"(?:看看|看一看|看一下|張望|觀望|張望一下|觀察一下)"
    f")[吧喔啦]?")
_AFTER_COMMAND = re.compile(f"(?:around|about|{_aim(1)})?")
_BREAKS = re.compile(r"[，,。．.！!？?、；;：:…~]+")
#: a longer line is none: what is above fits in less
_MOST = 60
#: what `/look` of the command line writes for the player
OWN_LINE = "我停下來，仔細觀察周圍的環境。"

#: what the engine tells of a look after the first in a zone. It knows neither where in the zone the player stands nor what
#: goes on before them, so no more than that they looked: not that nothing stirs, which the turn before may have told
#: otherwise. The first that is not in the last two replies
_NO_MORE = ("你看了看四周，一時沒有看出更多。", "你又看了一遍，暫時沒有新的發現。", "你慢慢看過一圈，沒有再多看出什麼。")
#: what a weather's id says in words, when every word of it is known; any other is not told (a `sandstorm` is no storm of rain)
_WEATHER = {"rain": "下著雨", "drizzle": "飄著細雨", "snow": "下著雪", "fog": "起了霧", "mist": "有一層薄霧", "cloudy": "天上有雲", "overcast": "天色陰沉",
            "windy": "風不小", "clear": "天色很清楚", "sunny": "天色很清楚"}
_WEATHER_SIZE = frozenset(("light", "heavy", "thin", "thick", "steady", "river", "sea", "sky", "day", "night", "morning", "evening"))
#: what may be done next, wherever that is: the turn has no choices of a writer's
LOOK_CHOICES = ("往別處走走", "找附近的人說說話")


def read_look(line: str) -> list[str] | None:
    """What a player looks at who does nothing else, by name (none for 「四處看看」, 「看看後面」), or None for a line that is no
    look: every clause of one is of the list, to the last character. One reading says both, so a thing is what stands where
    the thing that is looked at stands, never a word found somewhere in the line."""
    said = unicodedata.normalize("NFKC", line).casefold().strip()
    if len(said) > _MOST:
        return None
    if said == unicodedata.normalize("NFKC", OWN_LINE):
        return []
    command = re.fullmatch(r"/look(?:\s+(.*))?|(?:i )?look(?: around| about)?[.!]?", said, re.DOTALL)
    said = re.sub(r"[ \u3000]+", "", said if command is None else command[1] or "").translate(_WRITTEN)
    clauses = [clause for clause in _BREAKS.split(said) if clause]
    if command is not None and not clauses:
        return []
    found = [_AFTER_COMMAND.fullmatch(clauses[0])] if command is not None and len(clauses) == 1 else []
    if not found or found[0] is None:
        found = [_CLAUSE.fullmatch(clause) for clause in clauses]
    if not found or None in found:
        return None
    return [thing for m in found for thing in m.groupdict().values() if thing and not _GENERAL.fullmatch(thing)]


def only_looks(line: str) -> bool:
    """Whether a player's line does nothing but look (`read_look`)."""
    return read_look(line) is not None


def looks_at_nothing(line: str) -> bool:
    """Whether a player's line only looks and names nothing it looks at. Whatever a trigger asks for, it was not done by that."""
    return read_look(line) == []


def _weather_words(weather) -> str:
    words = re.split(r"[-_ ]", str(weather or "").casefold())         # (`rain 0%` says more than its one known word)
    said = [word for word in words if word and word not in _WEATHER_SIZE]
    return _WEATHER.get(said[0], "") if len(said) == 1 else ""


def look_scene(world: World, *, first: bool = True, before=()) -> dict:
    """What the engine tells one who looked around, in the form of a writer's reply. The `first` time in a zone its opening,
    which its author wrote for every player to read (`opening_text`): that is where they are. Later it would take them back
    there, so what the engine knows whatever has happened: that they looked, the phase of the day and the weather, where it
    has a word for it. Not in the words of the replies `before`, the last two of the player's here."""
    opening = opening_text(world.zone.readme_body or "", OPENING_CHARS) if first else ""
    if world.zone.magic_system == "none" and magic_violations(opening):
        opening = ""
    if first:
        said = "你停下來，看了看四周。" + (opening or f"這裡是{world.zone.name}。")
    else:
        said = next((text for text in _NO_MORE if not any(text in reply for reply in before)), _NO_MORE[0])
        weather = _weather_words(world.weather())
        said += f"現在是{world.phase()[0].name}" + (f"，{weather}。" if weather else "。")
    return {"narration": said, "present": [], "dialogue": [], "choices": list(LOOK_CHOICES)}
