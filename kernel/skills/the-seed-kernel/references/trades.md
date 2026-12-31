# Money and things: `items.yaml` and `trades.yaml`

Both optional. In a pack with `items.yaml` the engine keeps count of what every player has; without it nothing here is there, and
requests, saves and audits are what they were, whatever other file of the name `trades.yaml` a zone has. The MCP tool that checks files in memory (`validate_zone_files`) takes neither file:
check a pack that has them on disk (`seed audit`).

There is one kind of rule, the **trade**: what a player gives and what they get, at once. A purchase, a sale, something handed over, a
quest's reward and something picked up are each one. A model says at most which trade a turn made, by its id. It reads amounts and
writes none: no field of a reply takes a number.

## `<pack root>/items.yaml`

Beside `world-pack.yaml`, for every zone alike.

```yaml
schema: "the-seed/items/v1"
items:
  short_sword: {name: "短劍", unit: "把", most: 1, about: "握把有點鬆"}
  herb: {name: "藥草", unit: "株", aliases: ["草藥"]}
```

| Key | Type |
| :--- | :--- |
| `schema` | `the-seed/items/v1`; put it first: a file whose `schema` does not say it in its first 4 KiB is somebody else's, whatever else in it does, and is left alone (a warning) |
| `items.<id>` | an id that is a name, and not `money`; at most 5,000 items, the file at most 4 MiB. How many there are changes no request |
| `name` | required: one line of at most 20 characters. No two items share a name or an alias |
| `unit` | what it is counted in, at most 4 characters (default `個`) |
| `about` | one line of at most 60 characters: the player reads it, and a model when the player speaks of the thing |
| `aliases` | at most 8 other names a player may use |
| `most` | how many one player has at the most, 1 to 9,999 (default 99). Lowered later, who has more keeps it and gets no more |
| `weapon` | of a weapon: what it adds to a blow, 0 to 9,999. What a player holds in a fight is one of their bag: the one their line names, else the one that adds the most, else nothing. As soon as one item has it, `attack` and `heavy` of every `foes.json` are of empty hands ([fights.md](fights.md)) |
| `armor` | of armour: what it adds to the `defense` of whoever has it, 1 to 9,999. It is worn for being in the bag |
| `part` | beside `armor`: which part it covers, a name of your own (`body`), or `shield`. Of each part the best one counts and the others do nothing; all that say none are one part |
| `hands` | beside `weapon`: 2 for one that takes both hands (default 1). In a round it is used in, no armour whose `part` is `shield` counts |
| `heals` | of something one drinks: how much it gives back in a fight, 1 to 9,999. 「喝〈名字〉」 is a move there ([fights.md](fights.md)); out of a fight nobody is hurt, and the engine says so and takes nothing. No name or alias of it may be in a move of a fight (`攻擊`, `防守`, `重擊`, `逃跑`) or in what a foe is called, nor they in it |
| `wait` | beside `heals`: for how many rounds after one the player drinks no other, 1 to 20 (default none) |

Money is called what `ruleset.currency_name` of the manifest says, which a pack with money in it has to have.

Write no trade for a drink of what `heals`: it would take a bottle where there is nothing to heal, and is an error.

## `<zone>/trades.yaml`

```yaml
schema: "the-seed/trades/v1"
trades:
  - id: "buy_short_sword"
    name: "買短劍"
    npc: "npc-smith"
    trigger: "玩家說定要買這把短劍"
    gives: {money: 300}
    gets: {short_sword: 1}
    stock: {count: 3, every_min: 1440}
  - id: "medicine_paid"
    name: "醫師的謝禮"
    flag: "medicine_delivered"
    gives: {herb: 3}
    gets: {money: 200}
```

