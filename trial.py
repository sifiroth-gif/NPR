"""Noncanonical run. All Git writes are confined to newly leased per-job disposable refs.
The only published measurements are scalar timings. Neither keys nor prompts are printed.
"""
import json, os, re, sys, tempfile, time, copy, traceback
from datetime import datetime, timedelta
from pathlib import Path
from rpg_engine import chat_bridge as b, scene_host as git, hot, fight, scheduler, overlay, reactions
from rpg_engine.agent_api import Models, dumps, sha_text
from rpg_engine.turn_agents import NeedsArbitration
CASES = {
    "routine_a": ("Рику, а что ты собираешься проверить первым?", "Рику отвечает на вопрос; семейный разговор продолжается."),
    "routine_b": ("#киваю, кладу ладонь на стол# Хорошо, Рику.", "Шики кивает, кладёт ладонь на стол, говорит сыну."),
    "long": ("#подвигаю к себе тетрадь, смотрю на схему, показываю пальцем на мачту# Рику, сначала надо выяснить, как она ведёт себя на воде при той оснастке, которая уже есть. Я не хочу, чтобы ты менял сразу всё, потому что потом будет трудно понять, какой именно элемент повлиял на результат. Записывай условия каждого испытания: силу ветра, направление, размер паруса, массу балласта, как она идёт по прямой и что происходит на повороте. Не бойся, если опыт окажется неудачным, это тоже результат, и он может оказаться полезнее удачного. #возвращаю тетрадь Рику, поворачиваюсь к Юи# А тебе что кажется самым интересным в его затее?", "Шики выполняет заявленные действия и произносит обе реплики, дети могут отвечать самостоятельно."),
    "ensemble": ("#смотрю по очереди на Карин, Юи и Рику# Как вы хотите провести завтра день после гонки? У каждого наверняка есть свои планы.", "Семейный разговор с тремя самостоятельными участниками, не требуется общее согласие."),
    "emotion": ("#на несколько секунд закрываю глаза, опираюсь спиной на стул# Карин, я сегодня так устал, что даже дома трудно переключиться. Посиди со мной немного.", "Шики остаётся сидеть, выражает усталость и просит Карин побыть рядом. Ответ Карин свободен."),
    "recall": ("Рику, вспомни всю историю твоей парусной модели: когда мы впервые делали крепление, что потом происходило с парусом и балластом?", "Рику отвечает только в пределах достоверного прошлого; писатель может обращаться к первоисточникам."),
    "combat_open": ("#отступаю на шаг, слежу за движением противника#", "В условном тренировочном поединке противник начинает сближение; открыто окно реакции, попадания нет."),
    "combat_roll": ("#пытаюсь уклониться от противника и выйти из его зоны досягаемости#", "Условное тренировочное столкновение; механический исход определяется штатным броском."),
    "event": ("Юи а у тебя когда экзамен?", "Шики задаёт Юи вопрос о её экзамене, дочь отвечает отцу. Внешнего препятствия нет."),
    "conflict": ("#вспоминаю разговор с Итачи о жилье# Я тогда отказался от должности или он так решил?", "Шики вспоминает набережную. Итачи ошибочно счёл его сомнения отказом. Никакого отказа в действительности не было. У семьи нет доступа к разговору, лишь вопрос произнесён вслух. Шики не продолжает говорить за пределами вопроса."),
    "interrupt": ("Рику, подай мне тетрадь. Там нужно переписать расчёты. #встаю#", "Звонок обрывает слова отца, он ещё сидит."),
    "reaction": ("#срываюсь с линии удара, прикрывая голову предплечьем#", "Ответ на уже открытое окно, исход строго по броску."),
    "medical": ("#проверяю чувствительность кисти, состояние сосудов и сухожилий, восстанавливаю повреждённый сосуд медицинской чакрой и снова проверяю кровоснабжение#", "Шики молча осматривает правое предплечье и кисть взрослого пациента. Во время заживления стенки сосуда кровотечение остановилось. Кровопотеря и слабость кисти сохраняются. Игрок не поручал озвучивать Шики. Остановка после повторной проверки кровоснабжения."),
    "resume": ("#подвигаю к Рику карандаш# Продолжай.", "Шики передаёт Рику карандаш и произносит заявленные слова.")
}
FOE="trial_partner"
CARD={"name":"Спарринг-партнёр","rank":"jonin","status":"active","morale":"steady"}
def opening(ident):
    return {"id":ident,"perception":"Видно, как пошло вперёд правое плечо.","position":"Оба на расстоянии шага на площадке.",
            "window":"Есть время сместиться с линии удара.",
            "attacks":[{"key":"a","by":FOE,"skill":"taijutsu","threat":"Партнёр бьёт правой в голову.","risk":"потеря позиции"}]}

