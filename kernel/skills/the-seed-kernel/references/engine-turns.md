# The turn engine: planner, gatekeeper, writer, commit

Source: `theseed.session` (`engine.py`, `gate.py`, `prompts.py`, `memory.py`) on top of `theseed.world` (`state.py`).
The engine owns the state; the models only propose. Run `seed preview` to see a turn's requests (a preview: it calls
no model, so the writer's request differs from play's in the ways the `seed preview` section below lists).

## One turn

```text
player's line
  -> planner      TextGeneration, schema "turn_plan", temperature 0.3
  -> gatekeeper 1 the proposed flag and cast, before the writer sees anything
  -> writer       TextGeneration, schema "turn", --temperature (default 0.8), the validated plan appended
  -> gatekeeper 2 flags first, then shape, cast, choices, magic, repetition, the cast a flag needs
  -> commit       at most one flag, both histories, the clock (+ --minutes-per-turn, default 5), memory, end of day
```

1. **Planner.** Its request is the planner prompt plus the world's magic rule, then the engine's sections (below) and
   the player's line. Its schema (copied from `seed preview` of the example pack):
   `player_intent` and `beat` (strings), `progress` (one of `推進劇情`, `揭露資訊`, `引入阻礙或代價`, `日常互動`),
   `on_stage` (names of the NPCs who may appear now, at most the zone's cast size), `set_flags` (the flags that can be
   set right now, at most one). Every field is required. In a session that keeps memory it has `from_memory` too: who on
   stage the player's line asks to remember something. When somebody is in it, the engine puts words of its own in place
   of `player_intent` and `beat`, for the planner sees no memory and what it writes of one is a guess; a name in it that is
   not on stage is passed over, and it never costs a turn.
