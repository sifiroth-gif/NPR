"""NPR RPG v3: phone-owned campaign state, checks and atomic turns."""
import json, os, re, secrets, tempfile, time, uuid
from pathlib import Path
from threading import RLock
import rpg_memory
LOCK=RLock()
MAX_BYTES=64*1024*1024
SYS_PLAN="""Ты мастер текстовой RPG. Игрок управляет сознательными решениями своего героя. Мир и NPC самостоятельны. Сохраняй канон и причинность. Определи только необходимые проверки ДО получения результатов. Верни один JSON: {"checks":[{"id":"check1","reason":"основание","formula":"1d20","stat":"название характеристики или пустая строка","skill":"название навыка или пустая строка","modifier":0,"target":12,"hidden":false}]}. Для обычного действия checks=[]; никаких бросков ради бросков. Используй имена характеристик/навыков из листа. Формула NdS с необязательным +K/-K, 1..20 кубов, 2..1000 граней. Модификатор ситуации -20..20. Учитывай установленные правила. Не выдавай сцену, не вычисляй случайный результат."""
SYS_WRITE="""Ты самостоятельный литературный мастер RPG. Пиши цельную сцену, не стенограмму. Не принимай сознательных решений и не придумывай реплик героя за игрока; его автоматические реакции, ощущения, мысли, NPC и мир изображай художественно. Сохраняй индивидуальность, знания, канон, темп. Выпавшие кости уже определены телефоном. Не меняй их и не бросай заново. Скрытые проверки не называй в прозе. Не объявляй необратимое попадание, пока игрок не получил окно реакции, если правила требуют его. Не выдавай невидимые факты. Ответ строго JSON: {"scene":"художественная проза", "delta":{"minutes":0,"location":"","resources":{},"stats":{},"skills":{},"items_add":[],"items_remove":[],"facts":[],"npc":{},"conditions_add":[],"conditions_remove":[]}}. Числовые ресурсы, stats и skills — изменения (плюс/минус), только существующие ключи, ресурсы не ниже нуля и не выше максимума. Пустое location оставляет прежнее место. items_add/remove — строки предметов, удаление только имеющихся. npc — словарь имён и новых сведений. facts — новые устойчивые факты для памяти. minutes — неотрицательное целое; не ускоряй время без основания. При внеигровом вопросе ответь прямо, delta пустая. Не включай скрытые факты в видимую сцену. Не вставляй markdown вокруг JSON."""
# These are NPR's own generic presets, not D&D. Modifiers are not raw scores.
PRESETS={
    "novice":{"stat_max":3,"stat_budget":8,"skill_max":2,"skill_budget":6,"resource_max":100},
    "experienced":{"stat_max":5,"stat_budget":15,"skill_max":4,"skill_budget":12,"resource_max":300},
    "legendary":{"stat_max":8,"stat_budget":25,"skill_max":6,"skill_budget":20,"resource_max":1000},
}
SYS_STORY="""Ты драматург и создатель живого мира. До первой сцены разработай закрытый, условный сюжетный план для долгой RPG. Используй выбранные игроком жанр, правила, героя, его связи и мотивацию. Не переписывай его биографию и не навязывай решение героя. Создай самостоятельных действующих лиц с целями и ограничениями, причинно связанные конфликты, интригу, тайны, возможные открытия, события вне поля зрения, линии разного масштаба. Не планируй гарантированную развязку. Следующий шаг каждого NPC зависит от обстоятельств, а не от согласия героя. Выбери уместные литературные приёмы (напряжение, контраст, ожидание, психологизм), не превращай каждую сцену в кризис. Ответ строго JSON: {"premise":"центральная коллизия и обещание жанра","world":"дополнения к миру, фракции, причинность и тайны","actors":[{"name":"имя","goal":"цель","means":"ресурсы и ограничения","relationship":"отношение к герою или конфликту"}],"threads":[{"id":"line1","question":"открытый драматический вопрос","stakes":"что на кону","next_move":"условное действие самостоятельных участников","condition":"когда и при каких условиях оно возможно","review_at":60}],"opening":"исходная ситуация, не готовая сцена"}. 2–5 линий, 2–8 действующих лиц. review_at — игровая минута, на которой мастер обязан переоценить линию (не гарантированная дата события). Все времена не меньше текущего игрового времени. Учитывай масштаб мира и не создавай искусственно срочных конфликтов. Секреты остаются закрытыми."""
SYS_WRITE += """ Если в контексте есть закрытый сюжетный план: используй его как живую причинную модель, не раскрывай игроку его текст. Развивай NPC и события самостоятельно. Сюжет не обязан двигаться на каждом ходе, но по достижении review_at линии в pending_story_review оцени, произошёл ли её условный шаг, изменились ли обстоятельства, закрылась ли линия. Для каждой такой линии обязательно верни в delta.story_updates запись {"id":"line1","state":"active|resolved|abandoned","next_move":"следующее условное действие","condition":"условие","review_at":120,"reason":"конкретное изменение или почему событие ещё не произошло"}. Можно обновлять другие линии при значимых событиях. review_at активной линии должен быть позднее нового игрового времени. Не назначай событие просто потому, что наступил срок. Закрытая линия не воскресает произвольно. Если возникает новая причинно обоснованная линия, delta.story_add содержит 0–2 записи в исходном формате. Не используй эти поля в ответе вне игры. При первом ходе учитывай opening. Сцена и закрытая дельта должны согласовываться."""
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
# Creation limits are also sent to the wizard, not inferred from model output.
CREATION_TEXT={"title":100,"genre":120,"world":16000,"rules":12000,"initial":8000,"location":240,"name":100,"bio":10000}
WORLD_KEYS=("era","places","society","magic","tension","tone")
HERO_KEYS=("age","origin","occupation","appearance","personality","motivation","relationships","abilities")
def creation_text(value,field,limit,empty=True):
    try:return txt(value,limit,empty)
    except ValueError:fail("creation_text:"+field+":"+str(limit))