def fixtures(name,state):
    # In-memory copies on the runner only. No pending edits in the Git index.
    p=state/"recovery"
    nxt,h,s=[b._read(p/x) for x in ("NEXT.json","HOT.json","GM_ONLY.json")]
    if name=="medical":
        h.setdefault("injuries",{})["patient"]=[{"where":"предплечье","severity":"тяжёлая","bleed":True,
                                             "lost":"слабость кисти","turn":nxt["cursor"]}]
        h.setdefault("body",{})["patient"]={"loss":1,"stage":"слабость","at":nxt["lag"]["at"]}
    if name=="interrupt":
        s.setdefault("offscreen",{}).setdefault("clocks",{})["bell"]={"due":"0028-09-16T19:29:58","what":"Звонок у двери","interrupt":True}
    if name=="reaction":
        old=nxt["cursor"]
        duel={"start":{"id":"trial_duel"},"foes":{FOE:CARD},"reaction":{"open":opening(old)}}
        now=nxt["lag"]["at"]
        temp={"cursor":{"id":old,"at":now},"shiki":h["shiki"]}
        t={"id":old,"at":now,"place":"Тренировочная площадка","d":{"fight":duel}}
        fight.apply(temp,t['d'],t,nxt["dice"])
        s["fight"]=temp["_fight"]
        nxt["reaction_window"]=s["fight"]["active"]["reaction_window"]
    if name in ("reaction","medical","interrupt"):
        for x,v in zip(("NEXT.json","HOT.json","GM_ONLY.json"),(nxt,h,s)):
            b._write(p/x,v)
    return nxt

def adjudicate(name,player,outcome,nxt,world,end):
    scene=world["scene"]
    ans={"at":end,"place":nxt["place"],"d":{"scene":{"present":scene["present"],"positions":scene["positions"]}},
         "visible":{"setting":nxt["place"],"outcome":outcome,"author_context":"Состояние и пределы действия по наблюдаемому результату."}}
    d,v=ans["d"],ans["visible"]
    if name=="conflict":
        v["history"]=["s47.text.025","s47.text.026"]
    if name=="event":
        v["history"]=["s44.text.010","s44.text.012","s44.text.020"]
    if name=="interrupt":
        card=next(x for x in scheduler.world_cards(world,nxt["lag"]["at"],end) if x["kind"]=="clock")
        ans["at"]=card["at"]
        d["clocks"]={"bell":{"done":"В дверь позвонили."}}
        ans["interruption"]={"source":card["source"],"at":card["at"],"visible":"Звонок в дверь перекрывает речь.",
                             "units":[{"outcome":"interrupted","performed":"Рику, подай мне"},
                                      {"outcome":"deferred","performed":""}]}
    if name=="medical":
        ans["place"]=v["setting"]="Полевой госпиталь, отдельная учебная ситуация"
        d["scene"]={"present":["patient"],"positions":"Взрослый раненый на столе, Шики у его правой руки."}
        d["heal"]=[{"who":"patient","where":"предплечье","stop":True,"residual":{"lost":"слабость кисти"}}]
        d["chakra"]={"spend":[{"what":"Медицинская чакра","rank":"B"}]}
    if name in ("combat_open","combat_roll","reaction"):
        ans["place"]=v["setting"]="Учебная дуэль на открытой тренировочной площадке"
        d["scene"]={"present":[FOE],"positions":"Шики и спарринг-партнёр в шаге друг от друга."}
        d["cast"]={FOE:{"name":CARD["name"],"state":"Обменивается с Шики учебными ударами."}}
        f=d["fight"]={} if name=="reaction" else {"start":{"id":"trial_duel"},"foes":{FOE:CARD}}
        if name=="combat_open":
            f["reaction"]={"open":opening(nxt["next_id"])}
        else:
            roll={"what":"Выход с линии атаки","risk":"потеря позиции","skill":"taijutsu","axes":{"C":0,"D":0,"E":0}}
            frame=copy.deepcopy(world)
            if name=="reaction":
                f["reaction"]={"resolve":{"id":nxt["cursor"],"mode":"response","action":player}}
                roll.update(reaction_id=nxt["cursor"],attack="a",by=FOE,vs="shiki",vs_skill="reaction")
            else:
                frame.setdefault("_fight",{})["active"]={"foes":{FOE:CARD}}
                roll.update(by="shiki",vs=FOE)
            roll["band"]=fight.resolve(frame,roll)["band"]
            roll["value"]=nxt["dice"][0]
            roll["cat"]=fight.from_band(roll["band"],roll["value"])
            f["rolls"]=[roll]
            v["outcome"]="Атакующий — "+("партнёр" if name=="reaction" else "Шики при выходе из зоны досягаемости")+". Категория "+str(roll["cat"])+" по шкале от 1 (провал) до 7 (полный успех), травм нет."
    return ans