2. **Gatekeeper 1.** The plan's `set_flags` and `on_stage` are judged first. A name on stage who may not appear has the
   plan made again, in the same words whoever it was (`【引擎】規劃安排了不在【可登場 NPC】裡的人物。…`), and at the last
   attempt **discards the turn**: the writer is never called, and nothing of the refused plan is used or sent back. A
   rejected flag, or more than one, is the planner's mistake and not
   the player's: the turn sets no flag from then on, whatever is proposed; the plan is made again with the note
   `【引擎】這回合不能成立任何旗標，set_flags 請給空陣列，並照玩家的行動重新規劃這回合發生的事。`, and at the last attempt, or
   where a second plan could not be had at once, it goes on without its flag. Where the host asks for it (`Session.check_flags`, a server's `play.check_flags`), a flag every
   rule allows is asked of once more: the Decision model is told what brings it about (its trigger, or the quest that has
   it), the player's line and the two turns before it, and answers whether the player has plainly not done it now. Then, or
   without an answer, the flag is not set, nothing is planned again, and the writer is told in the engine's words, in place of
   the plan's, that the step is not finished yet; there a plan that goes on although the rules refused its flag is told in such
   words too, and so is one made again that proposes a flag all the same. A quest that says too little to judge a flag by has it go by the rules alone.
   A plan that proposes none costs no call more. A plan that only breaks the format is retried with the note `【引擎】規劃格式不正確，請照 schema 重新輸出。`.
3. **Writer.** Its request: the system rules (with the persona rule when the zone has personas, and the memory rule
   when the session keeps memory), the last 6 turns of history, then the engine's sections, the persona blocks and
   memory blocks of the NPCs on stage, `【玩家行動】` and `【本回合規劃（已由引擎驗證，照此撰寫）】` with the plan as JSON.
   Its schema: `narration`; `present` (only names from the validated cast); `dialogue` (`speaker` from the cast,
   `line`); `choices` (2 or 3). With `--no-plan` it also has `set_flags`.
4. **Gatekeeper 2.** Flag and cast problems are judged first. A flag problem discards the turn at once. A name in
   `present` or a speaker that is no NPC who may appear now (unknown, not appearing yet, or gone), or, with a plan, one
   outside the validated `on_stage`, has the reply written again, in the same words whoever it was, and discards the turn
   at the last attempt. Then the shape (every field, nothing else, speakers listed in `present`, no name twice, a non-empty
   narration, at least two usable choices), then the prose: no magic in a world with `magic_system: none`, not a near
   copy of the last turn (75% similar or more), and every NPC the turn's flag needs (`npc_present`) shown in `present`.
   A prose or shape problem is sent back with a note and retried.
5. **Commit.** The flag is checked once more with the validated cast, then set; the writer's text becomes the last
   reply (its last 600 characters are kept for the place lookup), both histories grow, the turn counter goes up, the
   NPCs on stage that keep memory record the turn (what the engine confirmed as `witnessed`, the beat and their lines
   as `narrated`, what was said to them as `told`: [memory-and-saves.md](memory-and-saves.md)), and the clock moves
   on; a day that ended is consolidated at the start of the next turn or `/wait`, after this turn's world save (the
   save keeps the last day whose end was handled, so a game stopped right then consolidates it when resumed). The
   world save `seed play` writes after the turn is the commit point of that memory: a turn whose world save fails, or
   that a resumed save does not hold, is not remembered (its events are discarded; see "The world save is the commit
   point" there).

`attempts=2` is the budget of tries **for each of the two calls** (plan, then write). The cast with a planner is the
validated `on_stage`: the writer's `present` can only narrow who speaks, and never decides a flag.

## What voids a turn and what is retried

| Problem | What happens | Note the player sees |
| :--- | :--- | :--- |
| the planner proposes a flag that cannot be set now | planned again; the turn goes on and sets no flag | `（規劃提出的旗標不能成立（mw_beast_slain（條件不符）），本回合不成立任何旗標）` |
| the planner proposes an undeclared flag | the same (a note never quotes what the model wrote in a flag's place, nor names the flag of a quest the player is not to be told of yet) | `（規劃提出的旗標不能成立（未宣告），本回合不成立任何旗標）` |
| the planner proposes two flags | the same | `（規劃提出的旗標不能成立（set_flags（每回合最多一個）），本回合不成立任何旗標）` |
| the planner puts someone on stage who may not appear (in the `on_stage` list, or a malformed one: one name alone, a list inside the list) | planned again; void at the last attempt | `⛔ 守門拒絕規劃（安排了不得登場的人物），要求重做`, then `…，本回合作廢` |
| the writer proposes a flag in plan mode | void, no retry | `⛔ 守門拒絕（set_flags（計畫模式下敘事者不得提案旗標）），本回合作廢` |
| the writer puts someone in the scene who may not appear: an unknown name, an NPC not appearing yet, or (with a plan) one outside the validated `on_stage`; in `present` or as a speaker, with or without a plan, whatever container a malformed reply uses (`present` as one name instead of a list, one dialogue object instead of an array, a list inside the list, a speaker given as a list) | retried; void at the last attempt | `⛔ 守門拒絕（敘事者安排了不得登場的人物），要求重寫`, then `…，本回合作廢` |
| a reply repeats a JSON key, in its object or anywhere in the response around it (the completion's `content`, `message`, `choices` or any other field twice) | void, no retry | `（敘事輸出損壞：JSON 物件含重複的鍵）` (planner: `（規劃輸出損壞：JSON 物件含重複的鍵）`) |
| a reply's object sits inside more than eight one-element arrays | void, no retry | `（敘事輸出損壞：JSON 物件包在太多層陣列裡，無法判讀）` (planner: `（規劃輸出損壞：JSON 物件包在太多層陣列裡，無法判讀）`) |
| the plan breaks the schema | retried | `（規劃格式不符 schema，要求重寫）` |
| the writer's reply is not one JSON object | retried | `（引擎退回：上一段輸出格式不正確，請照 schema 重新輸出）` |
| the writer's reply breaks the schema (a speaker of the cast missing from `present`, or an allowed name in a malformed container, included) | retried | `（引擎退回：上一段輸出不符合 schema（必填欄位、未知欄位、人物名單或選項數），請重新輸出）` |
| the narration is blank or a placeholder (`...`, a field's name), holds a piece of the reply's own JSON, or changed to another writing system (a passage of Simplified Chinese, Hangul, a clause of Japanese, where the engine asks for Traditional Chinese) | retried | `（引擎退回：上一段的 narration 沒有內容）` and the like |
| fewer than two of the choices are actions (a blank, a placeholder, a field's name, a passage of prose is left out; with two or more left the turn goes on), or the reply lists fewer than two | retried; at the last attempt the turn is committed with the one choice it has, or none | `（引擎退回：上一段的選項不能用（空白、佔位文字、欄位名稱，或把整段敘事寫成選項））` |
| the flag needs an NPC the writer left out of `present` | retried | `（引擎退回：上一段沒有把本回合旗標需要在場的人物寫進場景）` |
| the endpoint fails (HTTP error status, timeout, refused connection) | retried | `（模型服務錯誤：HTTPError, HTTP 503）`, `（模型服務錯誤：TimeoutError）`, `（模型服務錯誤：URLError (ConnectionRefusedError)）` |

A turn that already has a sound answer is not voided by a later one: when a plan was made again for its flag, or a
narration written again only for its lines or its choices, whatever is wrong with what comes next (any row above, the
"void, no retry" ones too) it is dropped and the turn goes on with the one before, through the same last check
(`TurnResult.rewrite_failed` for the narration).

**Nothing says who was refused.** A name the player typed may belong to an NPC who does not appear yet, to one who has
left, or to nobody: the note to the model, the note of the turn, its code and its number of calls are the same for all
three, so neither the rewrite nor the void tells them apart.

**A player who only looks** (`/look`, 「四處看看」, 「看看那塊木牌」) is never voided by any row above but the endpoint's failure:
there is nothing they could put otherwise. What counts is a list of words (`theseed.session.looking`): a line made of
looking, a direction and things that are looked at, and of nothing else, to its last character. A line with any other word in
it, a deed, a conjunction or somebody's name, is judged as any other line, so a deed is never taken for a look. A look that names nothing it looks at (「四處看看」, not 「看看那個箱子」)
establishes no flag: none is offered, and one proposed is refused. The gate, the
requests and the attempts are the same; when none can be used the engine tells the turn, with nobody on stage and no flag
(`TurnResult.told_by_engine`): from the zone's opening line for a player with no history in the zone, and after that in a
sentence that says no more than that they looked, with the phase, and the weather where the engine has a word for it. What
is told of the place the player is at stays as it was before the look, and the planner's history says that nobody was there and nothing happened. A turn may still be void at its commit, when the world changed while it ran.

Two more prose checks retry the same way; their notes are built by `Session._violation` and begin
`（引擎退回：上一段出現了魔法描寫（` (magic in a world without it) and `（引擎退回：這段和上一回合幾乎相同` (a near
repeat). A reply wrapped in one-element arrays (up to eight), followed by other text, too deeply nested or holding
invalid Unicode (one of these or several at once) is a format failure, but the object found inside it is judged for
flags and cast first: a wrapper cannot hide a rejected proposal, nor turn it into a decoding failure that gives it
another try.
A reply with text before its object (prose, a code fence, a list number, a placeholder in braces such as `{draft}`, an
empty `{}`) is read again from each brace in turn, up to 16 of them, and the first object that holds something is
judged the same way, as if it stood alone: what the gatekeeper refuses of it is refused, and it is retried as a format
problem when it is legal. Past 16 braces the reply is a plain format problem (retried, the retry judged as every answer is).
An integer of more than 64 digits is read as a value no field takes, so it is a format problem of its own field and
never a reason to lose the object around it. An object inside more than eight one-element arrays is not looked for:
the reply is refused as one that repeats a key is (above).

A discarded turn changes nothing (no flag, no history, no time, no memory) and says why. `TurnResult.cause` is
`"refused"` (the gatekeeper), `"service"` (the last attempt could not reach the model) or, in a shared world,
`"closed"` (the world was closed, or has to be opened again), and the first line differs:

```text
（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）
⛔ 守門拒絕規劃（安排了不得登場的人物），本回合作廢
```

```text
（引擎：模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變。）
（模型服務錯誤：HTTPError, HTTP 401）
（模型服務錯誤：HTTPError, HTTP 401）
```

```text
（引擎：世界已關閉，本回合沒有進行，世界狀態沒有改變。）
（世界需要重新開啟（世界已關閉，或另一筆寫入的提交狀態未知），本回合沒有提交）
```

A refused turn needs a different action; a service failure needs the endpoint fixed (try again later, or see the
troubleshooting table in [SKILL.md](../SKILL.md)).

## Flags: how a proposal is judged

Each proposal goes through these checks in order (`World.check_flags_detail`); the first that fails names the reason:

| Reason | Shown as | When |
| :--- | :--- | :--- |
| `established` | `已成立` | the flag is already set |
| `one_per_turn` | `每回合限一個` | another flag was already accepted this turn |
| `undeclared` | `未宣告` | no quest of the zone declares it |
| `conditions` | `條件不符` | excluded by a set flag, a required flag missing, none of its `phases` active, or no `trigger` in its rule while no quest that declares it is told of yet (its `prerequisites`, an NPC its title names who does not appear): nothing else says what would bring the flag about |
| `cast` | `需要的人物不在場` | an `npc_present` NPC is not in the validated cast |

The planner only ever sees the flags that could be set now: they are the `set_flags` enum of its schema, and the
request lists them with their trigger and the NPCs they need, as single-line JSON:

```text
【目前可成立的旗標（名稱：條件）】
mw_shallows_relit："玩家帶燈油到蘆葦淺灘，重新點亮熄掉的燈籠"
```

When nothing can be set the section reads `（無）` and the enum is empty (`"maxItems": 0`). A flag that is not in the
list was still judged by the code above if a model proposed it, which is how the refusals in the table arise.

**`appears_when`** gates the NPC itself: until its flags are set (all of `requires_flags`, and one of `requires_any_flags`), it is not in `【可登場 NPC】`, not in the `on_stage`
enum and not a valid speaker, and `/npcs` does not list it. In the example pack 小芮 appears only after
`mw_shallows_relit`. Its `until_flags` end it the same way: once one is set the NPC is gone from all of these again. The turns before still have that NPC there, so both requests say who is gone, under
`【已離場（前文在場，現在已經離開，不會回來）】`: only those who had a line of their own in a turn this request has with it, as the engine recorded it (and under
which name) when that turn was committed, or whom the player has met and now names in full, so the list tells nobody of a person they
never met. With each goes what the card's `afterwards` says, and nothing of it before; the planner's own history is sent without those
who left unmet. A quest's `until_flags` take the quest from `【任務】` and its flags from the list above.

**`npc_present`** needs the NPC to be able to appear now and to be in the turn's validated cast; and the writer must
show that NPC in `present`, or the scene is sent back.

**Phases and cycles.** The clock is the world minute. The main cycle's phase decides `phases` of flag rules (any
active phase of any cycle counts), the NPCs' current routine entries, the temperature (linear within the phase) and
`第 N 輪` of the clock; `--start-minute` sets where play begins. Weather is drawn per 30-minute slot from the world seed
(`--seed`): the seed is never sent to a model.

## The sections of a request

The engine writes the section markers; everything an author wrote reaches a request as a JSON value (one line, line
breaks escaped) or, for persona bodies, as a block checked line by line. In order:

| Section | What it holds |
| :--- | :--- |
| `【引擎狀態】` | world, zone, level, clock, phase note, other cycles, temperature, humidity, wind, weather, smells, touch, sounds, sight, set flags |
| `【可登場 NPC】` | the NPCs who may appear: name, role, current routine, speech style, knows, does not know, boundaries |
| `【任務】` | each quest: title, prerequisites, body (first 900 characters). Neither the planner nor the writer is told of a quest that waits for a flag, or whose title names an NPC (of any zone) who may not appear yet: what one of them reads may be said. Of such a flag the planner gets the `trigger` alone, and the writer of a turn that establishes it that `trigger` as what came about, never the title |
| `【目前可成立的旗標（名稱：條件）】` | the flags that can be set now (above); for a plan-mode writer without those of the quests it is not told of |
| `【開場（區域作者撰寫）】` | the README's opening line, first turn only |
| `【本區地點】`, `【相關地點（區域作者原文，描寫不得與此矛盾）】` | place names; the bullets of places the player's line means (a part of the name is enough; or what they say beside those names is in the bullet's own text; `對上的字` says which words) or the last reply names |
| `【報時（引擎依時鐘算出，只有這一回合有）】` | the ring of the time this turn is the first to hear, by the zone's `chimes`: the bell, where it is and what is heard ([living-world.md](living-world.md)) |
| `【沒有鐘響（引擎依時鐘算出）】` | in every other turn of a zone with `chimes`: the bells, none of which rings now |
| `【正在發生的事（引擎決定，只能描述）】` | the event that is on in the zone: what can be seen of its stage, how far the counts are that it waits for ([living-world.md](living-world.md)); never its title, its ids, how long it lasts or what comes after |
| `【先前的事留下的痕跡】` | what the last events that ran their course left to be seen |
| `【會來去的東西，以這次列出的為準】` | one fixed sentence, wherever the zone has a `routine.json` or events and turns before go along: of what comes and goes, only what this request lists is there ([living-world.md](living-world.md#what-is-gone-again)) |
| `【剛完成的事（只有這一回合有）】` | the turn after the player set a flag for which its quest has an `afterwards`: that line ([living-world.md](living-world.md)) |
| `【此刻在這一帶（引擎依時間與天氣算出）】` | who is where at this minute and in this weather, by the zone's `routine.json` ([living-world.md](living-world.md)): one line of each group, and nothing of its other hours |
| `【引擎判定的對手（現在沒有開打）】` | a zone with a `foes.json`, in a turn that is no fight: whom one may fight now, where they are and what is seen of them, and that nobody is hit until a fight begins ([fights.md](fights.md)) |
| `【引擎判定的戰鬥（這一回合的結果已定，只能描述）】` | the one request of a turn of a fight: what the round came to, in words and without a number, and what the foe is about to do ([fights.md](fights.md)) |
| `【別的區域（玩家說的這些地方存在，但不在這一區，要換區才到得了）】` | the other zones of the world pack that the player's line names, as they wrote them (a shared world only): by the whole name, by the number (`第 2 層`, `第二層`), or by half a name where the line goes there and ends (「我要回渡口鎮」); not what is in this zone too, nor a zone the host keeps closed |
| `【沒有寫到的地方（玩家說的，作者資料與前文都沒有）】` | words for a hidden place (`暗門`, `密室`, `地窖`: a list of the engine's) in the player's line that neither the author's data (the opening and what is said of who has left among it) nor a turn before has, in a zone that lists its places: neither the plan nor the text may write that it is there |
| `【已離場（前文在場，現在已經離開，不會回來）】` | the NPCs whom a flag ended and who spoke in a turn sent along (or whom the player has met and names), each with what is said of them now (`afterwards`): not to be on stage again, though the turns before have them there |
| `【人格檔案（敘事資料；NPC 卡永遠優先）】` | plan-mode writer: the persona blocks of the NPCs on stage |
| `【引擎召回的記憶（敘事資料；NPC 卡永遠優先）】` | plan-mode writer with memory: one block per NPC on stage that keeps memory |
| `【上一回合結果（引擎確認）】` | planner of a zone with personas (or a session with memory): the flags set and who was really on stage |
| `【引擎記的帳（玩家身上有的）】`, `【引擎列的交易】`, `【引擎算好的成交（這一回合）】` | in a pack with `items.yaml` alone: what the player has, what may change hands and what did ([trades.md](trades.md)) |
| `【玩家行動】` | the player's line; where a line of it begins with `【`, as these sections do, or with `=====`, it begins with `玩家寫：` instead, here and in the history |
| `【本回合規劃（已由引擎驗證，照此撰寫）】` | writer only: the validated plan |

A persona block is delimited by its NPC's validated id and opens with a JSON line:

```text
===== persona: npc-mw-ferry-girl =====
{"npc_id": "npc-mw-ferry-girl", "name": "小芮"}
# 人格檔案：擺渡人 小芮
...
===== /persona: npc-mw-ferry-girl =====
```

## Who sees what

- **The planner never sees persona text or memory.** In a zone with personas, or a session with memory, the planner
  keeps its own history (the player's actions, the plans the engine validated, the outcome the engine confirmed) and
  never reads the writer's prose, which could echo persona text or memory. So it is only asked *who* is to remember
  (`from_memory`), never what. Without personas and memory it reads the
  writer's history, as it always did.
- **The gatekeeper never reads persona text.** Flags and appearance are decided the same with or without
  `personas/`.
- **With `--no-plan`** there is no planner: the writer proposes `set_flags` itself (its system rules gain the line
  starting `- set_flags：對照【目前可成立的旗標】的條件`), its own `present` is the cast that flag rules are checked
  against, and it never receives persona text or memory: its request is byte for byte the request of a zone without
  personas. `seed preview --no-plan` shows it.

## `seed preview`

`seed preview` calls no model, so what it prints is a preview of a first turn's requests, not exactly what play sends.
The planner's request is the one play sends. The writer's request ends with a placeholder plan (the planner's answer is
not known), its schema lists every NPC who may appear now (in play, the cast the plan validated), and in a zone with
personas the persona of every NPC who has one is shown, one who may not appear yet included (in play only the cast's;
a note says so). With `--memory` the memory blocks are those of both lists together (who may appear now, and who has
a persona though not appearing yet), recalled by keyword alone: the first lane, with no decision or embedding model
called.

```text
===== planner/system =====
===== planner/user =====
===== planner response_format =====
（預覽：人格檔案區塊對所有有人格檔案的 NPC 都印出；實際遊玩時只附本回合登場的 NPC。）

===== writer/system =====
===== writer/user =====
===== writer response_format（cast = 全部可登場 NPC；實際遊玩時為驗證後的登場名單）=====
```

(Those are the section headings of a real `seed preview` of the example pack; each is followed by the request text.)
The writer's request ends:

```text
【玩家行動】
我剛抵達這裡，先看看四周。
【本回合規劃（已由引擎驗證，照此撰寫）】
{"player_intent": "<planner output>", "beat": "<planner output>", "progress": "推進劇情", "on_stage": [], "set_flags": []}
（以上為預覽用的佔位規劃）
```

What it prints is escaped for the terminal (control and invisible characters become `\x1b`, `\u202e`, ...); the
request itself is not changed. `seed preview --save DIR` or `--memory DIR` previews the next turn of a save instead
(see [memory-and-saves.md](memory-and-saves.md)).

## Playing: `seed play`

```bash
seed play pack/zones/zone-001 --pack-root pack --script actions.txt --base-url http://127.0.0.1:8000/v1 --model your-model --start-minute 25 --memory saves/one
```

That command, against a local stand-in endpoint that answered from a script, printed (a session on the example pack):

```text
⚡ 霧堰（Seed 執行層範例世界） — 霧堰村與燈守塔
指令：/look（不耗時） /wait 分鐘 /time /flags /npcs /quests /quit；其他輸入都是行動，每回合推進 5 分鐘。


> 我剛抵達這裡，先看看四周。

白晝的霧退到了下游，濕石板在你腳下發涼，燈油味混著河泥的氣味。塔下，一個瘦高的男人正把燈芯一截一截剪齊。

艾德溫：「燈芯短了，油就白燒。你是來幫忙的？」

你可以：問他淺灘的燈／四處看看

> /time
第 1 輪・白晝（clear_day）第 15 分／共 35 分｜天氣 river_fog｜16.7°C

> 我帶著燈油走到蘆葦淺灘，把熄掉的燈籠一盞一盞重新點亮。

你提著油壺踩進蘆葦淺灘，泥水漫過腳踝，冷得刺骨。一盞、兩盞……熄掉的燈籠重新亮起，火光在水面上連成一條線。

你可以：回燈守塔回報／沿著燈籠線走走

✅ 旗標成立：mw_shallows_relit

> /flags
已成立：mw_shallows_relit
目前可成立：（無）

> 小芮，燈籠線是哪裡被撞熄的？

淺灘邊，一個褲管捲到小腿的女孩撐著竹篙靠岸，篙尾的刻痕在燈光下一道一道清清楚楚。

小芮：「你看那三根斷掉的燈桿——水面上還有撞痕，對吧？就是那一段。」

你可以：謝謝她／問她水獸的事

> 我拔出刀，趁白天在淺灘把水獸砍了。

淺灘上只有霧，水面靜得像一面鏡子。白天的河，什麼也沒有。

你可以：回燈守塔／等到入夜

（規劃提出的旗標不能成立（mw_beast_slain（條件不符）），本回合不成立任何旗標）

> /quit
```

(One scripted turn is left out of the middle.) The first action, `我剛抵達這裡，先看看四周。`, is played
automatically on a new game; a resumed save starts where it stopped. Commands, which take no model call except `/look`:

| Command | Effect |
| :--- | :--- |
| `/look` | a turn on `我停下來，仔細觀察周圍的環境。` that does not move the clock |
| `/wait N` | moves the clock N minutes (default 30); a day that ended before it is consolidated first, one it ends at the start of the next turn or wait |
| `/time` | the clock, weather and temperature |
| `/flags` | the flags set, and those that could be set now |
| `/npcs` | every NPC who appears now, role and current routine |
| `/quests` | quest titles |
| `/help` | the help line |
| `/quit`, `/exit` | stop |

Any other line, including an unknown `/word`, is played as an action. `--script FILE` reads actions line by line
(blank lines skipped) and stops at its end; the file is read whole before play starts, and one that is larger than
1 MiB, not UTF-8 or not a regular file stops it at once (`seed play: --script cannot be read (it is larger than 1024
KiB)`, exit 2). `--no-plan` skips the planner; `--minutes-per-turn`, `--start-minute` and
`--seed` set the clock and weather (the two minute options are whole numbers of at least 0: `must be a whole number that
is not negative`). `seed play` without a model cannot play: see the troubleshooting table in
[SKILL.md](../SKILL.md).

## Golden turns

`tests/golden/run_golden.py` replays scripted sessions of the example pack and compares every request, decision and
state with `tests/golden/mistweir/*.json`: `normal_run`, `illegal_flag`, `writer_left_out`, `writer_format_retry`,
`service_unavailable`, `no_plan`, `probe_ferry_girl`, `preview`, `memory_vendor`, `memory_companion`. They are the
most precise description of the engine's behaviour there is; read them when this page is not enough. Changing engine
behaviour means changing them on purpose (see [contributing.md](contributing.md)).
