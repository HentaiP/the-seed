# Fights (`foes.json`)

Optional: a zone without the file is played, asked for and saved exactly as before. The author writes the numbers, the engine works every
round out of them, and tells most of them itself; a model is asked for the few that matter, and only tells what happened: no schema has a field for a hit, a wound or an end. The MCP tool
What a foe leaves behind is written in `trades.yaml` (`foe`, [trades.md](trades.md)). `validate_zone_files` does not take `foes.json`: check a zone that has it on disk (`seed validate`, `validate_zone`).

```json
{
  "schema": "the-seed/foes/v1",
  "hero": {"level": 3, "hp": 200, "attack": 40, "heavy": 70, "wields": "一把短劍"},
  "wakes": "你在港邊的長椅上醒來，身上的東西都在。",
  "foes": [
    {"id": "crab", "name": "大石蟹", "aliases": ["石蟹"], "level": 2, "hp": 100, "at": "石燈港", "look": "一隻石蟹舉著大螯，擋在石階上。",
     "moves": [
       {"id": "ram", "tell": ["石蟹壓低身子，對準你。", "石蟹的殼貼到地上，八隻腳收了起來。"], "hit": 60, "opens": true,
        "broken": ["牠衝過頭，一頭撞在繫船的石樁上。"]},
       {"id": "pinch", "tell": "石蟹張開大螯。", "hit": 20, "often": 3, "lands": ["大螯夾住你的褲管，扯掉一塊布。"]}],
     "lines": {"strike": ["短劍敲在殼上，火星跳了一下。", "你往殼縫裡刺，牠縮了一下。"], "failing": ["牠只剩一隻螯舉著。"]},
     "won": "石蟹翻過去，慢慢縮回水裡。", "wins": "crab_beaten"}
  ]
}
```

