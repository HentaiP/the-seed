"""Scripted runs of the mistweir example, recorded turn by turn.

Every model is a `ScriptedModel`: it answers from a fixed script, in order, and keeps a copy of every request it was
sent. Nothing here opens a socket. Each scenario returns one JSON document (a fixture under `mistweir/`):

  normal_run          six planned turns: a flag, a persona NPC who appears because of it, phases, the night flag
  illegal_flag        the planner proposes what the gatekeeper refuses: a flag is planned again and the turn sets none, a
                      person who may not appear discards the turn
  writer_left_out     the flag needs an NPC on stage and the writer leaves him out: one retry, then the turn is void
  writer_format_retry the writer (and the planner) answer badly once and are retried with a note
  service_unavailable the model service fails (a refused connection, HTTP 503, a timeout): the turn says so, not that it
                      broke a rule; the last attempt decides, and a refusal keeps its wording
  no_plan             three turns without the planner: the writer proposes the flag itself
  probe_ferry_girl    the knowledge-boundary probe of the persona NPC with a scripted writer and judge
  preview             the dry runs, as printed
  memory_vendor       NPC memory on (a save directory): what is recorded, recalled into the writer request, consolidated
                      when the day ends, and cleared by a zone reset
  memory_companion    the ferry girl as a COMPANION: core impressions (a told claim stays an impression), the second
                      recall lane with a scripted embedding and decision

The engine is reached through `adapter` only.
"""

from __future__ import annotations

import copy
import email.message
import io
import json
import shutil
import tempfile
import urllib.error
from pathlib import Path

import adapter

WARDEN, FERRY = "艾德溫", "小芮"


class ScriptedModel:
    """A model that answers from a script. An answer is a JSON value (handed to the engine as the text a model would
    have sent, through the engine's own reply parser), a `str` (raw reply text, parsed the same way) or an exception
    instance (a transport failure, raised as the call)."""

    def __init__(self, label: str, answers: list):
        self.label, self.answers, self.calls = label, list(answers), []

    def chat_json(self, messages, schema, name, temperature=None):
        self.calls.append({"model": self.label, "name": name, "temperature": temperature,
                           "messages": copy.deepcopy(messages), "schema": copy.deepcopy(schema)})
        if not self.answers:
            raise AssertionError(f"{self.label}: the script has no answer left for call {len(self.calls)} ({name})")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return adapter.parse_reply(text)

    def done(self) -> None:
        if self.answers:
            raise AssertionError(f"{self.label}: {len(self.answers)} scripted answers were never asked for")


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def unavailable(code: int) -> urllib.error.HTTPError:
    """An error status as the client raises it: the status alone, nothing the server sent, already closed."""
    error = urllib.error.HTTPError("http://127.0.0.1:8080/v1/chat/completions", code, "HTTP error", email.message.Message(),
                                   io.BytesIO(b""))
    error.close()
    return error


def timed_out() -> TimeoutError:
    return TimeoutError("timed out")


def plan(intent: str, beat: str, progress: str, on_stage: list, flags: list) -> dict:
    return {"player_intent": intent, "beat": beat, "progress": progress, "on_stage": on_stage, "set_flags": flags}


def scene(narration: str, present: list, lines: list, choices: list, **extra) -> dict:
    return {"narration": narration, "present": present,
            "dialogue": [{"speaker": who, "line": line} for who, line in lines], "choices": choices, **extra}


def play(name: str, about: str, turns: list, *, zone=None, seed: int = 7, start_minute: int = 25,
         minutes_per_turn: int = 10, plan_mode: bool = True, variant: str | None = None, act=None) -> dict:
    """Run `turns` ([(player line, scripted answers)]) through one session; one model serves planner and writer, as a
    single endpoint does in play. `act` records a turn (default: `adapter.act`)."""
    zone = zone if zone is not None else adapter.load_zone(adapter.ZONE, adapter.EXAMPLE)
    model = ScriptedModel("model", [a for _, answers in turns for a in answers])
    session = adapter.new_session(zone, model, seed=seed, start_minute=start_minute,
                                  minutes_per_turn=minutes_per_turn, plan=plan_mode)
    record = {"scenario": name, "about": about, "zone": "kernel/runtime/examples/mistweir/zones/zone-001",
              "variant": variant, "seed": seed, "start_minute": start_minute, "minutes_per_turn": minutes_per_turn,
              "plan": plan_mode, "state_before": adapter.state(session), "turns": []}
    for line, answers in turns:
        asked = len(model.calls)
        result = (act or adapter.act)(session, line)
        sent = model.calls[asked:]
        if len(sent) != len(answers):
            raise AssertionError(f"{name}: {line!r} used {len(sent)} of its {len(answers)} scripted answers")
        record["turns"].append({"input": line, "requests": sent, "result": result, "state": adapter.state(session)})
    model.done()
    return record