| Key | Type |
| :--- | :--- |
| `id`, `name` | required: a name of its own in the zone; one line of at most 40 characters |
| `trigger` | required without `flag` or `foe`: what a player does that makes this trade, at most 160 characters. The planner judges by it, as by a flag's |
| `npc` | the `npc_id` of the NPC it is made with (not the name of the card's file), who has to be on stage; without it nobody has to be there (something picked up) |
| `gives`, `gets` | one or both: `money` or an item's id, and how many (at most 8 of them) |
| `once` | `true`: each player makes it once |
| `daily` | how often each player makes it in a day of the world (one loop of the zone's main cycle), 1 to 9,999. With `stock` both hold: so many for everybody, and so many of them for one player |
| `stock` | how many there are for everybody: a number (never again once they are gone), or `{count, every_min}`: as many again after each `every_min` minutes of the world (60 or more). Changed later, it brings nothing sooner than the new shelf is filled |
| `requires_flags`, `until_flags`, `phases` | when it can be made; at any other time nobody is told of it |
| `flag` | a flag of this zone: the trade happens as the flag is set, with it or not at all. It takes `id`, `name`, `gives` and `gets` alone: when and for whom is the flag's to say. While the player lacks what it takes, the flag cannot be set, so take nothing for a flag whose trigger can be met without it. Each player gets it once, though the flag were lost and set again |
| `rests` | `true`: it is a night at an inn (with a `daily`; with `npc` the player wakes beside them, without one a scene does not know where). A 3D scene is told of it (`play.loop`): it does the player good for one day of the world from then on, or until they go down, in the scene or in a fight of the text; then the night is over. Another before that begins the time anew, as often as `daily` lets them |
| `foe` | the id of a foe of this zone (`foes.json`): what they leave whenever they are beaten. It takes `id`, `name`, `gets` and `daily` alone; one foe, one trade. A `daily` that is used up leaves nothing more that day, and the fight is won all the same. Beaten in a 3D scene (`play.hunts`) they leave the same only when it has a `daily`, counted together. What the flag of a first win (`wins`) brings comes beside it, and that trade may take nothing: whoever had none of it could never win |

What a foe leaves may be another number each time. Write `[fewest, most]` in place of the number:

```yaml
  - {id: "boar_left", name: "野豬身上的東西", foe: "boar", gets: {money: [3, 7], boar_hide: [0, 2]}, daily: 4}
```

- Both ends count, and every number between them is as likely as any other. It is thrown once for each fight won, in the text and in a 3D scene alike: a round or a request sent again brings the same number.
- The fewest may be 0, and then that thing is not spoken of; one thing at least has to be 1 or more, for something is always left. The most is judged by the item's `most`, as a plain number is.
- Only a trade with `foe` takes it. A price, a quest's reward and what is picked up are plain numbers.

A thing that is not there each time, or that nobody gets twice, is written as a mapping:

```yaml
  - {id: "old_boar_left", name: "老野豬身上的東西", foe: "old-boar", gets: {money: [5, 11], broken_tusk: {count: 1, one_in: 12, once: true}}, daily: 6}
```

- `count` is a number or `[fewest, most]` (default 1). `one_in`: it is there one time in so many, 2 to 10,000, thrown with the rest. `once`: `true` for what each player gets a single time from this foe; from then on it is left out. One there was no room for was not had, and may come again.
- `first: true`, beside a `count` of `[0, most]` and nothing else: a player's first time has one at least, for a lesson or a quest that needs it; after that it is thrown as written. It is known by the thing: written at foes of several zones, it holds once for them all.
- One thing at least has neither `one_in` nor `once`. `daily` counts the fight, whatever was in it.

## `<pack root>/trades.yaml`: trades of many zones

Beside `world-pack.yaml`, in the same form, for what is the same everywhere: eating the bread one has, a drink of one's own water.

```yaml
schema: "the-seed/trades/v1"
trades:
  - {id: "eat_bread", name: "吃掉一個黑麵包", trigger: "玩家吃掉自己的黑麵包", gives: {black_bread: 1}}
  - {id: "pick_herb", name: "採一株藥草", trigger: "玩家蹲下來採藥草", gets: {herb: 1}, daily: 10, zones: ["zone-a", "zone-b"]}
```

- **Where:** in every zone, or in those of `zones` (zone ids).
- **Of two with one id the zone's own counts**, there and in no other zone: so a zone sets its own price for what is sold everywhere. The audit says where it is so (a warning).
- It has `id`, `name`, `trigger`, `gives`, `gets`, `stock`, `once`, `daily`, `requires_flags`, `until_flags` and `zones`; a flag is written with its zone (`<zone_id>/<flag>`, a shared one). `npc`, `flag` and `phases` are of one zone: such a trade is written there. At most 100 trades.
- `once` and `daily` count for a player over all the zones; a `stock` is a shelf in each zone.
- A model is told of at most 16 trades a turn, and a zone's own come first: of the pack's there are 4 at the most where the zone's would fill the list, and only those the line is about.
- In a pack whose one zone lies beside its manifest there is one `trades.yaml`, the zone's.

## In play

- **One trade a turn, as it is written.** Who wants three bottles buys three times, or its author writes a trade of three. The planner and the writer are told so; a story may tell of three all the same, and the bag counts one.
- **A turn fights or deals, and never both.** A line that attacks a foe by name is a turn of a fight, whatever else it says: nothing is bought in it, and in a fight nothing changes hands until it is won. What the foe leaves comes with the round that beats them, in the same write, so a round sent again, taken back or lost brings it once or not at all.
- **A reward is never refused for want of room**, nor is what a foe leaves: the quest is done, and the player gets as many as they can have. Any other trade that does not fit cannot be made.
- **What somebody new has** is `newcomer.carries` of the manifest, which counts in such a pack: `carries: {money: 0, short_sword: 1}`. Lines go beside them for what nobody counts: `carries: ["a linen shirt, boots", {money: 1000}, {short_sword: 1}]`; a line that names an item or the money is an error, for no sale would change it. A player from before the pack counted gets the same, once.
- **Who is in the middle of a quest is given what it asks for.** A flag may have been set before there was a trade for it: before the pack counted, or before its author wrote the trade. Of what such trades would have brought (`gets`, less what others of them took) the player is given as much as a flag that is not set yet, or an NPC who only takes it back, still asks for and they do not have. Money, and what nobody asks for any more, is not made up. Nothing has to be written for it. Their next turn says what it was (`TurnResult.made_up`). Each trade is made up for a single time, by its `id`: keep the id when you change what it gives, for another id is another trade. A flag of `scope: world` is nobody's own, for nobody wrote down who set it.
- **An item the pack has no more** stays in the save and is told to nobody; it is there again when the pack has it again.
- **Between players nothing changes hands**, and nothing leaves the world by the Seed Nexus.

## What a turn is told

| Section | Who reads it |
| :--- | :--- |
| `【引擎記的帳（玩家身上有的）】` | both: the money and, in a turn that makes a trade, what it changed, before and after; the things (all of them up to 8 kinds, else those the turn is about first, and how many more); the lines of `carries`; and what the player's line names that they do not have, by the word it has for it. Of the other things of the world a request says nothing |
| `【引擎列的交易】` | the planner: the trades that are open, at most 16: those the line names first, then those with somebody it names, then those it is about in other words (by the words of `name`, of the things and of `trigger`, so write there what a player would say), each with its id, its two sides, its `trigger`, and whether it can be made now or why not. The writer: those of the NPCs on stage, without id and `trigger`, in a turn that makes none |
| `【引擎算好的成交（這一回合）】` | the writer of a turn that makes one: what the player gives and gets. The bag it reads is the one after it |

The planner's schema gets `trade` (at most one id, of those that can be made now) after `player_intent`. One that cannot be is refused as
a flag is: the plan is made again once, and that turn sets no flag and makes no trade. A plan whose `beat` tells of money taken or goods
handed over and that names no trade is asked for once more; when it still does, the writer gets the engine's words in place of the beat.
A writer's request ends by saying that nothing changes hands, or that the trade is done and paid for, and that what is left is no part of
the price. The text may be wrong all the same: what holds is the bag, and a committed turn says what changed hands in the engine's own words
(`TurnResult.trade`), or, when the line or the story was about dealing and nothing did, that (`TurnResult.no_trade`: `這回合沒有買賣，背包沒有變。`).
Whether it was is told by the build of a clause, not by a list of words: it may be missed, and may be said once too often.

## What the audit says

| Message | What to do |
| :--- | :--- |
| `trades.yaml: the pack has no items.yaml beside world-pack.yaml: nobody would keep count of what changes hands` | write `items.yaml`, if with `items: {}` |
| `world-pack.yaml newcomer.carries: '腰上一把短劍' speaks of '短劍', which is counted: write {short_sword: how many} among the lines, and leave it out of them` | count it; what the line says of it goes in the item's `about` |
| `items.yaml: items.cord speaks of '小芮' (zones/zone-001/npcs/npc-g.md), who is not always there (appears_when): a thing is told of wherever somebody has it; leave them out of it` | name the thing without them |
| `trades.yaml: buy_lamp: npc: 'npc-smith' is not an NPC of this zone (npcs/npc-smith.md is 'char-smith')` | write the `npc_id` of the card |
| `trades.yaml: buy_lamp.gives: 'sword' is not an item of items.yaml` | write the item's id, or add the item |
| `trades.yaml: buy_lamp.gives: there is money in it, and world-pack.yaml does not say what it is called (ruleset.currency_name)` | name the money |
| `trades.yaml: take_rope: a player could take it again and again for nothing: say what they give for it, or once, daily or stock (or flag, for what a quest brings, or foe, for what somebody leaves who is beaten)` | one of these |
| `trades.yaml: boar_left: foe: 'boar' is not a foe of this zone (foes.json)` | write the foe's `id`, in the zone where they are fought |
| `trades.yaml: boar_left: gets.'money': must be a whole number, or [fewest, most]: two of them, the first 0 or more and the second greater` | write the smaller first |
| `trades.yaml: boar_left: gets: there may be nothing at all: of one of them write 1 or more as the fewest` | let one of them always be there |
| `trades.yaml: boar_left: gets: there may be nothing at all: of one of them write neither one_in nor once` | let one of them always be there |
| `trades.yaml: boar_left: gets.'boar_hide': first is true beside a count of [0, most] and nothing else: the first time there is one at least` | write `{count: [0, 2], first: true}` |
| `trades.yaml: birch_night: rests is a night at an inn, and the last one is known by its daily: write one beside it` | write how often in a day |
| `trades.yaml: buy_lamp: gets.lamp: must be a whole number of at least 1 and at most 9999 ([fewest, most] is for what a foe leaves)` | write one number |
| `trades.yaml: crab_prize: flag: 'crab_beaten' is set by beating 'crab' (foes.json, wins), and a fight that is won takes nothing: …` | leave `gives` out of it |
| `trades.yaml (beside world-pack.yaml): eat_bread: it is there in many zones, and npc are of one: write such a trade in that zone's trades.yaml` | write it there, or leave the key out |
| `zones/zone-a/trades.yaml: eat_bread is there in place of the one of that id of trades.yaml (beside world-pack.yaml); as it is, unless you mean it` | a warning: another id, if both are to be there |
| `trades.yaml: buy_lamp and sell_lamp: whoever makes the two of them in turn ('lamp') has more each time; a thing is sold for no more than it is bought for` | lower the price a shop pays. What is there again after a while (`every_min`) counts as any other |
| `trades.yaml: buy_oil, oil_for_rope, rope_for_pearl and sell_pearl: whoever makes them in turn ('oil') has more each time; …` | the same, over more trades |
| `zones/zone-a/trades.yaml: buy_lamp and zones/zone-b/trades.yaml: sell_there: whoever goes back and forth between them ('lamp') has more each time; as it is, unless you mean it` | a warning: a trader's way between two towns (over more trades: `whoever goes round between them`) |
| `zones/zone-a/trades.yaml: buy_lamp and zones/zone-a/trades.yaml: sell_lamp: whoever makes them has more ('lamp'), for as long as once and stock let them; as it is, unless you mean it` | a warning: a gain that ends |
| `trades.yaml: to go through the ways round of these trades takes more than 1000000 steps: whether any way round them pays is not known …` | the strict audit fails: nothing wrong was found, and nobody can say that nothing is. Many trades of several things for several things take long; those of money for one thing, or of things for one thing, do not |
| `zones/zone-a/trades.yaml: give_pearl: 'pearl' has to be given, and nothing in this world pack gives it to a player: it can never be made` | a warning: let some trade give it |
| `trades.yaml: drink_potion: 'potion' heals, and is drunk in a fight and nowhere else: a trade that takes it and gives nothing would take it for nothing; leave it out` | leave the trade out; what is handed to somebody names them (`npc`) |
| `items.yaml: items.broth: '石蟹湯' heals, and is drunk by its name: '石蟹' is what 'crab' is called (foes.json), and one may not be in the other` | call the drink something else |
| `trades.yaml: lamp_sold: with flag it happens as the flag is set, for whom and whenever that is: npc, trigger have no place in it` | put the conditions on the flag's rule |

Ways round of any length are looked for, in a zone and over all of them (`theseed.pack.rounds`). What is picked up or won is there to be sold and
is no way round; so is what comes with a flag or is left by a foe. A price that ends by a flag another waits for does not go with it. With enough in hand: that a
player has too little to begin with is not looked at.