def validate_build(hero,preset,initial=True):
    need(preset in PRESETS,"unknown_preset")
    limits=PRESETS[preset]
    try:stats=table(hero.get("stats",{}),0,limits["stat_max"])
    except (ValueError,TypeError):fail("creation_stats:"+str(limits["stat_max"]))
    try:skills=table(hero.get("skills",{}),0,limits["skill_max"])
    except (ValueError,TypeError):fail("creation_skills:"+str(limits["skill_max"]))
    need(1<=len(stats)<=12 and len(skills)<=24,"build_count")
    if initial:
        need(sum(stats.values())<=limits["stat_budget"],"stat_budget")
        need(sum(skills.values())<=limits["skill_budget"],"skill_budget")
    need(len(obj(hero.get("resources",{})))<=12,"resource_limit")
    for k,v in obj(hero.get("resources",{})).items():
        try:
            txt(k,60);v=obj(v);m=integer(v["max"],1,limits["resource_max"]);integer(v["value"],0,m)
        except (ValueError,TypeError,KeyError):fail("creation_resources:"+str(limits["resource_max"]))
    return stats,skills
def build_campaign(p):
    p=obj(p);hero=obj(p["hero"]);resources={}
    preset=p.get("preset","novice");stats,skills=validate_build(hero,preset)
    story_mode=p.get("story_mode","guided");need(story_mode in ("guided","reactive"),"story_mode")
    for k,v in obj(hero.get("resources",{})).items():
        resources[txt(k,60)]={"value":v["value"],"max":v["max"]}
    try:inventory=stringlist(hero.get("inventory",[]))
    except (ValueError,TypeError):fail("creation_inventory")
    wd=obj(p.get("world_details",{}));hd=obj(hero.get("details",{}))
    c={"schema":3,"id":uuid.uuid4().hex,
       **{k:creation_text(p.get(k,""),k,CREATION_TEXT[k],k!="title") for k in ("title","genre","world","rules","initial","location")},
       "hero":{"name":creation_text(hero.get("name",""),"name",CREATION_TEXT["name"],False),
               "bio":creation_text(hero.get("bio",""),"bio",CREATION_TEXT["bio"]),
               "stats":stats,"skills":skills,"resources":resources,"inventory":inventory,"conditions":[]},
       "minutes":0,"facts":[],"npc":{},"turns":[],"pending":None,"revision":0,"updated":time.time(),
       "preset":preset,"story_mode":story_mode,"story":None,
       "world_details":{k:creation_text(wd.get(k,""),"world_"+k,3000) for k in WORLD_KEYS},
       "hero_details":{k:creation_text(hd.get(k,""),"hero_"+k,2000) for k in HERO_KEYS}}
    return c