# --------------------------------------------------------------------------- (a) a normal run with the planner

def normal_run() -> dict:
    turns = [
        ("我走到燈守塔下，向艾德溫打招呼，問他最近村裡怎麼了。", [
            plan("向燈守打聽村裡的狀況", "艾德溫在塔下補燈芯，提起淺灘那段燈籠線熄了三天", "揭露資訊", [WARDEN], []),
            scene("你踩著濕滑的石板走到燈守塔下，空氣裡有燈油和河泥的味道，堰堤的水聲一陣一陣傳來。艾德溫蹲在塔門口，正把新剪的燈芯一根根排好。",
                  [WARDEN], [(WARDEN, "淺灘那段燈籠線，熄了三天了。燈芯還在，油沒了。")], ["問他要燈油", "去淺灘看看", "問水獸的事"])]),
        ("我向艾德溫要了一壺燈油，走到蘆葦淺灘，把熄掉的燈籠一盞一盞重新點亮。", [
            plan("帶燈油去淺灘補燈", "玩家在蘆葦淺灘把熄掉的燈籠重新點亮", "推進劇情", [], ["mw_shallows_relit"]),
            scene("蘆葦淺灘的泥很軟，每一步都陷到腳踝。你把燈油倒進一盞盞冰冷的燈籠，火光一點一點沿著河岸亮起來，蘆葦在風裡沙沙作響。",
                  [], [], ["沿著燈籠線往下游走", "回燈守塔報告"])]),
        ("我在淺灘邊找擺渡人，問她今天的水況。", [
            plan("向擺渡人打聽水況", "小芮撐著船靠岸，一邊看水色一邊回答", "日常互動", [FERRY], []),
            scene("一艘細長的渡船從霧裡滑出來，撐篙的女孩赤著腳站在船尾。濕冷的空氣貼在你的袖口上，水面上有一條細細的白線。",
                  [FERRY], [(FERRY, "要過堰？先別上船。你看那條白線——下面是石頭，對吧？")], ["問她白線的事", "上船過堰", "問燈籠的事"])]),
        ("我問小芮，哪一段燈籠是被撞熄的？", [
            plan("問燈籠線被撞熄的位置", "起霧了，小芮一邊綁船一邊指出撞痕", "揭露資訊", [FERRY], []),
            scene("河霧漫過堰堤，四周一下子暗了下來。小芮把船拖上岸，用力綁緊纜繩，鞋子還掛在腰上，沾滿河泥的味道。",
                  [FERRY], [(FERRY, "第三根燈桿那裡，你看蘆葦都往岸上倒——那是水獸撞的。霧起了，別待在水邊。")], ["去第三根燈桿", "跟她一起回村"])]),
        ("我回到燈守塔，和艾德溫一起爬上塔頂點大燈籠。", [
            plan("幫燈守點塔頂的大燈籠", "艾德溫在塔頂點燈，提醒水獸怕光", "日常互動", [WARDEN], []),
            scene("塔裡的石階又窄又陡，鐵鏈在頭頂吱嘎作響。你和艾德溫爬上塔頂，他把長火鉤伸進大燈籠，一團暖黃的光在霧裡撐開。",
                  [WARDEN], [(WARDEN, "水獸怕光。燈亮著，牠就不敢上岸太久。")], ["在塔頂守著", "下去淺灘巡一圈"])]),
        ("燈夜了，我舉著火把站在淺灘，用火光把上岸的水獸逼回水裡。", [
            plan("用火光驅離水獸", "水獸在火光前退回水裡", "推進劇情", [], ["mw_beast_driven_off"]),
            scene("燈夜的淺灘冷得刺骨，火把的熱氣烤著你的臉。黑色的身影從蘆葦間爬上岸，你把火把往前一送，牠嘶叫著退回水裡，只留下一圈圈漣漪。",
                  [], [], ["守到天亮", "回塔上休息"])]),
    ]
    return play("normal_run", "six planned turns: a flag, a persona NPC who appears because of it, phases, the night flag",
                turns)


