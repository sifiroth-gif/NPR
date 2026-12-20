import hashlib
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from rpg_engine import hot, narrative, nextpack, overlay, preflight


START = "0023-04-04T18:58:23"
END = "0023-04-04T19:02:23"
BASIS = "a" * 40
ANCHOR = "s35.text.094"
FOLLOWING = "s35.text.095"
ROOT = Path(__file__).resolve().parents[1]


def binding():
    return {"schema": narrative.SCHEMA, "id": "test", "after": ANCHOR,
            "source": {"repo": "owner/private", "ref": "b" * 40, "blob": BASIS,
                       "path": "test.GM_ONLY.json", "digest": "c" * 64}}


def turn():
    gm = "Фонарь унёс лодочник."
    return {"schema": hot.TURN_SCHEMA, "id": FOLLOWING, "at": END, "place": "Берег",
            "player": "Ускорь время.", "gm": gm, "review": {"predecessor": ANCHOR},
            "d": {"scene": {"present": ["shiki"]}},
            "narrative": {"basis": BASIS, "prose": hashlib.sha256(gm.encode()).hexdigest(),
                          "marks": [{"id": "e01", "at": END}], "seen": ["c01"],
                          "skip": True, "closed": False}}


class NarrativeFoldTest(unittest.TestCase):
    def test_require_approved_text_before_apply_and_project_receipts(self):
        state = {"session": 35, "cursor": {"id": ANCHOR, "seq": 94, "at": START}, "cast": {}}
        entry = binding()
        raw = turn()
        without_receipt = {key: value for key, value in raw.items() if key != "narrative"}
        with self.assertRaisesRegex(ValueError, "без квитанции"):
            hot.apply_turn(state, without_receipt, narrative_entry=entry)
        self.assertEqual(state["cursor"]["id"], ANCHOR)
        with self.assertRaisesRegex(hot.TurnError, "после редактуры"):
            hot.apply_turn(state, dict(raw, gm=raw["gm"] + "!"), narrative_entry=entry)
        self.assertEqual(state["cursor"]["id"], ANCHOR)

        packet = {"cursor": ANCHOR, "next_id": FOLLOWING, "lag": {"at": START}}
        nextpack.attach_narrative(packet, narrative.context(entry, None, ANCHOR))
        self.assertIn("Глава проверяет срок", packet["preflight"])
        self.assertTrue(preflight.inspect(packet, raw)["mechanical_ok"])
        self.assertFalse(preflight.inspect(packet, without_receipt)["mechanical_ok"])
        projected = overlay.project(packet, [{"turn": raw, "sha": "b" * 40}])
        self.assertTrue(hot.apply_turn(state, raw, narrative_entry=entry))
        self.assertEqual(state["narrative"], projected["narrative"]["progress"])
        self.assertEqual(state["narrative"]["marks"], {"e01": END})

    def test_amendment_rolls_back_progress_without_double_counting(self):
        state = {"session": 35, "cursor": {"id": ANCHOR, "seq": 94, "at": START}, "cast": {}}
        raw = turn()
        entry = binding()
        hot.apply_turn(state, raw, narrative_entry=entry)
        last = dict(raw, amend=True, narrative=dict(raw["narrative"], closed=True, seen=[]))
        self.assertTrue(hot.apply_turn(state, last, narrative_entry=entry))
        self.assertIsNone(narrative.context(entry, state["narrative"], FOLLOWING))
        self.assertEqual(state["narrative"]["skips"], 1)
        self.assertEqual(state["narrative"]["seen"], [])
        self.assertFalse(hot.apply_turn(state, raw, narrative_entry=entry))


@unittest.skipUnless(shutil.which("node"), "Node is needed for the code-mode runner")
class NarrativeExecutionTest(unittest.TestCase):
    def test_world_and_editor_run_before_the_player_gate(self):
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const code = path => fs.readFileSync(path, 'utf8');
const runtime = eval(code('rpg_engine/narrative.js'))();
const gate = eval(code('rpg_engine/player_gate.js'));
const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
const {start, end, packet, template} = spec;
const event = (id, at, needs, blocks, terminal, clues = []) =>
  ({id, at, actor:'ferryman', change:'Закрытая причина', needs, blocks, terminal, clues});