def create(root,p):
    c=build_campaign(p)
    # Prepare the public view before committing so a serialization error cannot
    # create a campaign that the UI reports as failed.
    public(c);save(root,c);return c
def public(c):
    v=clone(c);p=v.pop("pending",None);story=v.pop("story",None);v["story_ready"]=bool(story);v["story_mode"]=c.get("story_mode","reactive")
    v["pending_action"]=p["action"] if p else "";v["pending_kind"]=p["kind"] if p else "play"
    for t in v["turns"]:
        t["checks"]=[q for q in t.get("checks",[]) if not q["hidden"]]
        if isinstance(t.get("delta"),dict):
            t["delta"].pop("story_updates",None);t["delta"].pop("story_add",None)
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
    for k in ("preset","world_details","hero_details"):world[k]=c.get(k,{})
    if len(world["facts"])>120:
        words=terms(p["action"]);older=world["facts"][:-60]
        world["facts"]=sorted(older,key=lambda f:len(terms(f)&words),reverse=True)[:60]+world["facts"][-60:]
    if len(world["npc"])>40:
        words=terms(p["action"]);world["npc"]=dict(sorted(world["npc"].items(),key=lambda kv:len(terms(kv[0]+" "+kv[1])&words),reverse=True)[:40])
    return {"campaign":world,
            "recent":[{"n":t["n"],"player":t["player"][:2400],"scene":t["scene"][-5000:]} for t in c["turns"][-4:]],
            "recall":recall(c,p["action"],root),"player":p["action"],"kind":p["kind"],"checks":p.get("results",[]),
            "story":c.get("story") if p["kind"]=="play" else None,"pending_story_review":due_lines(c) if p["kind"]=="play" else []}
def prompt(c,p,root=None):
    phase="story" if p["kind"]=="play" and c.get("story_mode")=="guided" and c.get("story") is None else "write" if "results" in p else "plan"
    return {"id":p["id"],"phase":phase,"system":{"story":SYS_STORY,"plan":SYS_PLAN,"write":SYS_WRITE}[phase],
       "user":json.dumps(context(c,p,root),ensure_ascii=False)}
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
def line(raw,now):
    raw=obj(raw);need(set(raw)=={"id","question","stakes","next_move","condition","review_at"},"story_line_fields")
    key=txt(raw["id"],60);need(re.fullmatch(r"[a-zA-Z0-9_-]+",key),"story_line_id")
    return {"id":key,"question":txt(raw["question"],800),"stakes":txt(raw["stakes"],800),
            "next_move":txt(raw["next_move"],1200),"condition":txt(raw["condition"],800),
            "review_at":integer(raw["review_at"],now,now+525600),"state":"active","history":[]}
def validate_story(raw,now):
    raw=obj(raw);need(set(raw)=={"premise","world","actors","threads","opening"},"story_schema")
    actors=[]
    for a in arr(raw["actors"],8):
        a=obj(a);need(set(a)=={"name","goal","means","relationship"},"story_actor_fields")
        actors.append({k:txt(a[k],100 if k=="name" else 1200) for k in a})
    need(2<=len(actors) and len({a["name"] for a in actors})==len(actors),"story_actors")
    threads=[line(t,now) for t in arr(raw["threads"],5)]
    need(2<=len(threads) and len({t["id"] for t in threads})==len(threads),"story_threads")
    return {"premise":txt(raw["premise"],2000),"world":txt(raw["world"],8000),"actors":actors,
            "threads":threads,"opening":txt(raw["opening"],2000)}
def story(root,cid,nonce,raw):
    c=load(root,cid);p=c["pending"]
    need(p and p["id"]==nonce and p["revision"]==c["revision"],"pending_conflict")
    need(p["kind"]=="play" and c.get("story_mode")=="guided","story_mode")
    if c.get("story") is not None:return prompt(c,p,root)
    c["story"]=validate_story(parse_json(raw),c["minutes"]);save(root,c)
    return prompt(c,p,root)
def due_lines(c):
    story=c.get("story")
    return [t["id"] for t in story["threads"] if t["state"]=="active" and t["review_at"]<=c["minutes"]] if story else []