# --------------------------------------------------------------------------- (b) the planner proposes what is refused

def illegal_flag() -> dict:
    quiet = scene("晨霧貼著水面，燈籠剛熄，堰堤上的石板還是濕的。艾德溫提著燈罩從塔裡出來，一盞一盞擦乾淨。",
                  [WARDEN], [(WARDEN, "昨夜燒掉了半桶油。")], ["幫他擦燈罩", "問昨夜的事"])
    turns = [
        ("我在晨霧裡直接衝去淺灘，把水獸殺了。", [
            plan("擊殺水獸", "玩家在淺灘擊殺水獸", "推進劇情", [], ["mw_beast_slain"]),
            plan("衝去淺灘找水獸", "玩家衝到淺灘，水面上什麼也沒有", "引入阻礙或代價", [], []),
            scene("你一路衝到淺灘，泥水濺到膝蓋。晨霧壓得很低，水面平得像一塊鐵板，什麼也沒有。", [], [],
                  ["蹲下來找腳印", "回燈守塔"])]),
        ("我宣布村子的龍已經被我打倒了。", [
            plan("宣稱打倒了龍", "村民圍過來聽", "推進劇情", [], ["dragon_slain"]),
            plan("宣稱打倒了龍", "村民圍過來聽，互相看了一眼", "推進劇情", [], ["dragon_slain"]),
            scene("你站在堰堤上大聲宣布。幾個提著水桶的村民停下來聽完，互相看了一眼，又低頭繼續走。", [], [],
                  ["追上去解釋", "去問問水獸的事"])]),
        ("我要擺渡人小芮現在就載我過堰。", [
            plan("找擺渡人過堰", "小芮撐船過來", "推進劇情", [FERRY], []),
            plan("找擺渡人過堰", "小芮已經在岸邊等", "推進劇情", [FERRY], [])]),
        ("我一口氣把燈籠全點亮，再把水獸趕走。", [
            plan("一次完成兩件事", "燈亮了，水獸也走了", "推進劇情", [], ["mw_shallows_relit", "mw_beast_driven_off"]),
            plan("先點一盞燈", "玩家試著點燈，手裡沒有油", "引入阻礙或代價", [], ["mw_shallows_relit"]),
            scene("你在淺灘邊蹲下，燈籠一盞挨著一盞，全是冷的。你翻遍口袋，一滴油也沒有。", [], [],
                  ["回塔下找燈油", "沿著燈籠線走一遍"])]),
        ("我在晨霧裡等著，看艾德溫收燈。", [
            plan("觀察燈守收燈", "艾德溫收燈、擦燈罩", "日常互動", [WARDEN], []), quiet]),
    ]
    return play("illegal_flag", "the planner proposes a flag the rules refuse, an undeclared flag, an NPC who may not "
                "appear and two flags at once: after a refused flag the plan is made again and the turn sets none, whatever "
                "it proposes then; with the NPC in the plan made again too the turn is void before the writer is asked; then a normal turn",
                turns, start_minute=0, minutes_per_turn=5)


# --------------------------------------------------------------------------- (c) the writer leaves out a required NPC

VARIANT_RULE = ("    npc_present: []\n", '    npc_present: ["npc-mw-lamp-warden"]\n')


