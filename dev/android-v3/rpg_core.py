"""NPR RPG v3: phone-owned campaign state, checks and atomic turns."""
import json, os, re, secrets, tempfile, time, uuid
from pathlib import Path
from threading import RLock
import rpg_memory
LOCK=RLock()
MAX_BYTES=64*1024*1024
SYS_PLAN="""Ты мастер текстовой RPG. Игрок управляет сознательными решениями своего героя. Мир и NPC самостоятельны. Сохраняй канон и причинность. Определи только необходимые проверки ДО получения результатов. Верни один JSON: {"checks":[{"id":"check1","reason":"основание","formula":"1d20","stat":"название характеристики или пустая строка","skill":"название навыка или пустая строка","modifier":0,"target":12,"hidden":false}]}. Для обычного действия checks=[]; никаких бросков ради бросков. Используй имена характеристик/навыков из листа. Формула NdS с необязательным +K/-K, 1..20 кубов, 2..1000 граней. Модификатор ситуации -20..20. Учитывай установленные правила. Не выдавай сцену, не вычисляй случайный результат."""
SYS_WRITE="""Ты самостоятельный литературный мастер RPG. Пиши цельную сцену, не стенограмму. Не принимай сознательных решений и не придумывай реплик героя за игрока; его автоматические реакции, ощущения, мысли, NPC и мир изображай художественно. Сохраняй индивидуальность, знания, канон, темп. Выпавшие кости уже определены телефоном. Не меняй их и не бросай заново. Скрытые проверки не называй в прозе. Не объявляй необратимое попадание, пока игрок не получил окно реакции, если правила требуют его. Не выдавай невидимые факты. Ответ строго JSON: {"scene":"художественная проза", "delta":{"minutes":0,"location":"","resources":{},"stats":{},"skills":{},"items_add":[],"items_remove":[],"facts":[],"npc":{},"conditions_add":[],"conditions_remove":[]}}. Числовые ресурсы, stats и skills — изменения (плюс/минус), только существующие ключи, ресурсы не ниже нуля и не выше максимума. Пустое location оставляет прежнее место. items_add/remove — строки предметов, удаление только имеющихся. npc — словарь имён и новых сведений. facts — новые устойчивые факты для памяти. minutes — неотрицательное целое; не ускоряй время без основания. При внеигровом вопросе ответь прямо, delta пустая. Не включай скрытые факты в видимую сцену. Не вставляй markdown вокруг JSON."""
def fail(s): raise ValueError(s)
def need(p,s):
    if not p: fail(s)
def txt(x,limit=8000,empty=False):
    need(isinstance(x,str) and len(x)<=limit and "\x00" not in x and (empty or bool(x.strip())),"text_invalid")
    return x.strip()
def integer(x,lo,hi):
    need(type(x) is int and lo<=x<=hi,"number_out_of_range");return x
def obj(x):need(isinstance(x,dict),"object_required");return x
def arr(x,n=100):need(isinstance(x,list) and len(x)<=n,"array_invalid");return x
def clone(x):return json.loads(json.dumps(x,ensure_ascii=False))
def path(root,cid):
    need(isinstance(cid,str) and re.fullmatch(r"[a-f0-9]{32}",cid),"campaign_id")
    return Path(root)/f"{cid}.json"
