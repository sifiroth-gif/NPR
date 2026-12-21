"""Bounded DeepSeek coding task. Only source reads and exact edits, never shell tools."""
import json, os, sys, pathlib, urllib.request, urllib.error, subprocess, re
from hashlib import sha256

root=pathlib.Path(sys.argv[1]).resolve()
npr=pathlib.Path(sys.argv[2]).resolve()
out=pathlib.Path(sys.argv[3]).resolve()
out.mkdir(parents=True,exist_ok=True)
task=(npr/"dev/android-deepseek/TASK.md").read_text()
key=os.environ.get("DEEPSEEK_API_KEY")
if not key: raise SystemExit("Missing DEEPSEEK_API_KEY")
model="deepseek-flash"
allowed_suffix={".java",".py",".xml",".gradle",".md",".cpp",".h",".rs",".toml",".json"}
def resolve(name, write=False):
    if not isinstance(name,str) or len(name)>240: raise ValueError("Invalid path")
    base=root
    if name.startswith("NPR/"):
        if write: raise ValueError("NPR read only")
        name=name[4:];base=npr
        if not (name.startswith("rpg_engine/") or name in {"docs/ARCHITECTURE.md","docs/SCENE_PIPELINE.md","docs/FOLD_LAG.md","docs/REACTION_WINDOWS.md","README.md"}): raise ValueError("NPR source scope")
    elif not (name.startswith("android-client/") or (not write and name in {"AGENTS.md","README.md","docs/NEXT.md","docs/ENGINE_CONTRACT.md"})):
        raise ValueError("Source scope")
    p=(base/name).resolve()
    if not p.is_relative_to(base) or p.suffix not in allowed_suffix: raise ValueError("Unsafe path")
    if write and ("/tests/" in name and p.exists() and name in protected_tests or name.endswith("/build.sh") or "/dist/" in name or "/build/" in name): raise ValueError("Protected existing tests or build")
    return p
def read(name):
    p=resolve(name)
    if not p.is_file(): return {"path":name,"error":"not found"}
    data=p.read_text(encoding="utf-8")
    digest=sha256(data.encode()).hexdigest()
    if len(data)>100000:
        # Long historical documents are context, not source to edit.
        # Keep current instructions and the latest checkpoint, with an explicit gap.
        return {"path":name,"sha256":digest,"text":data[:42000]+"\n[Middle omitted: oversized file]\n"+data[-24000:],"truncated":True,"total_chars":len(data)}
    return {"path":name,"sha256":digest,"text":data}
protected_tests={str(p.relative_to(root)) for p in (root/"android-client"/"tests").rglob("*") if p.is_file()}
def apply_edit(edit):
    p=resolve(edit["path"],True)
    if edit.get("op")=="create":
        if p.exists(): raise ValueError("File exists")
        new=edit["text"]
    elif edit.get("op")=="rewrite":
        old=p.read_text(encoding="utf-8")
        if sha256(old.encode()).hexdigest()!=edit.get("sha256"): raise ValueError("File changed; reread for exact SHA256")
        new=edit["text"]
    elif edit.get("op")=="replace":
        old=p.read_text(encoding="utf-8")
        anchor=edit["old"]
        if not anchor or old.count(anchor)!=1: raise ValueError("Anchor not unique; reread")
        new=old.replace(anchor,edit["new"],1)
    else: raise ValueError("Unknown edit")
    if not isinstance(new,str) or len(new)>200000 or "\0" in new: raise ValueError("Invalid file")
    p.parent.mkdir(parents=True,exist_ok=True);p.write_text(new,encoding="utf-8")
    return {"path":edit["path"],"status":"edited","sha256":sha256(new.encode()).hexdigest()}