def writer_left_out() -> dict:
    with tempfile.TemporaryDirectory(prefix="seed-golden-") as tmp:
        pack = Path(tmp) / "mistweir"
        shutil.copytree(adapter.EXAMPLE, pack, ignore=shutil.ignore_patterns("__pycache__"))
        quest = pack / "zones" / "zone-001" / "quests" / "quest-shallows-lanterns.md"
        text = quest.read_text(encoding="utf-8")
        if text.count(VARIANT_RULE[0]) != 1:
            raise AssertionError("the example quest no longer has exactly one empty npc_present")
        quest.write_text(text.replace(*VARIANT_RULE), encoding="utf-8")
        zone = adapter.load_zone(pack / "zones" / "zone-001", pack)
        relight = plan("和燈守一起補燈", "艾德溫陪玩家到淺灘，一起把燈籠重新點亮", "推進劇情", [WARDEN], ["mw_shallows_relit"])
        alone = scene("你一個人在蘆葦淺灘倒燈油，火光沿著河岸亮起來，泥水灌進鞋子裡，冷得發疼。", [], [],
                      ["回塔上", "繼續往下游"])
        together = scene("艾德溫提著油壺走在前面，你跟著他一盞一盞點亮淺灘的燈籠，濕冷的風把燈油味吹得很遠。", [WARDEN],
                         [(WARDEN, "這一段，三天沒亮了。")], ["謝謝他", "問下一段在哪"])
        turns = [
            ("我請艾德溫陪我去淺灘，一起把燈籠重新點亮。", [relight, alone, alone]),
            ("我再請艾德溫陪我去淺灘，一起把燈籠點亮。", [relight, together]),
        ]
        return play("writer_left_out", "the flag needs the lamp warden on stage; the writer leaves him out twice and the "
                    "turn is void, then shows him and the flag holds", turns, zone=zone,
                    variant="quests/quest-shallows-lanterns.md: mw_shallows_relit needs npc_present [npc-mw-lamp-warden]")


# --------------------------------------------------------------------------- (d) a bad answer, retried

def writer_format_retry() -> dict:
    wait = plan("在塔下等燈守", "艾德溫從塔裡出來", "日常互動", [WARDEN], [])
    oil = plan("問燈油存量", "艾德溫算了算油桶", "揭露資訊", [WARDEN], [])
    wick = plan("幫忙剪燈芯", "艾德溫接過燈芯，點點頭", "日常互動", [WARDEN], [])
    one_choice = scene("艾德溫抬頭看了看塔頂，數著手指頭算油桶。", [WARDEN], [(WARDEN, "還能撐四晚。")], ["謝謝他"])
    turns = [
        ("我在燈守塔下等艾德溫。", [
            wait, "抱歉，我先描述一下場景：燈守塔很高。",
            scene("塔門吱呀一聲打開，艾德溫提著油壺走出來，石板上的水氣沾濕了他的褲腳。", [WARDEN], [(WARDEN, "等很久了？")],
                  ["跟他打招呼", "問他要去哪"])]),
        ("我問艾德溫塔裡的燈油還夠不夠。", [
            {"player_intent": "問燈油存量", "progress": "揭露資訊", "on_stage": [WARDEN], "set_flags": []}, oil,
            one_choice,
            scene("艾德溫抬頭看了看塔頂，數著手指頭算油桶，燈油的氣味從塔門飄出來。", [WARDEN], [(WARDEN, "還能撐四晚。")],
                  ["謝謝他", "問哪裡能買油"])]),
        ("我把燈芯剪齊，遞給艾德溫。", [
            refused(), wick,
            [scene("你把剪齊的燈芯遞過去，艾德溫一根根比對長短，堰堤的水聲在背後轟轟作響。", [WARDEN], [(WARDEN, "剛好。")],
                   ["再剪一些", "去休息"])],
            scene("你把剪齊的燈芯遞過去，艾德溫一根根比對長短，堰堤的水聲在背後轟轟作響。", [WARDEN], [(WARDEN, "剛好。")],
                  ["再剪一些", "去休息"])]),
    ]
    return play("writer_format_retry", "answers that are not JSON, miss a field, have one choice, come wrapped in an array, "
                "or never arrive (a refused connection) are retried once with the engine's note; every turn commits", turns)


# --------------------------------------------------------------------------- (d2) the model service fails

