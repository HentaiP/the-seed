"""The world clock as a request says it: words a narrator can write from, never the engine's minutes.

"上午第 100 分／共 360 分" told a writer nothing about where the sun stands, and a character could read the number out
loud. A request now says which part of the phase it is, about how long until the next one and, where that is known,
where the light comes from. How long is in the player's own time where the host says how fast the clock runs
(`World.clock_rate`): what a character says of it is then what the player finds. The command line keeps `World.clock_text`, and saves and memory keep their minutes.

A pack names its own phases, so the light is said only for the engine's own day (the pack loader's `DEFAULT_PHASES`:
morning, afternoon, evening, night, in that order, whatever their lengths): a cycle with any other phase id has its
parts and its next phase alone, and no light is guessed.
"""

from __future__ import annotations

from theseed.world.state import World, phase_at

PARTS = ("早段", "中段", "後段")

#: where the light is outdoors in each part of the engine's own phases, in the order of its day
DAYLIGHT = {
    "morning": ("太陽升起不久，位置還低，光線斜、影子長", "太陽升到半空，天色明亮", "太陽接近頭頂，影子很短"),
    "afternoon": ("太陽剛過頭頂，影子很短", "太陽開始往下斜，天色仍然明亮", "太陽偏低，光線轉斜、影子拉長"),
    "evening": ("太陽貼近地平線，光線偏橘", "太陽正在落下，天色轉暗", "太陽已經落下，只剩餘光"),
    "night": ("太陽已經落下，天色全黑", "深夜，沒有日光", "天還沒亮，沒有日光"),
}
_DAY = tuple(DAYLIGHT)

#: (up to so many minutes, how a narrator says it)
_SPANS = ((10, "再過一會兒"), (20, "大約一刻鐘後"), (45, "大約半小時後"), (75, "大約一小時後"), (105, "大約一個半小時後"))
_HOURS = ("兩", "三", "四", "五", "六", "七", "八", "九", "十")


def part_of(into: int, minutes: int) -> int:
    """Which third of a phase of `minutes` the minute `into` is in: 0, 1 or 2."""
    return min(2, 3 * into // minutes)


def span_text(minutes: int) -> str:
    """About how long `minutes` are, in words: rounded, never the number itself."""
    for most, words in _SPANS:
        if minutes <= most:
            return words
    hours = (minutes + 30) // 60
    return f"大約{_HOURS[hours - 2]}小時後" if hours <= 10 else "還要很久才"


def _next_text(world: World, phases: list) -> str:
    """"大約一小時後是「下午」", or nothing for a cycle of one phase (or one whose others the clock passes over)."""
    ahead = world.phases_ahead(phases)
    if not ahead:
        return ""
    phase, left = ahead[0]
    return f"{span_text(world.real_minutes(left) or left)}是「{phase.name}」"


def daylight(phases: list, minute: int) -> str:
    """Where the light is, for a cycle that is the engine's own day; nothing for any other."""
    if tuple(p.id for p in phases) != _DAY:
        return ""
    phase, into, _ = phase_at(phases, minute)
    return DAYLIGHT[phase.id][part_of(into, phase.minutes)]


def time_text(world: World) -> str:
    """The main cycle now: `第 1 輪・上午（morning）後段；大約一小時後是「下午」；戶外光線：太陽接近頭頂，影子很短`. The
    round and the phase are said as a memory's time says them (`memory.time_label`), so the two can be compared."""
    phase, into, cycle = world.phase()
    label = phase.name if phase.name == phase.id else f"{phase.name}（{phase.id}）"
    light = daylight(world.phases, world.minute)
    return "；".join(part for part in (f"第 {cycle + 1} 輪・{label}{PARTS[part_of(into, phase.minutes)]}",
                                      _next_text(world, world.phases),
                                      f"戶外光線：{light}" if light else "") if part)


def cycle_texts(world: World) -> dict:
    """The world's other cycles now, each by its id: the phase, how far it is and what comes next."""
    out = {}
    for cid, phases in world.extra_cycles:
        phase, into, _ = phase_at(phases, world.minute)
        entry = {"階段": phase.name, "進度": PARTS[part_of(into, phase.minutes)],
                 "接下來": _next_text(world, phases) or None, "說明": phase.note or None}
        out[cid] = {key: value for key, value in entry.items() if value is not None}
    return out
