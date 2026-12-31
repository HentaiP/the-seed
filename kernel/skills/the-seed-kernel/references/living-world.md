# A world that does things by itself

Everything here is optional. A pack that uses none of it is played, asked for and saved exactly as before. The engine works
each of these out of the world's clock, weather and flags, and a request holds the present moment alone: no model is
asked what time it is, where somebody is or what comes next, and none has a field to say so. The MCP tool `validate_zone_files`
takes neither `routine.json` nor `events/`: check a zone that has them on disk (`seed validate`, `validate_zone`).

**Every minute, hour and day on this page is the world's**: the lines of a routine, `every_min`, `leaves_after`, a stage's `minutes`,
`rest_minutes`, `from_day`. A shared world whose clock runs faster than its players live goes through them faster, and so do they: where a day of the
world is 4.4 hours of theirs, a bell that rings every 60 minutes rings every 11 of theirs, a stage of 1440 is over after 4.4 hours, and a ring is
heard up to about five and a half minutes after it (half an hour of the world). Write for the day the world has. Such a clock moves
several minutes at a time: an event, the end of a stage and a bell that fall between two moves come all the same, but a line of a routine for a phase shorter than one
move may never be seen. Only how long a player still has to wait for
an hour of the day is told in their own time.

| What | Written in | Told to the models |
| :--- | :--- | :--- |
| [who is where when](#who-is-where-when-routinejson) | `<zone>/routine.json` | the one line of each group that holds now |
| [one card, several times of a life](#one-card-several-times-of-a-life-periods) | an NPC card's `periods`, a persona file's `period` | the card of the time that holds |
| [bells that ring the time](#bells-that-ring-the-time-chimes) | `environment.yaml`'s `chimes` | the ring, in the first turn that can hear it; in every other, that none rings |
| [the weather of a day](#the-weather-of-a-day-special_weather-weather_days) | `environment.yaml`'s `special_weather`, `weather_days`; the host | the weather, and what it is like |
| [an event with stages](#an-event-with-stages-eventsyaml) | `<zone>/events/*.yaml`, a quest's `during`; the host | what can be seen of the stage it is at, and what the last ones left |
| [after a quest is done](#after-a-quest-is-done-afterwards) | a quest's `afterwards` | what is still to be seen, in the one turn after |

## Who is where when (`routine.json`)

```json
{
  "schema": "the-seed/routine/v1",
  "day_starts_at": 6,
  "places": {"shoal": "蘆葦外的淺灘"},
  "groups": [
    {"id": "geese", "name": "灰雁", "kind": "bird", "count": 12,
     "plan": [
       {"from": 6.5, "at": "霧堰村", "say": "一排灰雁站在石堤上，頭都朝著風。"},
       {"from": 13, "at": "shoal", "doing": "graze", "say": "灰雁散在淺灘上低頭找吃的。"}],
     "weather": [
       {"in": ["drizzle"], "plan": [{"at": "shoal", "say": "灰雁縮著脖子，背上都是水珠。"}]}]},
    {"id": "ferry", "npc_id": "npc-mw-ferry-girl",
     "plan": [{"phase": "morning_mist", "at": "霧堰村", "say": "蹲在船邊舀水"}]}
  ]
}
```

| Key | Type | Required |
| :--- | :--- | :--- |
| `schema` | `the-seed/routine/v1`; put it first: a `routine.json` that does not say it in its first 4 KiB is somebody else's file. It is not read, is in no save's lock, and the validation warns | **yes** |
| `note` | anything: for whoever edits the file | no |
| `day_starts_at` | the hour the first minute of a day is (0 to less than 24; 6 when left out: the engine's own day begins with its morning) | no |
| `places` | name -> what a place is called: for an `at` that is no place of the README, such as the ids a 3D client has | no |
| `groups[].id` | name, once in the file | **yes** |
| `groups[].name` | one line, 40 characters at most: some animals, a caravan. Not for an NPC | one of the two |
| `groups[].npc_id` | an NPC of this zone: the line stands for `此刻行程` in the roster, over the card's `daily_routine`; an hour the plan does not have is the plan's line before it. Nobody is told of one who does not appear now | one of the two |
| `groups[].plan` | 1 to 48 lines | **yes** |
| `groups[].weather` | list of `{in: [weather ids], plan: [...]}`: the plan that stands for the whole of `plan` in those weathers | no |
| a line's `phase` or `from` | from when on it holds: a phase of the main cycle, or an hour (`4.5` is half past four; only where a day has 1,440 minutes). The only line of a plan may say neither | one of the two |
| a line's `at` | a place of the README, or a key of `places` | no |
| a line's `say` | one line, 160 characters at most, of what one who is there sees and hears | **yes** |

- Before the first line of a day the last one still holds. The same minute and weather always give the same answer, so
  nothing is simulated while nobody looks, and a client that draws the groups can read the same file. `kind`, `count`,
  `young`, `pace` and a line's `doing` are for such a client: the engine takes them and tells nobody.
- The lines are under `【此刻在這一帶（引擎依時間與天氣算出）】` in both requests of a turn, with the rule that the text writes
  only what the player could see from where they are. A line that names somebody who is not there for the player is left out: the validation warns of a text that names
  an NPC who is not always there.
- At most 48 groups and 256 KiB.

| Message | Fix |
| :--- | :--- |
| `routine.json: it does not say "schema": "the-seed/routine/v1" at its beginning, so it is not read` | a warning: put the `schema` first, or leave the file to whoever reads it |
| `routine.json: groups[<n>].plan[<n>]: at: '海底' is neither a place of this zone's README nor a name of `places`` | write a place's name as the README has it, or add it to `places` |
| `routine.json: groups[<n>].plan[<n>]: from is an hour of a day of 1440 minutes, and this zone's has 90: give a phase` | use `phase` in a zone with a day of its own |
| `routine.json: group 'geese' speaks of '守門人' (npcs/npc-gate.md), who is not always there (appears_when): the lines that speak of them are not told while they are away; leave them out of it` | a warning: leave the NPC out of the text |

## One card, several times of a life (`periods`)

```yaml
npc_id: "npc-harbor-keeper"
role: "石燈港的船家"
persona: {speech_style: "慢條斯理，句子短", knowledge_scope: {...}, daily_routine: {...}}
periods:
  - id: "after_the_plate"
    when_flags: ["relic_found"]            # once all of these hold; <zone_id>/<flag> for a shared flag of another zone
    role: "收了船的老人"
    persona:
      speech_style: "話多了，常笑出聲"
```

- Each period says what is another then: `role`, and any key of `persona` (`speech_style`, `knowledge_scope`, `values`,
  `daily_routine`, `boundaries`). A key it has stands **whole** for the card's; one it does not have stays the card's.
- The **last** period whose `when_flags` all hold is the one. A flag never goes, so write them in the order they come about.
- A flag counts in its own scope: a `scope: world` flag changes the card for everybody, any other for its player alone. The turn
  that sets the flag is still of the time before; from the next one on every request has the card of the period, and nothing of the
  other.
- The name, the aliases, `appears_when` and what the NPC remembers do not change: it is one person. Two NPCs are two cards, with
  `until_flags` and `requires_flags`.
- A file of `personas/` with `period: "<id>"` in its frontmatter stands for the NPC's other persona in that period. The NPC has to have
  one without `period`, of the same `tier`. A period without a persona of its own keeps the other one: write nothing there that is
  of one time alone.
- The boundary probe asks an NPC as the card without its periods has them.
- 1 to 8 periods a card.

| Message | Fix |
| :--- | :--- |
| `<where>: periods[<n>]: when_flags must be a non-empty list of flag names or <zone_id>/<flag> references` | name the flag that begins the period |
| `<where>: periods[<n>]: says nothing that is another then: give role, or persona, or both` | write what changes |
| `npcs/npc-g.md: periods.later.when_flags flag 'no_such' is not declared in this zone` | declare the flag in a quest |
| `personas/late.md: period 'nowhen' is not a period of the card of NPC 'npc-g' in this zone` | use the `id` of a period of the card |
| `personas/late.md: NPC 'npc-g' has no persona for the time before: a persona of a period stands for another one` | add a persona without `period` |

## Bells that ring the time (`chimes`)

```yaml
chimes:                                    # in environment.yaml
  every_min: 60                            # 60 when left out
  phases: ["morning", "afternoon"]         # all of them when left out
  bells:
    - {id: "tower_bell", name: "塔鐘", place: "燈守塔", say: "塔鐘響了一段短短的曲子"}
    - {id: "boat_bell", name: "船鐘", place: "霧堰村", say: "船鐘跟著敲了兩下"}
```

| Key | Type | Required |
| :--- | :--- | :--- |
| `every_min` | whole minutes, from 15 to the length of a day; counted from the beginning of each day | no |
| `phases` | the phases of the main cycle in which the bells ring: that of the very minute counts | no |
| `bells` | 1 to 16 of `{id, name, place, say}`; `place` is a place of the README, and required where there are several | **yes** |

- **One turn hears each ring**: the player's first after it, when that is within half an hour of the world's clock (or within the
  length of a turn, where turns are longer). Both of its requests have the ring under `【報時（引擎依時鐘算出，只有這一回合有）】`; every other turn has the bells under
  `【沒有鐘響（引擎依時鐘算出）】`, so that no model writes a ring from the text before. A
  turn that was voided heard nothing, so the next one does. In a shared world each player hears it once, whoever else plays.
- Of several bells the turn is told those at the places it is about (the places its request describes), or, when it is about none
  of theirs, all of them, each with its place.
- What was heard is kept with the player: `living.heard`, the minute of the ring, in the zone's snapshot of a game of one
  and, by zone, in the player's file of a shared world: a ring heard in one zone keeps nobody from hearing that of the next. It is not there before a first ring.

| Message | Fix |
| :--- | :--- |
| `environment.yaml: chimes: bells[<n>]: place: '海底' is not a place of this zone's README` | give a place's name as the README has it |
| `environment.yaml: chimes: bells[<n>]: place is required in a zone of several bells: which one a player hears goes by it` | say where the bell is |

## The weather of a day (`special_weather`, `weather_days`)

```yaml
special_weather:                           # in environment.yaml: weathers that never come by themselves
  - {id: "still_clear", note: "一點風也沒有，遠處的山看得見樹"}
weather_days:
  - {day: 3, weather: "still_clear"}                       # the third day of the world, whole
  - {day: 30, every_days: 90, weather: "still_clear"}      # the 30th, the 120th, ...
```

| Key | Type | Required |
| :--- | :--- | :--- |
| `special_weather[].id` | a name, none of the `weather_cycle` | **yes** |
| `special_weather[].note` | one line, 160 characters at most: told as `天氣說明` beside the weather while it is so | no |
| `weather_days[].day` | which day, counted from 1 (`第 N 輪` of the clock); a day is one loop of the main cycle, from its first phase on | **yes** |
| `weather_days[].every_days` | again every so many days | no |
| `weather_days[].weather` | a weather of the `weather_cycle` or of `special_weather` | **yes** |

- The weather holds for the whole day; every other day keeps the weather it had. An entry of that very day goes before one that comes again.
- **A host may give a day a weather too**, this one or one to come, and that goes over the pack's: `World.set_weather`,
  `Session.set_weather(day, weather)` in a game of one, `SharedWorld.set_weather(zone_id, day, weather)` in a shared world, and
  `seed-server play admin --data DATA weather ZONE DAY ID` with a server running (`None`, or `-`, takes it back). It is saved
  (`living.weather_days`) until that day is over.
- **Day numbers:** only `World.set_weather(day, weather)` counts from 0. The pack, the save, `Session`, `SharedWorld` and
  the admin command count from 1. For example, in Mistweir, `World.set_weather(1, "drizzle")` sets day 2,
  whereas `Session.set_weather(1, "drizzle")` sets day 1.
- `routine.json` may have a plan for such a weather, by its id.
- At most 16 special weathers, 64 days in the pack and 64 given by the host at a time.

| Message | Fix |
| :--- | :--- |
| `environment.yaml: special_weather[<n>]: id must be a unique name, and none of the weather_cycle` | a weather that comes by itself needs no entry |
| `environment.yaml: weather_days[<n>]: weather: 'snow' is not a weather of this zone` | add it to `weather_cycle` or `special_weather` |

## An event with stages (`events/*.yaml`)

```yaml
schema: "the-seed/world-event/v1"
event_id: "still-water"
title: "水不動的那幾天"                      # for whoever runs the world: told to no model and no player
starts: {from_day: 3, phases: ["morning_mist"], requires_flags: ["weir_opened"]}
rest_minutes: 20160
counts:
  led_home: {name: "領回村裡的人", goal: 2, flags: ["villager_led_home"]}
stages:
  - id: "signs"
    minutes: 1440
    signs: [{at: "蘆葦淺灘", say: "蘆葦沒有風也在晃，水面卻是平的。"}]
  - id: "alarm"
    minutes: 2880
    signs: [{at: "蘆葦淺灘", say: "水面底下有什麼繞著船底轉。"}]
    announce: "入夜以後請不要靠近淺灘。"
    routine: {geese: {away: true}, deep: {name: "水底的影子", at: "蘆葦淺灘", say: "一道長長的影子停在船底。"}}
    npcs: {npc-mw-ferry-girl: {at: "霧堰村", doing: "把船一艘艘拖上岸", knows: ["昨晚船底有東西撞了三下"]}}
    silences: ["tower_bell"]
    weather: "still_clear"
    done_when: {counts: ["led_home"]}
    done_next: "after"
  - {id: "faded", minutes: 720, signs: [{say: "東西好像自己走了。"}]}
  - {id: "after", minutes: 1440, closing: true, signs: [{at: "蘆葦淺灘", say: "水又開始拍石階了。"}]}
traces: [{at: "蘆葦淺灘", say: "石階最下面一級多了一道白色的水痕。"}]
```

| Key | Type | Required |
| :--- | :--- | :--- |
| `event_id`, `title` | a name, once in the zone; one line, 80 characters at most | **yes** |
| `starts` | when it begins by itself, once all of these hold: `from_day` (counted from 1), `phases` (of the main cycle), `requires_flags` (flags of `scope: world`). Without `starts` only a host begins it | no |
| `schema` | `the-seed/world-event/v1`, in the first 4 KiB of the file: one that does not say it there is somebody else's, and is left alone as a `routine.json` is | **yes** |
| `rest_minutes` | how long after the last event of the world this one may begin by itself; 20160 (fourteen days of 1,440 minutes) when left out | no |
| `repeatable` | whether it may come again; then it has no `counts` and no `done_when.flags`, for a flag holds for good, and rests for 1,440 minutes or more | no |
| `counts.<id>` | `{name, goal, flags}`: each player who sets one of these flags of the zone while the event is on counts for one, **once**, however many of the flags they set. In a game of one a count never goes past 1: let the clock lead on there | no |
| `stages` | 1 to 12, in order | **yes** |
| `traces` | 0 to 3 `{at, say}`: what can be seen afterwards, for good | no |
| a stage's `id`, `minutes` | a name (not `end`); how long it lasts at the most | **yes** |
| a stage's `signs` | 1 to 8 `{at, say}`: what one who is there sees or hears of it | **yes** |
| a stage's `done_when` | `{flags, counts}`: over sooner once these flags of `scope: world` all hold and these counts are all reached | no |
| a stage's `next`, `done_next` | where it leads when its minutes are up, and once `done_when` holds: a stage **after** it, or `end`; the stage below it when left out (`done_next`: as `next`) | no |
| a stage's `closing` | `true` on the stage a host's stop leads to | no |
| a stage's `announce` | one line, 200 characters at most, published to every player as the stage begins. One that names an NPC who does not appear to everybody (who waits for a flag in any zone, or whom a flag of one player ends) fails the strict audit; in a world that is played, no more than that the zone changed is published in its place | no |
| a stage's `routine` | laid over `routine.json`: `{at, say}` for a group of it, `{away: true}` for one that is not there, `{name, at, say}` for one that is there only now; and, beside `say`, `after_bell`: how it [comes and goes](#coming-and-going-within-a-stage-after_bell) while the stage lasts | no |
| a stage's `npcs` | `{at, doing, knows}` by NPC id: what stands for `此刻行程`, and what they know besides their card | no |
| a stage's `silences`, `weather` | bells of `chimes` that do not ring; the weather while the stage lasts | no |

**Only the engine moves an event.** By the clock, a flag that was set, or a host's word; no reply of a model has a field for it,
and a model is told nothing it could give away: neither the title, an id, how long a stage lasts nor what comes after.

- **It always ends.** Every stage has its minutes and leads only forward, so the longest way through is known: at most 20,160 minutes. With nobody there it
  goes on just the same, and one long move of the clock comes to what many short ones do (one of more than ten years at once is refused in a
  world with an event that comes again by itself). A world that is made, opened, or come back to in a save of several zones is
  brought up to its minute first, by the pack as it is now: nobody plays a stage that is over, and what ended while the clock moved ended when it was due. While a server is not running its world has
  no clock, and the event waits too.
- **What has happened stands as the save has it, whatever you change in the pack.** An event that is on and that the pack has no more, or whose
  stage has another id now, is over from the minute you opened the world with the change, and so rests from then; a stage you made shorter than
  it has been on is over from that minute too, and the next one begins with all of its minutes. What was here before stays in the save though the
  pack has it no more, also for the rest of the events of other zones: written again, it does not come again unless it is `repeatable`.
- A flag that sets an event off does so in the turn that sets it, when the hour allows it then.
- A bell is silent, or not, by the stage that was on at the minute it was due, whenever a player hears of it.
- How far a count is is told at a stage that waits for it (`done_when.counts`), and at no other: before, it would say what is to come.
- **One at a time**, in the whole of a shared world; in a game of one, in each zone (each has a clock of its own there).
- **It lies over the zone and is gone when it is over**: the routine, the weather, the bells and the cards underneath are what they were.
  Nothing of it is a flag. `traces` stay, but not of an event a host stopped; a request tells of the last six.
- What was done before counts: a stage whose `done_when` holds already is over as it begins.
- A quest with `during: ["still-water"]` or `during: ["still-water/alarm"]` in its frontmatter is told of, and its flags can be set,
  only while that event (or that stage) is on. A flag it shares with a quest that is there can be set for that one; what this one says
  brings it about (`trigger`), and its `afterwards`, are told of only while it is there, and the announcements call it by its title only
  once that has come. The same goes for a quest whose `prerequisites` do not hold yet.
- A line that names an NPC who is not there for the player (not yet, or gone) is left out of their requests: a sign, a line of the
  routine, what somebody knows, a count, a trace, a bell, the note of a weather. The validation warns of it.
- No NPC dies of an event: no field says so, and both models are told not to write it.

### Coming and going within a stage (`after_bell`)

```yaml
routine:                                   # of a stage
  otters:
    name: "水獺"
    at: "蘆葦淺灘"
    say: "水獺伏在石階邊喝水。"
    after_bell: {bell: "tower_bell", leaves_after: 5, away_for: 20, say: "石階邊只剩一串濕腳印。"}
```

- `leaves_after` minutes after each ring of that bell of `chimes` the group goes, and `away_for` minutes later it is back: whole minutes,
  together no more than `every_min`. Meanwhile `say` (and `at`) stand for its line; without them nothing is told of it.
- It follows from the clock alone, so nothing of it is saved. A bell that does not ring (`chimes.phases`) moves nobody, nor does a ring from before
  the stage began. A stage that keeps the bell silent (`silences`) cannot have it: an error.
- A request has the one line that holds now: no model is told that the group will go, or when it is back.

### What is gone again

The turns before go along with a request, and a model goes on from their text. So where a zone has a routine or events, both requests say in one fixed
sentence that of animals, crowds and strange things only those listed now are there: what the text before had and this request does not list has
left. So a sign that goes on into the next stage belongs in that stage's `signs` too.

**The host** begins one and stops it: `SharedWorld.start_event(zone_id, event_id)` and `stop_event()`, `Session.start_event(event_id)` and
`stop_event()`; `seed-server play admin --data DATA event-start still-water`, `event-stop`, and `world` to see where it stands; and
`/event`, `/event start still-water`, `/event stop` in `seed play`. `stop` needs no reason and no name: the event goes to its next `closing`
stage, or, when it has none or is there, is over at once. Once it was stopped it comes to `closing` stages only, whatever `next` says. Beginning one goes over `starts` and `rest_minutes`, not over
one that is on, nor one that was here and is not `repeatable`.

What is saved is where it stands (`living.event`: the stage, since when, the counts, the stages it came `through`, which time it is that it is here), which ones ended when, how, after how many times and
through which stages (`living.past`) and, for a day, which bells a stage that is over kept silent (`living.hushed`), in the world layer of a shared world, written with the clock or the turn that moved it, and in the zone's snapshot of a
game of one; with the player is which counts they are in (`living.counted`), and nobody else reads it. After a change of the pack that was accepted, an event or a stage that is not there any more is over, a count that is not there is dropped and a
new one begins at 0, each with a note; one that ended stays in `past` though the pack has it no more, so it does not come again if it is written anew.

| Message | Fix |
| :--- | :--- |
| `events/: 'x.yaml': not read, for it does not say schema: "the-seed/world-event/v1" at its beginning` | a warning: put the `schema` first, or leave the file to whoever reads it |
| `events/x.yaml: stages.alarm: minutes must be a whole number of 1 or more: a stage is over after them at the latest` | say how long the stage may last |
| `events/x.yaml: it may last 30000 minutes; an event is over after 20160 at the latest` | shorten the stages |
| `events/x.yaml: stages.alarm: next: 'signs' is neither a stage after this one nor end` | an event only goes forward |
| `events/x.yaml: stages.faded: no stage before it leads there` | lead a `next` or `done_next` to it, or take it out |
| `events/x.yaml: stages.alarm.done_when.flags: 'lantern_lit' is a flag of one player: what moves an event is a flag of scope world (or a count)` | count the flag, or give it `scope: world` |
| `events/x.yaml: stages.alarm: announce may not hold ：「: that is how a quest is told of in the announcements` | write the line without it |
| `zones/zone-a/events/x.yaml: stages.alarm.announce speaks of '白鷺僧' (zones/zone-b/npcs/npc-monk.md), who does not appear to everybody (appears_when): everybody would read that name, so the line is not published` | leave the name out |
| `events/x.yaml: stages.alarm.routine.otters.after_bell: leaves_after (0 or more) and away_for (1 or more) are whole minutes, together no more than the 60 from one ring to the next` | the group has to be back before the bell rings again |
| `quests/q.md: during: 'alarm' is not an event of this zone` | name the event, and the stage after a `/` |

## After a quest is done (`afterwards`)

```yaml
flag_rules:                                # in a quest's frontmatter
  bread_delivered: {trigger: "玩家把三條麵包都送到了"}
afterwards:
  bread_delivered: "她把架子擦乾淨，拿起最後那一條，自己咬了一口，笑了。"
```

- It maps a flag of the quest to one line, 300 characters at most, of what is still to be seen. The turn **after** the one that set the
  flag has it under `【剛完成的事（只有這一回合有）】`, for the player who set it, and no other turn has it, before or later. The
  models are told to write it if the player is still there, briefly, with no reward, no new quest, no hint and no hurry, and to
  leave it out if they have gone.
- It is told though the quest is over by then (`until_flags`). A turn that was voided does not use it up, nor does a look the engine told itself; a
  turn in another zone ends it.
- It is saved with the player (`living.finished`: the zone, the flag and a mark of the line) until it was told. A line the pack changed
  meanwhile is not told in its place.
- Do not name who leaves by that very flag (`until_flags`): the line is not told then, and the validation warns.
- One quest alone says it for a flag, and only when it was there as the flag was set: its event on, its `prerequisites` held.
- It is not in the quest's text, so nobody is told of it before: do not write it there too.

| Message | Fix |
| :--- | :--- |
| `quests/q.md: afterwards must map a flag of the quest to what is still to be seen once it is set` | write `flag: "one line"` |
| `quests/q.md: afterwards: 'nothing' is not a flag of this quest` | use a flag this quest declares |