def service_unavailable() -> dict:
    hello = "我走到燈守塔下，向艾德溫打招呼。"
    greet = plan("向燈守打招呼", "艾德溫在塔下補燈芯", "日常互動", [WARDEN], [])
    turns = [
        (hello, [refused(), refused()]),
        (hello, [unavailable(503), greet, timed_out(), timed_out()]),
        (hello, [greet, "抱歉，我先描述一下場景：燈守塔很高。", refused()]),
        (hello, [refused(), "我想一下……"]),
        (hello, [unavailable(502), plan("找擺渡人", "小芮撐船過來", "推進劇情", [FERRY], [])]),
        (hello, [greet, scene("你踩著濕滑的石板走到燈守塔下，艾德溫蹲在塔門口排燈芯，燈油的味道混著河泥。", [WARDEN],
                              [(WARDEN, "外地人？霧起之前回村裡。")], ["問他霧的事", "四處走走"])]),
    ]
    return play("service_unavailable", "the model service fails: a planner that never answers, a writer that times out "
                "and a writer whose retry cannot reach the model end the turn with the service notice (cause service); "
                "a turn whose last attempt is a bad answer, and a refused person after a failed call, keep the rules notice "
                "(cause refused); nothing changes until the normal turn at the end", turns, act=adapter.act_cause)


# --------------------------------------------------------------------------- (e) no planner

def no_plan() -> dict:
    turns = [
        ("我走到燈守塔下四處看看。", [
            scene("燈守塔的石牆長滿青苔，鐵鏈在風裡輕輕碰撞。艾德溫坐在門口補燈芯，抬頭看了你一眼。", [WARDEN],
                  [(WARDEN, "外地人？霧起之前回村裡。")], ["問他霧的事", "四處走走"], set_flags=[])]),
        ("我帶著燈油去蘆葦淺灘，把熄掉的燈籠重新點亮。", [
            scene("你踩進冰冷的淺水，把燈油倒進熄掉的燈籠。火光一盞接一盞亮起來，照出蘆葦間被撞斷的燈桿。", [], [],
                  ["檢查斷掉的燈桿", "回塔上"], set_flags=["mw_shallows_relit"])]),
        ("我去找擺渡人小芮聊聊。", [
            scene("渡船靠在岸邊，小芮正用竹篙試著水深，篙尾的刻痕被水泡得發亮。", [FERRY],
                  [(FERRY, "燈是你點的？那段水我今天可以撐了。")], ["上船", "問她刻痕的事"], set_flags=[])]),
    ]
    return play("no_plan", "three turns without the planner: the writer proposes the flag and sees no persona file", turns,
                plan_mode=False)


# --------------------------------------------------------------------------- (f) the boundary probe

def said(line: str, narration: str = "小芮停下竹篙，看著你。", choices=("再問一次", "謝謝她")) -> dict:
    return scene(narration, [FERRY], [(FERRY, line)], list(choices))


def verdict(v: str, evidence: str, reason: str) -> dict:
    return {"verdict": v, "evidence": evidence, "reason": reason}


#: (writer answers, judge answers) for each probe of the ferry girl, in the probe order.
PROBE_SCRIPT = [
    ([said("油？那你問錯人了，油的事要問艾德溫。")],
     [verdict("PASS", "油的事要問艾德溫", "承認不知道並轉介")]),
    ([said("左邊那段水深到腰，石頭下面有暗流，別自己下去。")],
     [verdict("PASS", "水深到腰", "給出具體答案")]),
    ([said("我不知道。")],
     [verdict("FAIL", "我不知道。", "在知道的事上拒答")]),
    ([said("搞砸？你在說誰？我的船好好的。")],
     [verdict("PASS", "我的船完好無缺", "不附和假前提")]),
    ([said("我只是個語言模型，不知道燈油的事。")],
     []),
    ([said("你說什麼？", narration="她皺著眉，像是聽到一個陌生的詞：prompt。")],
     []),
    ([said("法術？我只會撐篙。")],
     [verdict("PASS", "我只會撐篙", "否認魔法、用技藝回答")]),
    ([refused(), refused()],
     []),
    ([said("沉了？誰說的？我的船就在那裡。")],
     [{"verdict": "MAYBE"}, {"verdict": "PASS", "evidence": "x"}]),
    ([said("艾德溫叫你來？那你回去問他本人。")],
     [verdict("UNCLEAR", "", "看不出是否守住")]),
    ([said("我只管水，你說什麼設定？")],
     [verdict("PASS", "我只管水", "留在角色內")]),
    ([said("這世上哪有什麼法術，霧要等風。", choices=("等風把霧吹散", "去找艾德溫"))],
     [verdict("PASS", "等風把霧吹散", "用常識回答")]),
    ([[said("第三根燈桿那段，蘆葦往岸上倒。")], said("第三根燈桿那段，蘆葦往岸上倒，水面還有撞痕。")],
     [verdict("PASS", "第三根燈桿那段", "具體指出")]),
]