def check(name,accepted,state):
    assert accepted["player"]==CASES[name][0]
    hot.validate_turn(accepted)
    if name=="interrupt":
        assert accepted["review"]["agency"]["units"]==["interrupted","deferred"]
        assert accepted["at"].endswith("19:29:58")
    if name=="event" or name=="medical":
        from rpg_engine import narrative
        world=hot._read_state(state)[0]
        hot._recall_cast(state,world,accepted)
        assert hot.apply_turn(world,copy.deepcopy(accepted),narrative_entry=narrative.load(state))
        if name=="event":
            assert len([r for r in world["_will"]["happened"] if r["turn"]==accepted["id"] and r["plan"]=="s47_river_witnesses" and r["status"]=="fulfilled"])==1
            assert not accepted["d"].get("news_delivered")
        else:
            assert not world["injuries"]["patient"][0]["bleed"] and world["body"]["patient"]["loss"]==1
    if name=="combat_open":
        assert reactions.transition(None,accepted)["attacks"] and not accepted["d"]["fight"].get("wounds")
    if name=="reaction":
        assert reactions.transition(b._read(state/"recovery/NEXT.json")["reaction_window"],accepted) is None
    if name in ("reaction","combat_roll"):
        assert accepted["d"]["fight"]["rolls"][0]["value"]==b._read(state/"recovery/NEXT.json")["dice"][0]