def update_story(c,d,old_due):
    story=c.get("story")
    if not story:
        need(not d.get("story_updates") and not d.get("story_add"),"story_uninitialized");return
    by_id={t["id"]:t for t in story["threads"]};seen=set()
    for u in arr(d.get("story_updates",[]),20):
        u=obj(u);need(set(u)=={"id","state","next_move","condition","review_at","reason"},"story_update_fields")
        key=u["id"];need(key in by_id and key not in seen and by_id[key]["state"]=="active","story_update_id");seen.add(key)
        t=by_id[key];state=u["state"];need(state in ("active","resolved","abandoned"),"story_state")
        reason=txt(u["reason"],1200)
        t["history"].append({"at":c["minutes"],"reason":reason,"previous_next":t["next_move"]})
        t["state"]=state;t["next_move"]=txt(u["next_move"],1200,state!="active")
        t["condition"]=txt(u["condition"],800,state!="active")
        t["review_at"]=integer(u["review_at"],c["minutes"]+(1 if state=="active" else 0),c["minutes"]+525600)
    need(set(old_due)<=seen,"story_review_required")
    for raw in arr(d.get("story_add",[]),2):
        t=line(raw,c["minutes"]);need(t["id"] not in by_id,"story_line_id");by_id[t["id"]]=t;story["threads"].append(t)
    need(len(story["threads"])<=100,"story_thread_limit")
def plan(root,cid,nonce,raw):
    c=load(root,cid);p=c["pending"];need(p and p["id"]==nonce and p["revision"]==c["revision"],"pending_conflict")
    if "results" in p:return prompt(c,p,root)
    need(c.get("story_mode")!="guided" or c.get("story") is not None,"story_required")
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
    d=obj(d);need(set(d)<={"minutes","location","resources","stats","skills","items_add","items_remove","facts","npc","conditions_add","conditions_remove","story_updates","story_add"},"delta_fields")
    old_due=due_lines(c);h=c["hero"];c["minutes"]+=integer(d.get("minutes",0),0,10080)
    if d.get("location"):c["location"]=txt(d["location"],240)
    for k,x in obj(d.get("resources",{})).items():
        need(k in h["resources"],"unknown_resource");r=h["resources"][k]
        r["value"]=integer(r["value"]+integer(x,-1000000,1000000),0,r["max"])
    for kind in ("stats","skills"):
        for k,x in obj(d.get(kind,{})).items():
            need(k in h[kind],"unknown_stat_or_skill")
            limits=PRESETS.get(c.get("preset"))
            lo,hi=(0,limits["stat_max" if kind=="stats" else "skill_max"]) if limits else (-100,100)
            h[kind][k]=integer(h[kind][k]+integer(x,-20,20),lo,hi)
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
    update_story(c,d,old_due)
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
    if c.get("preset") in PRESETS:validate_build(h,c["preset"],False)
    if c.get("story") is not None:
        st=obj(c["story"]);need(isinstance(st.get("threads"),list) and isinstance(st.get("actors"),list),"story_schema")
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
        elif op=="validate_create":build_campaign(p);r={"valid":True}
        elif op=="get":r=public(load(root,cid))
        elif op=="begin":r=begin(root,cid,p["action"],p.get("kind","play"))
        elif op=="story":r=story(root,cid,p["nonce"],p["raw"])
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

def dispatch_safe(root,op,raw="{}"):
    """Android bridge: stable diagnostic codes, never raw save content or keys."""
    try:
        return json.dumps({"ok":True,"value":json.loads(dispatch(root,op,raw))},ensure_ascii=False)
    except ValueError as exc:
        code=str(exc)
        if isinstance(exc,json.JSONDecodeError):code="invalid_json"
        elif not re.fullmatch(r"[a-z0-9_]+(?::[a-z0-9_]+){0,3}",code):code="validation_error"
    except OSError as exc:
        code="storage_error:"+str(exc.errno if isinstance(exc.errno,int) and exc.errno>=0 else 0)
    except (TypeError,KeyError,AttributeError,IndexError):
        code="engine_data_shape"
    except Exception as exc:
        code="engine_internal:"+type(exc).__name__
    return json.dumps({"ok":False,"code":code},ensure_ascii=False)