const plan = {schema:'npr-narrative-plan/1', id:'test', after:packet.cursor, start,
  truth:'Текст скрытой истины', sources:{anchor:'Источник'},
  actors:{ferryman:{beliefs:{weather:'ждёт ветра'}, changes:[{after:'e01', patch:{beliefs:{boat:'отдал'}}}]}},
  signals:{s01:{owner:'player', criterion:'Сеть на месте', needs:['e01'], blocks:['e03']}},
  events:[event('e01',start,[],[],false,[{id:'c01',channel:'witness',access:'У воды',content:'Фонарь отдан'}]),
    event('e02',end,['e01','s01'],[],true), event('e03',end,['e01'],['s01'],true)]};
const content = JSON.stringify(plan);
const source = packet.narrative.source;
source.digest = runtime.digest(content);
const opened = runtime.open(packet.narrative, {content, sha:source.blob});
const skip = {...template, player:'Дальше.'};
const world = runtime.run(opened, packet, skip);
assert.deepEqual(world.marks.map(mark => mark.id), ['e01','e03']);
assert.equal(world.closed, true);
assert.equal(runtime.perspective(opened, 'ferryman', {}).beliefs.boat, undefined);
assert.equal(runtime.perspective(opened, 'ferryman', world.history).beliefs.boat, 'отдал');
assert.equal(runtime.perspective(opened, 'ferryman', world.history).beliefs.weather, 'ждёт ветра');
const intervention = {id:'s01', at:start, mode:'certain', basis:'Сеть на штатных стойках'};
assert.deepEqual(runtime.run(opened, packet, {...template, player:'Ставлю сеть.'}, [intervention])
  .marks.map(mark => mark.id), ['e01','s01','e02']);
assert.throws(() => runtime.run(opened, packet, {...template, player:'Ставлю сеть.'},
  [{...intervention, at:end}]), /завершённой/);
assert.throws(() => runtime.run(opened, packet, skip, [intervention]), /перемотка/);
assert.throws(() => runtime.open(packet.narrative, {content:content+' ', sha:source.blob}), /версия/);
// A possible fork, an actual fork and a clue are three distinct things.
const choice = {...template, player:'Ставлю сеть.'};
const prior = JSON.stringify(packet);
const forecast = runtime.explore(opened, packet, {...choice,at:start}, [intervention]);
assert.deepEqual(forecast.frontier,[{id:'e02',enabled:true},{id:'e03',enabled:false}]);
assert.deepEqual(forecast.occurredOnlyWith, []);
assert.deepEqual(forecast.routes, [{event:'e01',id:'c01',channel:'witness'}]);
assert.deepEqual(runtime.explore(opened,packet,skip).occurredOnlyWith, []);
const changed = runtime.explore(opened, packet, choice, [intervention]);
assert.deepEqual(changed.occurredOnlyWith, ['e02']);
assert.deepEqual(changed.occurredOnlyWithout, ['e03']);
assert.deepEqual(changed.frontier, []);
assert.equal(JSON.stringify(packet),prior);
assert.ok(!JSON.stringify(changed).includes('Фонарь'));
assert.throws(() => runtime.explore(opened,packet,choice,[{...intervention,at:end}]),/завершённой/);
const decision = {result:'Лодочник унёс фонарь.', cause:'Уходит сам.', change:'Пристань осталась без огня.',
  acts:['Лодочник забирает свой фонарь.'], disclosures:[{id:'c01',channel:'witness',access:'Шики рядом'}]};
