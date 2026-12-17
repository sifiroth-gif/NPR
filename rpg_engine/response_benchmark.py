"""Read-only provider rehearsal on a pinned campaign + local-only Git CAS.

No model output or private context is logged. Never uses the playing branch
as a push destination. User-visible chat latency is not measured here.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import tempfile
from pathlib import Path
from time import monotonic
from datetime import datetime, timedelta

from . import chat_bridge as bridge, scene_host as gitio, overlay, hot, fight, scheduler
from .agent_api import Models, ProviderUnavailable, PeerQuestion
from .turn_agents import NeedsArbitration, DraftAvailable
from .player_gate import units

CASES = {
    "routine_a": ("Рику, а что ты собираешься проверить первым?", "Рику отвечает на вопрос; семейный разговор продолжается."),
    "routine_b": ("#киваю, кладу ладонь на стол# Хорошо, Рику.", "Шики кивает, кладёт ладонь на стол, говорит сыну."),
    "long": ("#подвигаю к себе тетрадь, смотрю на схему, показываю пальцем на мачту# Рику, сначала надо выяснить, как она ведёт себя на воде при той оснастке, которая уже есть. Я не хочу, чтобы ты менял сразу всё, потому что потом будет трудно понять, какой именно элемент повлиял на результат. Записывай условия каждого испытания: силу ветра, направление, размер паруса, массу балласта, как она идёт по прямой и что происходит на повороте. Не бойся, если опыт окажется неудачным, это тоже результат, и он может оказаться полезнее удачного. #возвращаю тетрадь Рику, поворачиваюсь к Юи# А тебе что кажется самым интересным в его затее?", "Шики выполняет заявленные действия и произносит обе реплики, дети могут отвечать самостоятельно."),
    "ensemble": ("#смотрю по очереди на Карин, Юи и Рику# Как вы хотите провести завтра день после гонки? У каждого наверняка есть свои планы.", "Семейный разговор с тремя самостоятельными участниками, не требуется общее согласие."),
    "emotion": ("#на несколько секунд закрываю глаза, опираюсь спиной на стул# Карин, я сегодня так устал, что даже дома трудно переключиться. Посиди со мной немного.", "Шики остаётся сидеть, выражает усталость и просит Карин побыть рядом. Ответ Карин свободен."),
    "recall": ("Рику, вспомни всю историю твоей парусной модели: когда мы впервые делали крепление, что потом происходило с парусом и балластом?", "Рику отвечает только в пределах достоверного прошлого; писатель может обращаться к первоисточникам."),
    "combat_open": ("#отступаю на шаг, слежу за движением противника#", "В условном тренировочном поединке противник начинает сближение; открыто окно реакции, попадания нет."),
    "combat_roll": ("#пытаюсь уклониться от противника и выйти из его зоны досягаемости#", "Условное тренировочное столкновение; механический исход определяется штатным броском."),
    "event": ("#остаюсь за столом, слушаю Рику# Расскажи, как ты собираешься считать балласт.", "Семейный разговор пересекает срок автономного события; арбитраж отдельно определяет границы."),
}
COMPLEX={"combat_open","combat_roll","event"}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--case",choices=CASES,required=True)
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--chat",type=Path,required=True)
    args=parser.parse_args()
    state=args.state.resolve()
    name=args.case
    player,outcome=CASES[name]
    rows=[]
    # Only numeric or fixed categorical telemetry; never print error text,
    # raw model output, requests, chapter data or tokens.
    allowed={"stage","seconds","role","model","attempt","status","prompt_tokens","completion_tokens",
             "total_tokens","prompt_cache_hit_tokens","prompt_cache_miss_tokens","cost_usd_reported",
             "original_bytes","packed_bytes","reference_bytes","sources","semantic","mode"}
    def emit(row):
        item={k:v for k,v in row.items() if k in allowed and isinstance(v,(str,int,float,bool))}
        if "status" in item and item["status"] not in ("ok","error"):
            item["status"]="other"
        rows.append(item)
        print("NPR_BENCH_STAGE "+json.dumps({"case":name,**item}),flush=True)
    result={"schema":"npr-response-benchmark/1","case":name,"input_chars":len(player),
            "units":len(units(player)),"route":"prepare_finish" if name in COMPLEX else "play",
            "model_mode":"real","cas_mode":"local_only","timings":{}}
    def timed(label, fn):
        t=monotonic()
        try:
            return fn()
        finally:
            result["timings"][label]=round(monotonic()-t,3)
    start=monotonic()
    head=gitio.git(state,"rev-parse","HEAD").decode().strip()
    raw=gitio._turn(state,head)
    basis=overlay.blob_sha(raw)
    nxt=json.loads((state/"recovery/NEXT.json").read_text())
    result["cursor"]=nxt["cursor"]
    result["state_commit"]=head
    at=nxt["lag"]["at"]
    # Hold the same game-time boundary on ordinary cases so long-input
    # effects are isolated from the upcoming autonomous event.
    end=(datetime.fromisoformat(at)+timedelta(seconds=5)).isoformat(timespec="seconds")
    result["game_seconds"]=5
    status="error"
    try:
        # Disconnect the disposable worktree from GitHub BEFORE any execution.
        with tempfile.TemporaryDirectory(prefix="npr-latency-") as directory:
            tmp=Path(directory)
            def local_remote():
                bare=tmp/"only-local.git"
                # Shallow/sparse Actions checkouts cannot use clone --shared.
                # A bare object store with an alternate to the already pinned
                # local objects is sufficient for the exact lease experiment.
                bare.mkdir()
                gitio.git(bare,"init","--bare")
                gitdir=Path(gitio.git(state,"rev-parse","--absolute-git-dir").decode().strip())
                (bare/"objects/info/alternates").write_text(str(gitdir/"objects")+"\n")
                if (gitdir/"shallow").is_file():
                    (bare/"shallow").write_bytes((gitdir/"shallow").read_bytes())
                gitio.git(bare,"update-ref",gitio.REF,head)
                gitio.git(state,"remote","set-url","origin",str(bare))
                gitio.git(state,"config","remote.origin.pushurl",str(bare))
                gitio.git(state,"config","user.name","NPR benchmark")
                gitio.git(state,"config","user.email","benchmark@example.invalid")
                assert gitio.git(state,"remote","get-url","--push","origin").decode().strip()==str(bare)
                return bare
            bare=timed("local_fixture_setup",local_remote)
            _,seal=bridge._server_key()
            available=bridge._decrypt(seal,bridge._read(args.chat/bridge.PINS)["sealed"],"chapter cache")
            pins=tmp/"pins"
            pins.mkdir()
            models=Models(emit)
            if name not in COMPLEX:
                reply=timed("engine_play",lambda:bridge.execute_dialogue(
                    {"basis":basis,"player":player,"new_chat":False,"at":end,"outcome":outcome,
                     "context":"Изолированное испытание производительности на неизменном снимке семейной сцены."},
                    state,pins,available,emit,models,live=False))
            else:
                if name=="event":
                    end=(datetime.fromisoformat(at)+timedelta(seconds=30)).isoformat(timespec="seconds")
                    result["game_seconds"]=30
                    try:
                        timed("initial_fast_route",lambda:bridge.execute_dialogue(
                            {"basis":basis,"player":player,"at":end,"outcome":outcome},
                            state,pins,available,emit,models,live=False))
                    except NeedsArbitration:
                        result["event_gate"]="needs_prepare"
                    else:
                        raise ValueError("Expected event gate")
                prepared=timed("prepare",lambda:bridge.execute("prepare",
                    {"player":player,"pins":available,"until":end},state,pins,seal,live=False,emit=emit,models=models))
                if prepared["status"]!="prepared":
                    raise ValueError("No prepared packet")
                packet=prepared["packet"]
                ctx=timed("arbiter_context",lambda:bridge._context(state,pins,available,local_only=True))
                def decision():
                    present=list((ctx.world.get("scene") or {}).get("present") or [])
                    answer={"at":end,"place":nxt["place"],"d":{"scene":{"present":present,
                        "positions":(ctx.world.get("scene") or {}).get("positions") or "Шики у стола"}},
                        "visible":{"setting":nxt["place"],"outcome":outcome,"author_context":
                        "Только условное испытание. Не считать его продолжением канона."}}
                    if name.startswith("combat"):
                        foe="benchmark_opponent"
                        answer["place"]="Условная тренировочная площадка"
                        answer["d"]["scene"]={"present":[foe],"positions":"Шики и спарринг-партнёр на свободной площадке"}
                        answer["d"]["cast"]={foe:{"name":"Спарринг-партнёр","state":"Готов к тренировочному обмену."}}
                        answer["visible"]["setting"]="Условный спарринг на площадке; это отдельный сценарий нагрузки."
                        card={"name":"Спарринг-партнёр","rank":"jonin"}
                        battle={"start":{"id":"benchmark_duel"},"foes":{foe:card}}
                        if name=="combat_open":
                            battle["reaction"]={"open":{"id":nxt["next_id"],
                               "perception":"Партнёр начинает сближение.","position":"Оба на площадке.",
                               "window":"Шики видит движение и может выбрать реакцию.",
                               "attacks":[{"key":"a","by":foe,"skill":"taijutsu","threat":"Начал тренировочное сближение.","risk":"потеря позиции"}]}}
                        else:
                            frame=copy.deepcopy(ctx.world)
                            frame.setdefault("_fight",{})["active"]={"foes":{foe:{**card,"status":"active"}}}
                            roll={"what":"Выход из зоны тренировочного столкновения","by":"shiki","skill":"taijutsu","vs":foe,
                                  "risk":"потеря позиции","axes":{"C":0,"D":0,"E":0}}
                            solved=fight.resolve(frame,roll)
                            if solved is None:
                                raise ValueError("Combat stats unavailable")
                            roll["band"]=solved["band"]
                            roll["value"]=nxt["dice"][0]
                            roll["cat"]=fight.from_band(roll["band"],roll["value"])
                            battle["rolls"]=[roll]
                            answer["visible"]["outcome"]="Штатная категория столкновения: "+str(roll["cat"])+". Не назначай травм сверх подтверждённого исхода."
                            result["combat_category"]=roll["cat"]
                        answer["d"]["fight"]=battle
                    if name=="event":
                        cards=scheduler.world_cards(ctx.world,at,end)
                        # No invented autonomous resolution. Only test the
                        # actual gate and preparation if the event needs GPT.
                        result["event_cards"]=len(cards)
                        return None
                    return answer
                arbitration=timed("fixed_arbitration",decision)
                if arbitration is None:
                    result["status"]="prepared_only"
                    return
                reply=timed("finish",lambda:bridge.execute("finish",
                    {"capsule":prepared["capsule"],"arbitration":arbitration},state,pins,seal,live=False,emit=emit,models=models))
            if reply.get("status")!="verified":
                raise ValueError("No admitted scene")
            accepted=reply["accepted"]
            result["scene_chars"]=len(accepted["gm"])
            result["memory_pending"]=bool(accepted.get("review",{}).get("memory_pending"))
            assert accepted["player"]==player
            assert gitio._turn(state,head)==raw
            try:
                saved=timed("cas_local",lambda:gitio.publish(state,head,basis,accepted))
                assert saved["gm"]==accepted["gm"]
                assert gitio.git(bare,"rev-parse",gitio.REF).decode().strip()!=head
                result["status"]="verified_local"
            except Exception as error:
                result.update(status="verified_cas_failed",cas_error=type(error).__name__)
    except ProviderUnavailable as error:
        result.update(status="provider_unavailable",role=error.role)
        reason=error.reason
        result["provider_reason"]=reason if reason.startswith("http ") or reason in ("transport timeout or failure","configured turn call budget exhausted","nonzero usage on the free route") else "other"
    except PeerQuestion:
        result["status"]="consultation_required"
    except DraftAvailable:
        result["status"]="draft_not_admitted"
    except NeedsArbitration:
        result["status"]="needs_prepare"
    except Exception as error:
        result.update(status="error",error_type=type(error).__name__)
        # Classify known diagnostic without leaking hidden inputs.
        if hasattr(error,"cmd") and isinstance(error.cmd,list):
            # Report only the git subcommand, never arguments or stderr.
            result["git_operation"]=error.cmd[3] if len(error.cmd)>3 else "unknown"
        s=str(error)
        result["error_class"]=next((label for phrase,label in [
            ("pinned story","missing_pin"),("chapter","chapter"),("Chapter","chapter"),("REACTION_WINDOW","reaction"),
            ("Backdated","time"),("World did not accept","state_transition"),("die","dice"),("combat","combat"),
            ("No admitted","admission"),("player","player"),("story","story"),("Unknown","unknown")] if phrase in s),"other")
    finally:
        result["engine_and_fixture_total_s"]=round(monotonic()-start,3)
        result["provider_attempts"]=[r for r in rows if r.get("stage")=="provider_call"]
        result["stage_times"]=[r for r in rows if "seconds" in r and r.get("stage")!="provider_call"]
        print("NPR_BENCH_RESULT "+json.dumps(result,ensure_ascii=False),flush=True)

if __name__=="__main__":
    main()