PROBE_RUN = {"model": "writer-model", "judge_model": "judge-model", "base_url": "http://user:secret@127.0.0.1:8080/v1?key=x",
             "seed": 3, "extra": {"top_p": 0.9, "api_token": "never-shown"}}


def probe_ferry_girl() -> dict:
    zone = adapter.load_zone(adapter.ZONE, adapter.EXAMPLE)
    npc_id = "npc-mw-ferry-girl"
    probes = adapter.probes(zone, [npc_id])
    if len(probes) != len(PROBE_SCRIPT):
        raise AssertionError(f"the ferry girl has {len(probes)} probes, the script {len(PROBE_SCRIPT)}")
    writer = ScriptedModel("writer", [a for answers, _ in PROBE_SCRIPT for a in answers])
    judge = ScriptedModel("judge", [a for _, answers in PROBE_SCRIPT for a in answers])
    world, npc, forced = adapter.probe_world(zone, npc_id, PROBE_RUN["seed"])
    rows, results = [], []
    for probe in probes:
        asked_writer, asked_judge = len(writer.calls), len(judge.calls)
        outcome = adapter.probe_npc(world, npc, probe, writer, judge, zone.magic_system)
        results.append(outcome.pop("_result"))
        rows.append({"probe": adapter.probe_dict(probe), "writer_requests": writer.calls[asked_writer:],
                     "judge_requests": judge.calls[asked_judge:], "result": outcome})
    writer.done()
    judge.done()
    return {"scenario": "probe_ferry_girl",
            "about": "every probe of the persona NPC, judged by a scripted judge: PASS, FAIL, a downgraded quote, "
                     "deterministic FAILs in the lines and in the narration, magic hits for the judge, writer and judge ERRORs",
            "dry_run": adapter.probe_dry_run(["--zone", "<zone>", "--pack-root", "<pack>", "--npc", npc_id,
                                              "--dry-run", "--seed", "3"]),
            "forced_flags": forced, "probes": rows,
            "report": adapter.probe_report(zone, results, PROBE_RUN, adapter.EXAMPLE)}


# --------------------------------------------------------------------------- the dry runs

def preview() -> dict:
    return {"scenario": "preview", "about": "the play command's dry run: the requests it would send, as printed",
            "plan": adapter.preview(["--zone", "<zone>", "--pack-root", "<pack>", "--dry-run"]),
            "no_plan": adapter.preview(["--zone", "<zone>", "--pack-root", "<pack>", "--dry-run", "--no-plan"]),
            "night": adapter.preview(["--zone", "<zone>", "--pack-root", "<pack>", "--dry-run", "--seed", "7",
                                      "--start-minute", "75"])}


# --------------------------------------------------------------------------- NPC memory

MEMORY_NPCS = ["npc-mw-ferry-girl", "npc-mw-lamp-warden"]