const locked = runtime.lock(opened, packet, skip, decision);
assert.ok(!JSON.stringify(locked.writer).includes(plan.truth));
assert.deepEqual(runtime.lock(opened,packet,choice,{...decision,interventions:[intervention]}).dramaturgy, changed);
assert.ok(!('dramaturgy' in locked.writer));
assert.ok(!locked.seed.includes('dramaturgy'));
const earlier = {...skip,at:start};
const once = runtime.lock(opened,packet,earlier,decision);
const observed = runtime.submit(once,{gm:"Виден фонарь.",evidence:{c01:"фонарь"}},null,gate);
const following = runtime.project({...packet,story:{as_of:packet.cursor}},[{turn:observed,sha:"a".repeat(40)}]);
assert.ok(!following.story);
const after = {...choice,id:following.next_id,review:{predecessor:following.cursor}};
assert.deepEqual(runtime.explore(opened,following,after).routes, []);
assert.throws(() => runtime.lock(opened, packet, skip, {...decision, disclosures:[{id:'c01',channel:'document',access:'Бумага'}]}), /канала раскрытия/);
const gm = 'Фонарь унёс лодочник.';
const draft = {gm,evidence:{c01:gm}};
const criterion = {ok:true,reason:'Лодочник распоряжается своей вещью.',quote:gm};
const report = {text_sha256:runtime.digest(gm),agency:criterion,causality:criterion,perspective:criterion,prose:criterion};
assert.throws(() => runtime.submit(locked, draft, report, () => ({ok:false,errors:['пропуск']})), /пропуск/);
const final = runtime.submit(locked, draft, report, gate);
const lagged = runtime.project(packet, [{turn:final,sha:'a'.repeat(40)}]);
assert.equal(lagged.cursor, final.id);
assert.equal(lagged.narrative, undefined);
assert.equal(runtime.pace('Дальше.', 0, 's44.text.027').skip, true);
assert.equal(runtime.pace('Дальше.', 0, 's46.text.011').skip, false);
assert.equal(runtime.pace('Перемотай до утра.', 0, 's46.text.011').skip, true);
assert.equal(runtime.pace('Дальше до события не обязательно сюжетного', 0, 's47.text.010').skip, true);
assert.equal(runtime.pace('Дальше по игре до события. Ничего же не происходит как такового', 0, 's47.text.012').skip, true);
assert.equal(runtime.pace('Дальше до события мы не успеем.', 0, 's47.text.010').skip, false);

const modern = JSON.parse(JSON.stringify(packet));
modern.cursor = modern.lag.recorded_turn = 's46.text.010';
modern.next_id = 's46.text.011';
const modernPlan = {...plan, after: modern.cursor, events: plan.events.map(row =>
  row.terminal ? {...row, at:'0023-04-04T20:00:00'} : row)};
const modernContent = JSON.stringify(modernPlan);
modern.narrative.source.digest = runtime.digest(modernContent);
modern.narrative.after = modern.cursor;
const modernOpened = runtime.open(modern.narrative, {content:modernContent, sha:source.blob});
const window = {id:modern.next_id, perception:'Он увидел взмах.', position:'На пристани.',
  window:'Шики успевает отступить.', attacks:[{key:'a',by:'ferryman',skill:'weapons',
    threat:'Весло летит к плечу.',risk:'Ушиб.'}]};
const begun = {...skip, id:modern.next_id, review:{predecessor:modern.cursor},
  d:{...skip.d, fight:{reaction:{open:window}}}};
const lockedBegun = runtime.lock(modernOpened, modern, begun, decision);
const begunTurn = runtime.submit(lockedBegun, draft, null, gate);
const notes = {id:'s46.text.012',at:end,kind:'ooc',review:{predecessor:begunTurn.id}};
const awaiting = runtime.project(modern, [{turn:begunTurn,sha:'1'.repeat(40)},
  {turn:notes,sha:'2'.repeat(40)}]);
assert.deepEqual(awaiting.reaction_window, window);
const answer = {...begun,id:awaiting.next_id,review:{predecessor:awaiting.cursor},d:skip.d};
const answerDecision = {...decision, disclosures:[]};
assert.throws(() => runtime.submit(runtime.lock(modernOpened, awaiting, answer, answerDecision),
  {gm}, null, gate), /сохранённое окно/);
const resolved = {...answer,d:{...answer.d,fight:{reaction:{resolve:{
  id:window.id, mode:'response', action:'Отступает.',
  cancelled:[{attack:'a',reason:'Весло выпало.',evidence:'Весло выпало.'}]
}}}}};
const resolvedTurn = runtime.submit(runtime.lock(modernOpened, awaiting, resolved, answerDecision),
  {gm:'Весло выпало.'}, null, gate);
assert.equal(runtime.project(awaiting, [{turn:resolvedTurn,sha:'3'.repeat(40)}]).reaction_window, undefined);
console.log(JSON.stringify(final));
"""
        draft = turn()
        packet = {"cursor": ANCHOR, "next_id": FOLLOWING, "lag": {"at": START, "recorded_turn": ANCHOR},
                  "narrative": narrative.context(binding(), None, ANCHOR)}
        template = {key: value for key, value in draft.items() if key not in {"gm", "narrative"}}
        run = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True,
                             input=json.dumps({"start": START, "end": END, "packet": packet, "template": template}))
        self.assertEqual(run.returncode, 0, run.stderr)
        narrative.validate(json.loads(run.stdout))