files=[str(p.relative_to(root)) for p in (root/"android-client").rglob("*") if p.is_file() and p.suffix in allowed_suffix and ".git" not in p.parts]
engine=[str(p.relative_to(npr)) for p in (npr/"rpg_engine").glob("*.py")]
initial=["android-client/README.md","docs/NEXT.md","android-client/src/org/nprgm/client/MainActivity.java","android-client/src/org/nprgm/client/Campaign.java","android-client/src/org/nprgm/client/OriginalActivity.java","android-client/src/main/python/npr_mobile.py","android-client/AndroidManifest.xml","android-client/build.gradle"]
system="""You are DeepSeek, an autonomous senior Android engineer. The owner explicitly requests a full RPG redesign; the previous patch is already applied. Preserve working infrastructure, but do not stop at superficial changes. Implement the owner's TASK.md in the existing repository. You have a bounded file editing interface, no shell. JSON only. Respond with object {"analysis_summary":"brief concrete diagnosis","read":["paths"],"edits":[{"op":"replace","path":"...","old":"exact unique source fragment","new":"replacement"},{"op":"create","path":"...","text":"complete file"},{"op":"rewrite","path":"...","sha256":"exact current SHA256 from read","text":"complete replacement file"}],"done":false,"limitations":"honest status"}. You may issue multiple edits and file reads per round. Read actual source first. Never fake compilation or physical tests; CI separately runs unchanged build.sh. Existing tests protected. Keep edits small and exact. Read files using NPR/ prefix for read-only engine sources. No secrets, arbitrary code execution tools, live campaign data or network transfer of private sources. Prioritize a working implementation over broad plans. Use successive rounds to implement the actual campaign/character mechanics, real master dice protocol, UI, persistence, API/local integration, and tests. Do not mark done until you have checked each core requirement against code. On last round finish coherent edits. If scope remains incomplete say exactly what remains. Return a short next-step plan and request files needed in the next round."""
sources=[]
for name in initial:
    try:sources.append(read(name))
    except (ValueError,KeyError,OSError) as e:sources.append({"path":name,"error":str(e)[:200]})
feedback={}
if len(sys.argv)>4:
    previous=pathlib.Path(sys.argv[4])
    for name in ("DEEPSEEK_REPORT.json","BUILD.log"):
        p=previous/name
        if p.is_file():
            data=p.read_text(encoding="utf-8",errors="replace")
            feedback[name]=data[-16000:]
state={"task":task,"source_files":files,"npr_engine_files":engine,"source":sources,"previous_feedback":feedback}
print("Initial context loaded:",len(sources),"files; bytes",len(json.dumps(state,ensure_ascii=False).encode()),flush=True)
log=[]
# Bounded implementation and a separate bounded build-feedback repair mode.
rounds=int(os.environ.get("NPR_DEEPSEEK_ROUNDS","12"))
if not 1<=rounds<=12: raise SystemExit("Invalid round budget")
for i in range(rounds):
    state["round"]=i+1;state["rounds_remaining"]=rounds-i
    body={"model":model,"messages":[{"role":"system","content":system},{"role":"user","content":json.dumps(state,ensure_ascii=False)}],"response_format":{"type":"json_object"},"max_tokens":16000,"stream":False,"thinking":{"type":"disabled"}}
    req=urllib.request.Request("https://api.deepseek.com/beta/chat/completions",data=json.dumps(body).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+key})
    try:
        with urllib.request.urlopen(req,timeout=240) as r: reply=json.loads(r.read(4*1024*1024))
    except urllib.error.HTTPError as e:
        print("DeepSeek HTTP",e.code,flush=True);raise SystemExit(2)
    if reply.get("model") and "deepseek" not in reply["model"].lower():raise SystemExit("Unexpected model")
    c=reply["choices"][0]
    if c.get("finish_reason")!="stop":
        print("Incomplete model response; preserving current candidate",flush=True)
        break
    answer=json.loads(c["message"]["content"])
    results=[]
    for edit in answer.get("edits",[])[:48]:
        try: results.append(apply_edit(edit))
        except (ValueError,KeyError,OSError) as e: results.append({"path":edit.get("path"),"error":str(e)[:200]})
    item={"round":i+1,"model":reply.get("model"),"summary":answer.get("analysis_summary"),"limitations":answer.get("limitations"),"edits":results,"usage":reply.get("usage"),"done":answer.get("done")}
    log.append(item)
    (out/"DEEPSEEK_REPORT.json").write_text(json.dumps(log,ensure_ascii=False,indent=2))
    print("DeepSeek round",i+1,"edits",sum(r.get("status")=="edited" for r in results),flush=True)
    if answer.get("done") is True and not any("error" in r for r in results) and (i>=5 or rounds<=4):break
    requested=list(dict.fromkeys(answer.get("read",[])+[r["path"] for r in results if "error" in r and r.get("path")]))[:12]
    sources=[]
    for name in requested:
        try:sources.append(read(name))
        except (ValueError,KeyError,OSError) as e:sources.append({"path":name,"error":str(e)[:200]})
    files=[str(p.relative_to(root)) for p in (root/"android-client").rglob("*") if p.is_file() and p.suffix in allowed_suffix and ".git" not in p.parts]
    state={"task":task,"source_files":files,"npr_engine_files":engine,"prior_rounds":log,
           "source":sources,"previous_feedback":feedback}
# Include untracked source in patch; never run model-generated code in credentialed job.
subprocess.run(["git","-C",str(root),"add","--","android-client"],check=True)
patch=subprocess.check_output(["git","-C",str(root),"diff","--cached","--binary"])
(out/"android-client.patch").write_bytes(patch)
if not patch: raise SystemExit("DeepSeek returned no implementation")
print("Patch bytes",len(patch),flush=True)