| Key | Type | Required |
| :--- | :--- | :--- |
| `schema` | `the-seed/foes/v1`; put it first: a `foes.json` that does not say it in its first 4 KiB is somebody else's file. It is not read, and the validation warns | **yes** |
| `note` | anything: for whoever edits the file (where the numbers are from) | no |
| `hero` | what every player fights with in this zone: `level`, `hp`, `attack` (what an ordinary blow takes), `heavy` (a heavy one; 1.6 times `attack` when left out), `defense` (0), `wields` (what they hold, 40 characters at most). In a pack that counts weapons ([trades.md](trades.md), `weapon`) what is held is of the player's bag instead: write `attack` and `heavy` for empty hands, and what a weapon adds goes onto both (onto `heavy` as much more as you made that heavier); the armour of the bag (`armor`) adds to `defense` | **yes**; `heavy`, `defense` no |
| `wakes` | one line: where one who fell wakes | **yes** |
| `foes[].id`, `name`, `aliases` | `id` once in the file; a player attacks by a name or an alias, two characters or more, and none that an NPC or another foe has | **yes**; `aliases` no |
| `foes[].level`, `hp`, `count`, `defense` | `count` (1 to 12, 1 when left out) of them fight together, each with `hp` | **yes**; `count`, `defense` no |
| `foes[].at`, `look` | a place of the README (or a name of the routine's `places`), and what is seen of them | no |
| `foes[].group` | in place of `at` and `look`: a group of `routine.json`. They are where it has them at this hour, seen as its line says | no |
| `foes[].flee` | how likely the first try to get away is, in percent (50); each try after it is 25 likelier, so everybody gets away in the end | no |
| `foes[].moves` | 1 to 8; a fight begins with the first of them, and after that they are drawn, one as `often` (1) as it says | **yes** |
| a move's `tell` | what is seen in the round **before** it, how a player knows what to do: a line, or a list of ways to say the same, which take turns | **yes** |
| a move's `hit`, `by` | what each of them that does it takes, and how many do it at the most (1) | **yes**; `by` no |
| a move's `opens` | the big one: a player on guard takes nothing of it, and the foe stands off balance for a round | no |
| a move's `lands`, `blocked`, `broken` | your own sentences for it: it hit; it hit one on guard; it came to nothing before the guard | no |
| `foes[].lines` | your own sentences for the rounds the engine tells, by kind (below) | no |
| `foes[].it` | how the foe is spoken of, `牠` when left out | no |
| `foes[].won` | one line: what is told once they are beaten | **yes** |
| `foes[].wins` | a flag of this zone that the won fight sets, by its rule (`requires_flags`, ...). No model may set it, so it needs no `trigger`; no `npc_present`, for nobody is on the stage of a fight | no |
| `foes[].phases`, `requires_flags`, `until_flags` | when they can be fought: in these phases of the main cycle, while all of the one hold and none of the other | no |

## A round

| The player | What it does |
| :--- | :--- |
| 攻擊 | an ordinary blow |
| 重擊 | a heavy one, and whatever hits the player in this round hits twice as hard |
| 防守 | what hits takes 35 percent; a move that `opens` takes nothing, and leaves the foe off balance |
| 逃跑 | gets away, or is hit |
| 喝〈名字〉 | only with something in the bag that `heals` ([trades.md](trades.md)): it gives back so much, no more than was lost, and what comes hits as ever. One is gone with the round. It has to be the whole line (`我喝一瓶回復藥水。` will do): one that says anything else is read for the other moves, and drinks nothing. Who is whole, or has none, plays no round and is told so; so does who drank less than `wait` rounds ago, where the item has one |

- The player goes first, and who is beaten strikes no more. A blow is a tenth more or less by chance, and half as much again on a foe off balance, who
  does nothing in that round. A defense `D` lets `S / (D + S)` of a blow through, `S` = 180 + 18 × the level of who strikes.
- **Won**: the flag of `wins`, where it may be set now. **Fallen**: the player wakes (`wakes`), whole, and loses nothing: no flag, no character. **Fled**: nothing.
- What the two sides have left is kept with the fight and nowhere else: the next one begins whole.
- Open combat with one complete order naming a present foe or its alias: 攻擊石蟹, 朝石蟹砍, 我現在用短劍攻擊石蟹一下.
  Neither the previous narration nor a suggestion supplies a missing name. An unmatched line containing a foe and an attack word
  asks for clarification; other lines outside combat follow ordinary play.
- In combat, 攻擊, 重擊牠, 防守, 閃避 and 逃跑 are complete moves. An unmatched line (including an aside, tag, question or sequence)
  spends no round and offers moves to choose from. Drinking is offered only when hurt and ready.
- An exact weapon name must be carried. A kind such as 揮劍 or 刺牠一劍 selects the only matching weapon, uses the ordinary attack if none matches,
  and asks again if several match.
- The engine's own lines, with the numbers, stand under every text.
- The dice follow from the fight's seed, which is in the save, and the number of the round: a round that is taken back or sent again comes out the same.
- A player who is moved to another zone is in no fight any more, nor is one whose foe the pack has no more as it was.

## Who tells it

A writer tells the first turn, the last, and where the fight takes a turn, each once: the first big move that came to nothing, half of what either side had,
a quarter. That is three to five texts of a fight, however long it is. The engine tells every other round at once, and the writer is told in a line what came
between. When a writer says what did not happen, or none answers, the engine tells that turn too: a fight is never held up for a model.

The engine has sentences that suit anybody. Yours go first, and none comes twice in a fight, or in the next one, while another is left: six of a kind last a player a day. Up to 24 of a kind, 160 characters each:

| `lines` | When |
| :--- | :--- |
| `rush_in`, `strike`, `strike_open` | an ordinary blow: from a distance (the first, or after a round on guard), close by, at a foe off balance |
| `trade` | an ordinary blow that is answered, now and then: both in one, whichever move the foe made. The engine's own stand here only where you gave neither `strike` nor `lands` |
| `heavy`, `heavy_open` | a heavy one, and at a foe off balance |
| `finish` | the blow that ends it, where no writer tells it |
| `guard`, `guard_idle` | on guard: something came, nothing did |
| `stuck`, `lands_behind` | could not get away, and was hit for it |
| `lands_heavy` | hit after a heavy blow |
| `weary`, `failing` | the foe has half of what it had, a quarter |
| `winded`, `faltering` | the player has |
| `felled` | one of several fell |
| `away` | got away |

What comes back is put behind `strike`, `rush_in` and `heavy`: leave the foe where it is in them, or it has jumped aside and runs into the player in one breath.
Write what one sees and feels, not what it means; name the weapon of `wields`, the ground, the beast. Four of `strike`, `lands` and `broken` are worth more than
one of each kind.

Write a `tell` that holds for one of them as for all, for they fall one by one; and give each foe at least one move that `opens` and one that does not: else
there is nothing to read.

`seed fights <zone> --pack-root <pack> --times 5` plays them without a model: how often a player wins, by three ways to play, and fights with your sentences as
a player reads them. The same `--seed`, the same fights: change a sentence and read them again. `--wears ID` puts armour of the pack on the player (once for each piece), `--weapon ID` a weapon in their hand; without it,
in a pack that has weapons, the hands are empty.

| Message | Fix |
| :--- | :--- |
| `foes.json: it does not say "schema": "the-seed/foes/v1" at its beginning, so it is not read` | a warning: put the `schema` first, or leave the file to whoever reads it |
| `foes.json: foe 'crab': wins: flag 'crab_beaten' is not declared in this zone` | declare it in a quest's `flag_rules`, `crab_beaten: {}` is enough |
| `foes.json: foes[<n>]: give group, or at and look: a group is where the routine has it, and seen as it says` | leave one of the two out |
| `foes.json: foe 'crab': it takes about 25000 ordinary blows to beat, one a round: is a number too large?` | a warning, past 60 of them |
| `foes.json: foe 'crab': all of its moves open, or none does: there is nothing to read from what is seen before them (opens)` | a warning: give it one move that `opens` and one that does not |
| `foes.json: foe 'crab': '船家' is what an NPC is called (npcs/npc-ferry.md): nobody of the cast is fought` | call the foe something else |