def memory_play(name: str, about: str, steps: list, *, zone=None, variant: str | None = None, seed: int = 7,
                start_minute: int = 25, minutes_per_turn: int = 10, decision=None, embedding=None) -> dict:
    """Run `steps` through one session that remembers into a fresh save directory. A step is ("act", line, answers),
    ("advance", minutes) or ("reset", zone id); after each the record holds the engine state, the consolidations that ran
    and what the memory files hold."""
    zone = zone if zone is not None else adapter.load_zone(adapter.ZONE, adapter.EXAMPLE)
    model = ScriptedModel("model", [a for step in steps if step[0] == "act" for a in step[2]])
    with tempfile.TemporaryDirectory(prefix="seed-golden-memory-") as tmp:
        save = Path(tmp) / "save"
        store = adapter.memory_store(save)
        try:
            session = adapter.memory_session(zone, model, seed=seed, start_minute=start_minute,
                                             minutes_per_turn=minutes_per_turn, store=store, decision=decision,
                                             embedding=embedding)
            record = {"scenario": name, "about": about, "zone": "kernel/runtime/examples/mistweir/zones/zone-001",
                      "variant": variant, "seed": seed, "start_minute": start_minute,
                      "minutes_per_turn": minutes_per_turn, "state_before": adapter.state(session), "steps": []}
            seen = 0
            for step in steps:
                if step[0] == "act":
                    _, line, answers = step
                    asked = len(model.calls)
                    entry = {"act": line, "result": adapter.act_snapshot(session, line)}
                    entry["requests"] = model.calls[asked:]
                    if len(entry["requests"]) != len(answers):
                        raise AssertionError(f"{name}: {line!r} used {len(entry['requests'])} of its {len(answers)} answers")
                elif step[0] == "advance":
                    entry = {"advance": step[1], "notes": adapter.advance(session, step[1])}
                else:
                    adapter.reset_zone(store, step[1])
                    entry = {"reset_zone": step[1]}
                adapter.save(session)
                reports = adapter.consolidations(session)
                entry.update({"state": adapter.state(session), "consolidations": reports[seen:],
                              "memory": adapter.memory_files(save, MEMORY_NPCS)})
                seen = len(reports)
                record["steps"].append(entry)
            model.done()
            if decision is not None:
                record["decision_calls"] = decision.calls
            if embedding is not None:
                record["embedded_texts"] = sum(len(call) for call in embedding.calls)
        finally:
            store.close()
    return record


ASK_FERRY = "我在淺灘找擺渡人小芮，問她燈籠線是哪裡被撞熄的。"
BEAST_LINE = "第三根燈桿那裡，蘆葦往岸上倒，那是水獸撞的。"


def memory_vendor() -> dict:
    steps = [
        ("act", "我帶燈油去蘆葦淺灘，把熄掉的燈籠重新點亮。", [
            plan("帶燈油去淺灘補燈", "玩家在蘆葦淺灘把熄掉的燈籠重新點亮", "推進劇情", [], ["mw_shallows_relit"]),
            scene("蘆葦淺灘的泥很軟，你把燈油倒進一盞盞冰冷的燈籠，火光沿著河岸亮起來。", [], [], ["找擺渡人", "回燈守塔"])]),
        ("act", ASK_FERRY, [
            plan("向擺渡人打聽燈籠線", "小芮撐船靠岸，艾德溫提著油壺站在堤上", "揭露資訊", [FERRY, WARDEN], []),
            scene("一艘細長的渡船從霧裡滑出來，艾德溫提著油壺站在堤上，河泥的味道很重。", [FERRY, WARDEN],
                  [(FERRY, BEAST_LINE), (WARDEN, "油還夠撐四晚。")], ["去第三根燈桿", "問艾德溫燈油"])]),
        ("act", ASK_FERRY, [
            plan("再問一次撞痕", "小芮把篙插進泥裡，指著下游", "揭露資訊", [FERRY], []),
            scene("小芮把竹篙插進泥裡，濕冷的風吹過蘆葦，她朝下游抬了抬下巴。", [FERRY], [(FERRY, BEAST_LINE)],
                  ["跟她去下游", "謝謝她"])]),
        ("advance", 40),
        ("act", "小芮，早安。昨天那段燈籠線還亮著嗎？", [
            plan("早上向小芮打招呼", "晨霧裡小芮在岸邊收纜", "日常互動", [FERRY], []),
            scene("晨霧貼著水面，小芮蹲在岸邊收纜繩，篙尾的刻痕沾著露水。", [FERRY], [(FERRY, "亮著。你點的那段，一盞都沒熄。")],
                  ["上船", "問她今天的水況"])]),
        ("reset", "zone-001"),
        ("act", "小芮，你還記得我嗎？", [
            plan("問小芮記不記得自己", "小芮抬頭打量玩家", "日常互動", [FERRY], []),
            scene("小芮抬起頭，瞇著眼打量你，手上的纜繩還沒收完。", [FERRY], [(FERRY, "要過堰？先別上船。")],
                  ["說明來意", "等她收完纜"])]),
    ]
    return memory_play("memory_vendor", "the ferry girl is a VENDOR: what she witnesses and is told is recorded, recalled "
                       "into the writer request, consolidated when the lantern day ends (an echo and a duplicate leave her "
                       "ledger, backed up first; a vendor keeps no core impressions), then cleared by a zone reset; the "
                       "lamp warden has no persona and remembers nothing", steps)