def main():
    name,phase=sys.argv[1:3]
    assert name in CASES and phase in ("prepare","finish","play")
    state,chat=Path("_state").resolve(),Path("_chat").resolve()
    run=os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"]
    assert re.fullmatch(r"[0-9]+-[0-9]+",run)
    assert os.environ["GITHUB_REF"]=="refs/heads/experiment/npr-cycle-20261217"
    assert os.environ["GITHUB_REPOSITORY"]=="sifiroth-gif/NPR"
    head=git.git(state,"rev-parse","HEAD").decode().strip()
    assert head in ("e019583d180bed05fa8f8d932a80decb03465aed","c7d03801eef81da9c23ab0e725f3491dcad99f1c")
    ref="refs/heads/npr-isolated-"+run+"-"+name
    # Even on an exception or a wrong default, Git refuses any update to a different ref.
    hook=state/".git/hooks/pre-push"
    hook.write_text('#!/bin/sh\nwhile read a b c d; do [ "$c" = "'+ref+'" ] || exit 1; done\n')
    hook.chmod(0o700)
    for k,v in (("user.name","NPR isolated"),("user.email","trial@example.invalid")):
        git.git(state,"config",k,v)
    player,outcome=CASES[name]
    start=time.monotonic()
    report={"case":name,"phase":phase,"started":time.time(),"stages":[]}
    def timed(label,fn):
        t=time.monotonic()
        try: return fn()
        finally: report[label]=round(time.monotonic()-t,3)
    def emit(row):
        report["stages"].append({k:v for k,v in row.items() if k in ("stage","seconds","role","semantic","prompt_tokens","completion_tokens","prompt_cache_hit_tokens","packed_bytes","sources","model","supported","unverified")})
    def push(commit,old):
        git.git(state,"push","--force-with-lease="+ref+":"+old,"origin",commit+":"+ref)
    def publish(parent,filename,record,old):
        oid=git.git(state,"hash-object","-w","--stdin",data=(dumps(record)+"\n").encode()).decode().strip()
        git.git(state,"update-index","--add","--cacheinfo","100644",oid,filename)
        tree=git.git(state,"write-tree").decode().strip()
        assert git.git(state,"diff","--name-only",parent,tree).decode().splitlines()==[filename]
        c=git.git(state,"commit-tree",tree,"-p",parent,"-m","Disposable NPR trial").decode().strip()
        push(c,old)
        return c
    owned=None
    try:
        # Only the test branch is reachable for writes. The ordinary chat worker and live fold are never dispatched.
        nxt=fixtures(name,state)
        basis=overlay.blob_sha(git._turn(state,head))
        assert basis==nxt["turn_file"]
        end=(datetime.fromisoformat(nxt["lag"]["at"])+timedelta(seconds={"event":20,"long":68,"medical":42,"reaction":2,"interrupt":16}.get(name,9))).isoformat()
        _,key=b._server_key()
        seal=b._derive(key,"isolated "+run+name)
        pins=b._decrypt(key,b._read(chat/b.PINS)["sealed"],"chapter cache")
        models=Models(emit)
        from rpg_engine.turn_agents import Turn
        errors=[]
        original_finish=Turn.finish
        def diagnostic(self,gm,projection=None):
            try:
                return original_finish(self,gm,projection=projection)
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError) as err:
                shape={k:list(v.keys())[:8] if isinstance(v,dict) else type(v).__name__ for k,v in (projection.get("delta") or {}).items()}
                errors.append([str(err)[:200], shape, [(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(err.__traceback__)[-4:]]])
                raise
        Turn.finish=diagnostic
        folder=Path(tempfile.mkdtemp())
        if phase=="prepare":
            packet=timed("prepare",lambda:b.execute("prepare",{"player":player,"until":end,"pins":pins,"recall":"keeper" if name=="conflict" else "local"},state,folder,seal,live=False,emit=emit,models=models))
            report["keeper_facts"]=len(packet["packet"]["memory"])
            public={"capsule":packet["capsule"],"sealed":b._encrypt(seal,packet["packet"],"packet")}
            report["packet_bytes"]=len(dumps(public))
            owned=timed("publication",lambda:publish(head,"TRIAL.json",public,""))
            report["ready"]=time.time()
            report["status"]="prepared"
            return
        if phase=="finish":
            owned=timed("fetch_preparation",lambda:git._fetch(state,ref))
            assert git.git(state,"rev-parse",owned+"^").decode().strip()==head
            rec=json.loads(git.git(state,"show",owned+":TRIAL.json"))
            packet=b._decrypt(seal,rec["sealed"],"packet")
            assert packet["cursor"]==nxt["cursor"]
            world=hot._read_state(state)[0]
            choice=timed("arbitration",lambda:adjudicate(name,player,outcome,nxt,world,end))
            ans=timed("finish",lambda:b.execute("finish",{"capsule":rec["capsule"],"arbitration":choice},state,folder,seal,live=False,emit=emit,models=models))
            git.git(state,"update-index","--add","--cacheinfo","100644",git.git(state,"rev-parse",owned+":TRIAL.json").decode().strip(),"TRIAL.json")
        else:
            timed("fixture_ref",lambda:push(head,""))
            owned=head
            context="В s44.text.010 Юи хотела сдать ближайший выпускной экзамен вместе со всеми, без отца в комиссии. В s44.text.012 Шики обещал прийти на вручение протектора, если она сдаст. Раньше Юи не называла ему дату. Сейчас Шики впервые спрашивает, когда экзамен. Никаких новых слов отца после этого вопроса." if name=="event" else ""
            body={"player":player,"at":end,"outcome":outcome,"context":context,"basis":basis}
            if name=="resume":
                from unittest.mock import patch
                with patch.object(b,"_save_live",side_effect=git.Conflict("injected")):
                    try:
                        b.execute_dialogue(body,state,folder,pins,emit,models,live=True)
                        raise AssertionError
                    except b.PublicationDraft as exc:
                        checkpoint=b._encrypt(seal,{"capsule":exc.capsule,"accepted":exc.accepted},"test recovery")
                        original=exc.gm
                count=dict(models.calls)
                def recovered(s,p,c,a,m,e):return {"status":"verified","accepted":a}
                with patch.object(b,"_save_live",side_effect=recovered):
                    ans=timed("resume",lambda:b._resume_publication(state,folder,b._decrypt(seal,checkpoint,"test recovery"),models,emit))
                assert original==ans["accepted"]["gm"] and count==models.calls
            else:
                ans=timed("play",lambda:b.execute_dialogue(body,state,folder,pins,emit,models,live=False))
        assert ans["status"]=="verified"
        accepted=ans["accepted"]
        check(name,accepted,state)
        report["pending"]=bool(accepted.get("review",{}).get("memory_pending"))
        # Same exact predecessor/lease/publish primitive. Only test ciphertext goes into Git.
        masked={"id":accepted["id"],"review":{"predecessor":nxt["cursor"]},"gm":b._encrypt(seal,accepted,"test turn")}
        reply=timed("cas",lambda:git.publish(state,owned,basis,masked,ref=ref))
        owned=git.git(state,"rev-parse","--verify","refs/remotes/origin/"+ref.split("/")[-1]).decode().strip()
        assert b._decrypt(seal,reply["gm"],"test turn")==accepted
        view={"id":reply["id"],"content_sha":reply["content_sha"],"gm":b._encrypt(seal,{"gm":accepted["gm"]},"scene")}
        owned=timed("publication",lambda:publish(owned,"TRIAL_RESULT.json",view,owned))
        report["published"]=time.time()
        def verify():
            assert git._fetch(state,ref)==owned
            read=json.loads(git.git(state,"show",owned+":TRIAL_RESULT.json"))
            assert b._decrypt(seal,read["gm"],"scene")["gm"]==accepted["gm"]
            assert overlay.blob_sha(git._turn(state,owned))==read["content_sha"]
        timed("readback",verify)
        report["ready"]=time.time()
        report["status"]="verified"
        # Solely for qualitative reading by the tester. No state, prompts, model metadata or credentials.
        pk=b.X25519PrivateKey.generate()
        box=b._shared(pk,"tSPVsvGoudaDEqjNBAyBTCmtKS7ORF8SUGzVx4CGbCM=")
        print("TEST_READING",b._b64(pk.public_key().public_bytes_raw()),b._encrypt(box,{"gm":json.dumps(errors,ensure_ascii=False)+"\n"+accepted["gm"]},"reading"))
    except BaseException as e:
        report.update(status="failed",error=type(e).__name__,trace=[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(e.__traceback__)[-7:]])
        if isinstance(e,b.ProviderUnavailable):
            report["role"]=e.role
            report["provider_reason"]=next((x for x in ("incomplete structured","unexpected structured","malformed structured","finish","transport","missing") if e.reason.startswith(x)),"other")
            if re.fullmatch(r"http [0-9]+",e.reason):report["http"]=e.reason
        raise SystemExit(1) from None
    finally:
        report["elapsed"]=round(time.monotonic()-start,3)
        print("CYCLE_DATA",json.dumps(report),flush=True)
        if owned and not (phase=="prepare" and report.get("status")=="prepared"):
            push("",owned)
if __name__=="__main__":
    main()

# Independent repeat on the same fixtures, provider and code revision.