def save(root,c):
    p=path(root,c["id"]);p.parent.mkdir(parents=True,exist_ok=True)
    b=json.dumps(c,ensure_ascii=False,separators=(",",":")).encode()
    need(len(b)<=MAX_BYTES,"save_too_large")
    fd,tmp=tempfile.mkstemp(prefix=".save-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(b);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
        try:
            d=os.open(p.parent,os.O_RDONLY)
            try:os.fsync(d)
            finally:os.close(d)
        except OSError:pass
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def load(root,cid):
    p=path(root,cid);need(p.is_file() and p.stat().st_size<=MAX_BYTES,"campaign_missing")
    c=json.loads(p.read_bytes());need(c.get("schema")==3 and c.get("id")==cid,"save_format");return c
def table(x,lo=-100,hi=100):
    x=obj(x);need(len(x)<=80,"table_size")
    return {txt(k,60):integer(v,lo,hi) for k,v in x.items()}
def stringlist(x,maxcount=100):
    return [txt(v,240) for v in arr(x,maxcount)]
def create(root,p):
    hero=obj(p["hero"]);resources={}
    for k,v in obj(hero.get("resources",{})).items():
        v=obj(v);m=integer(v["max"],1,1000000);resources[txt(k,60)]={"value":integer(v["value"],0,m),"max":m}
    need(len(resources)<=40,"resource_limit")
    c={"schema":3,"id":uuid.uuid4().hex,"title":txt(p["title"],100),"genre":txt(p.get("genre",""),120,True),
      "world":txt(p.get("world",""),16000,True),"rules":txt(p.get("rules",""),12000,True),
      "initial":txt(p.get("initial",""),8000,True),"location":txt(p.get("location",""),240,True),
      "hero":{"name":txt(hero["name"],100),"bio":txt(hero.get("bio",""),10000,True),"stats":table(hero.get("stats",{})),
              "skills":table(hero.get("skills",{})),"resources":resources,"inventory":stringlist(hero.get("inventory",[])),
              "conditions":[]},
      "minutes":0,"facts":[],"npc":{},"turns":[],"pending":None,"revision":0,"updated":time.time()}
    save(root,c);return c
def public(c):
    v=clone(c);p=v.pop("pending",None)
    v["pending_action"]=p["action"] if p else "";v["pending_kind"]=p["kind"] if p else "play"
    for t in v["turns"]:t["checks"]=[q for q in t.get("checks",[]) if not q["hidden"]]
    return v
def listing(root):
    result=[]
    for p in Path(root).glob("*.json"):
        try:
            c=load(root,p.stem)
            result.append({k:c[k] for k in ("id","title","genre","updated")}|{"hero":c["hero"]["name"],"turns":len(c["turns"])})
        except (ValueError,OSError,KeyError,TypeError):continue
    return sorted(result,key=lambda r:r["updated"],reverse=True)
def terms(s):return set(re.findall(r"\w{3,}",s.lower()))
def recall(c,q,root=None,all_history=False):
    words=terms(q);ranks=[]
    past=c["turns"] if all_history else c["turns"][:-6]
    for t in past:
        n=len(words&terms(t["player"]+" "+t["scene"]))
        if n:ranks.append((n,t["n"],t))
    lexical=[t for _,_,t in sorted(ranks,key=lambda a:(a[0],a[1]),reverse=True)[:5]]
    semantic=rpg_memory.rank(root,c["id"],past,q) if root is not None else []
    selected=[];seen=set()
    for i in range(max(len(lexical),len(semantic))):
        for group in (semantic,lexical):
            if i<len(group) and group[i]["id"] not in seen:
                t=group[i];seen.add(t["id"]);selected.append(t)
    return [{"n":t["n"],"player":t["player"][:1200],"scene":t["scene"][:3000]} for t in selected[:6]]
def context(c,p,root=None):
    world={k:c[k] for k in ("title","genre","world","rules","initial","location","hero","minutes","facts","npc")}
    if len(world["facts"])>120:
        words=terms(p["action"]);older=world["facts"][:-60]
        world["facts"]=sorted(older,key=lambda f:len(terms(f)&words),reverse=True)[:60]+world["facts"][-60:]
    if len(world["npc"])>40:
        words=terms(p["action"]);world["npc"]=dict(sorted(world["npc"].items(),key=lambda kv:len(terms(kv[0]+" "+kv[1])&words),reverse=True)[:40])
    return {"campaign":world,
            "recent":[{"n":t["n"],"player":t["player"][:2400],"scene":t["scene"][-5000:]} for t in c["turns"][-4:]],
            "recall":recall(c,p["action"],root),"player":p["action"],"kind":p["kind"],"checks":p.get("results",[])}
def prompt(c,p,root=None):
    return {"id":p["id"],"phase":"write" if "results" in p else "plan",
       "system":SYS_WRITE if "results" in p else SYS_PLAN,"user":json.dumps(context(c,p,root),ensure_ascii=False)}
def begin(root,cid,action,kind="play"):
    c=load(root,cid);action=txt(action);need(kind in ("play","ooc"),"kind")
    p=c["pending"]
    if p:need(p["action"]==action and p["kind"]==kind,"pending_other_action")
    else:
        p={"id":uuid.uuid4().hex,"revision":c["revision"],"action":action,"kind":kind}
        if kind=="ooc":p["results"]=[]
        c["pending"]=p;save(root,c)
    return prompt(c,p,root)
def parse_json(raw):
    raw=txt(raw,100000);fence=chr(96)*3
    if raw.startswith(fence):
        raw=re.sub(r"^"+re.escape(fence)+r"(?:json)?\s*","",raw,flags=re.I)
        raw=re.sub(r"\s*"+re.escape(fence)+r"$","",raw)
    return obj(json.loads(raw))
def plan(root,cid,nonce,raw):
    c=load(root,cid);p=c["pending"];need(p and p["id"]==nonce and p["revision"]==c["revision"],"pending_conflict")
    if "results" in p:return prompt(c,p,root)
    q=parse_json(raw);need(set(q)=={"checks"},"check_schema")
    specs=[];ids=set();h=c["hero"]
    for r in arr(q["checks"],6):
        obj(r);need(set(r)<={"id","reason","formula","stat","skill","modifier","target","hidden"},"check_fields")
        key=txt(r["id"],60);need(key not in ids,"check_duplicate");ids.add(key)
        form=txt(r["formula"],30).lower().replace(" ","")
        m=re.fullmatch(r"(\d{0,2})d(\d{1,4})([+-]\d{1,3})?",form);need(m is not None,"dice_formula")
        n=integer(int(m[1] or 1),1,20);s=integer(int(m[2]),2,1000);bonus=integer(int(m[3] or 0),-100,100)
        stat=txt(r.get("stat",""),60,True);skill=txt(r.get("skill",""),60,True)
        need(not stat or stat in h["stats"],"unknown_stat");need(not skill or skill in h["skills"],"unknown_skill")
        modifier=integer(r.get("modifier",0),-20,20)+h["stats"].get(stat,0)+h["skills"].get(skill,0)+bonus
        hidden=r.get("hidden",False);need(type(hidden) is bool,"hidden_invalid")
        specs.append(({"id":key,"reason":txt(r["reason"],240),"formula":form,"stat":stat,"skill":skill,"modifier":modifier,"target":integer(r["target"],-10000,30000),"hidden":hidden},n,s))
    results=[]
    for spec,n,s in specs:
        rolls=[secrets.randbelow(s)+1 for _ in range(n)];total=sum(rolls)+spec["modifier"]
        results.append(spec|{"rolls":rolls,"total":total,"success":total>=spec["target"],"critical":"max" if n==1 and rolls[0]==s else "min" if n==1 and rolls[0]==1 else ""})
    p["results"]=results;save(root,c);return prompt(c,p,root)
def delta(c,d):
    d=obj(d);need(set(d)<={"minutes","location","resources","stats","skills","items_add","items_remove","facts","npc","conditions_add","conditions_remove"},"delta_fields")
    h=c["hero"];c["minutes"]+=integer(d.get("minutes",0),0,10080)
    if d.get("location"):c["location"]=txt(d["location"],240)
    for k,x in obj(d.get("resources",{})).items():
        need(k in h["resources"],"unknown_resource");r=h["resources"][k]
        r["value"]=integer(r["value"]+integer(x,-1000000,1000000),0,r["max"])
    for kind in ("stats","skills"):
        for k,x in obj(d.get(kind,{})).items():
            need(k in h[kind],"unknown_stat_or_skill");h[kind][k]=integer(h[kind][k]+integer(x,-20,20),-100,100)
    for k in stringlist(d.get("items_remove",[])):
        need(k in h["inventory"],"item_missing");h["inventory"].remove(k)
    h["inventory"]+=stringlist(d.get("items_add",[]));need(len(h["inventory"])<=1000,"inventory_limit")
    for k in stringlist(d.get("conditions_remove",[])):
        need(k in h["conditions"],"condition_missing");h["conditions"].remove(k)
    for k in stringlist(d.get("conditions_add",[])):
        if k not in h["conditions"]:h["conditions"].append(k)
    for f in stringlist(d.get("facts",[]),40):
        if f not in c["facts"]:c["facts"].append(f)
    for k,v in obj(d.get("npc",{})).items():c["npc"][txt(k,100)]=txt(v,1600)
    need(len(c["facts"])<=5000 and len(c["npc"])<=1000,"memory_limit")
def finish(root,cid,nonce,raw):
    c=load(root,cid)
    if c["turns"] and c["turns"][-1]["id"]==nonce:return public(c)
    p=c["pending"];need(p and p["id"]==nonce and p["revision"]==c["revision"] and "results" in p,"pending_conflict")
    q=parse_json(raw);need(set(q)=={"scene","delta"},"scene_schema")
    scene=txt(q["scene"],20000);d=obj(q["delta"])
    if p["kind"]=="ooc":need(not any(d.values()),"ooc_delta")
    else:delta(c,d)
    c["turns"].append({"id":nonce,"n":len(c["turns"])+1,"player":p["action"],"kind":p["kind"],"scene":scene,"checks":p["results"],"delta":d})
    c["pending"]=None;c["revision"]+=1;c["updated"]=time.time();save(root,c);return public(c)
def discard(root,cid):
    c=load(root,cid);need(not c["pending"] or not c["pending"].get("results"),"resolved_checks_cannot_discard")
    c["pending"]=None;save(root,c);return public(c)
def restore(root,data):
    c=obj(data);need(c.get("schema")==3,"save_format");need(isinstance(c.get("turns"),list) and len(c["turns"])<=20000,"turn_limit")
    c=clone(c);c["id"]=uuid.uuid4().hex;c["updated"]=time.time()
    need(isinstance(c.get("hero"),dict) and isinstance(c.get("revision"),int),"save_format")
    h=c["hero"];txt(h["name"],100);table(h["stats"]);table(h["skills"]);stringlist(h["inventory"],1000)
    for i,t in enumerate(c["turns"]):
        need(t["n"]==i+1,"turn_order");txt(t["player"]);txt(t["scene"],20000);need(isinstance(t.get("checks"),list),"check_schema")
    # Validate the complete public shape before writing the imported copy.
    for k in ("title","genre","world","rules","initial","location"):txt(c[k],20000,True)
    integer(c["minutes"],0,10**12);need(c["revision"]==len(c["turns"]),"revision_mismatch")
    for k,r in obj(h["resources"]).items():
        txt(k,60);obj(r);integer(r["value"],0,integer(r["max"],1,1000000))
    stringlist(h["conditions"],1000);stringlist(c["facts"],5000);obj(c["npc"])
    need(c.get("pending") is None or isinstance(c["pending"],dict),"pending_invalid")
    if c.get("pending"):
        pending=c["pending"];txt(pending["action"]);need(pending["revision"]==c["revision"],"pending_conflict")
        need(pending["kind"] in ("play","ooc"),"pending_invalid")
    v=public(c);save(root,c);return v
def dispatch(root,op,raw="{}"):
    with LOCK:
        p=json.loads(raw);cid=p.get("id")
        if op=="list":r=listing(root)
        elif op=="create":r=public(create(root,p))
        elif op=="get":r=public(load(root,cid))
        elif op=="begin":r=begin(root,cid,p["action"],p.get("kind","play"))
        elif op=="plan":r=plan(root,cid,p["nonce"],p["raw"])
        elif op=="finish":r=finish(root,cid,p["nonce"],p["raw"])
        elif op=="discard":r=discard(root,cid)
        elif op=="delete":
            path(root,cid).unlink()
            (Path(root)/".memory"/(cid+".json")).unlink(missing_ok=True)
            r={"ok":True}
        elif op=="backup":r=load(root,cid)
        elif op=="restore":r=restore(root,p["data"])
        elif op=="search":r=recall(load(root,cid),p["query"],root,True)
        elif op=="memory_status":r={"installed":rpg_memory.available(root)}
        elif op=="install_memory":r=rpg_memory.install(root)
        else:fail("operation_unknown")
        return json.dumps(r,ensure_ascii=False)