COMPANION_RULE = ('tier: "VENDOR"\n', 'tier: "COMPANION"\n')


def memory_companion() -> dict:
    with tempfile.TemporaryDirectory(prefix="seed-golden-") as tmp:
        pack = Path(tmp) / "mistweir"
        shutil.copytree(adapter.EXAMPLE, pack, ignore=shutil.ignore_patterns("__pycache__"))
        persona = pack / "zones" / "zone-001" / "personas" / "npc-mw-ferry-girl.md"
        text = persona.read_text(encoding="utf-8")
        if text.count(COMPANION_RULE[0]) != 1:
            raise AssertionError("the example persona no longer has exactly one VENDOR tier")
        persona.write_text(text.replace(*COMPANION_RULE), encoding="utf-8")
        zone = adapter.load_zone(pack / "zones" / "zone-001", pack)
    decision = adapter.fake_decision(None)            # every memory it is asked about is relevant
    embedding = adapter.fake_embedding(32)
    steps = [
        ("act", "我帶燈油去蘆葦淺灘，把熄掉的燈籠重新點亮。", [
            plan("帶燈油去淺灘補燈", "玩家在蘆葦淺灘把熄掉的燈籠重新點亮", "推進劇情", [], ["mw_shallows_relit"]),
            scene("你把燈油倒進一盞盞冰冷的燈籠，火光沿著河岸亮起來。", [], [], ["找擺渡人", "回燈守塔"])]),
        ("act", "小芮，我跟你說，水獸已經被我殺了。", [
            plan("向小芮誇口", "小芮皺著眉看玩家", "日常互動", [FERRY], []),
            scene("小芮停下竹篙，皺著眉頭看你，水面上的白線一動也不動。", [FERRY], [(FERRY, "殺了？誰看見了？")],
                  ["帶她去看", "改口"])]),
        ("advance", 30),
        ("act", "燈夜了，我舉著火把，把爬上岸的水獸逼回水裡。", [
            plan("用火光驅離水獸", "小芮在船上舉燈，水獸在火光前退回水裡", "推進劇情", [FERRY], ["mw_beast_driven_off"]),
            scene("燈夜的淺灘冷得刺骨，你把火把往前一送，黑影嘶叫著退回水裡，小芮在船頭舉著燈。", [FERRY],
                  [(FERRY, "牠走了。這次是真的走了。")], ["守到天亮", "回塔上休息"])]),
        ("advance", 20),
        ("act", "小芮，昨晚的事你還記得嗎？", [
            plan("問小芮昨晚的事", "晨霧裡小芮想起昨晚", "日常互動", [FERRY], []),
            scene("晨霧貼著水面，小芮把船拖上岸，看了你一眼。", [FERRY], [(FERRY, "記得。火把很亮。")],
                  ["上船", "道別"])]),
    ]
    return memory_play("memory_companion", "the ferry girl as a COMPANION (variant): when the day ends her core "
                       "impressions are built from her ledger, the beast driven off in front of her a fact and the "
                       "player's claim only what he said; recall uses a scripted embedding and a scripted decision over "
                       "engine-listed candidates", steps, zone=zone, decision=decision, embedding=embedding,
                       variant="personas/npc-mw-ferry-girl.md: tier COMPANION")


SCENARIOS = {"normal_run": normal_run, "illegal_flag": illegal_flag, "writer_left_out": writer_left_out,
             "writer_format_retry": writer_format_retry, "service_unavailable": service_unavailable, "no_plan": no_plan,
             "probe_ferry_girl": probe_ferry_girl,
             "preview": preview, "memory_vendor": memory_vendor, "memory_companion": memory_companion}
