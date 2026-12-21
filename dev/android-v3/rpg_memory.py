"""Independent pinned E5 download and incremental local retrieval for new games.
Only public model files are downloaded; campaign text never leaves this module.
A missing or failing encoder leaves lexical recall available, without deleting history.
"""
import base64, hashlib, json, os, re, struct, tempfile, urllib.request, uuid, shutil
from pathlib import Path
REPO="intfloat/multilingual-e5-small"
REV="ffdcc22a9a5c973ef0470385cef91e1ecb461d9f"
FILES={"model.onnx":"onnx/model.onnx","tokenizer.json":"tokenizer.json"}
_ENCODERS={}
def folder(root):return Path(root).parent/"semantic-e5"/REV
def digest(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()
def available(root,full=False):
    p=folder(root)
    try:
        x=json.loads((p/"MODEL.json").read_text())
        if x["repo"]!=REPO or x["revision"]!=REV:return False
        for n in FILES:
            if not (p/n).is_file() or (p/n).stat().st_size!=x["sizes"][n] or not re.fullmatch(r"[a-f0-9]{64}",x["sha256"][n]):return False
            if full and digest(p/n)!=x["sha256"][n]:return False
        return True
    except (OSError,ValueError,TypeError,KeyError):return False
def get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"NPR-RPG/3"}),timeout=45) as r:
        return json.loads(r.read(2*1024*1024))
def install(root):
    p=folder(root)
    if not available(root,True):
        p.parent.mkdir(parents=True,exist_ok=True)
        stage=p.parent/("download-"+uuid.uuid4().hex);stage.mkdir()
        try:
            sums,sizes={},{}
            for name,remote in FILES.items():
                directory=remote.rsplit("/",1)[0] if "/" in remote else ""
                url="https://huggingface.co/api/models/"+REPO+"/tree/"+REV+("/"+directory if directory else "")
                rows=get_json(url)
                row=next(x for x in rows if x.get("path")==remote and x.get("type")=="file")
                size=row["size"];lfs=row.get("lfs") or {}
                etag=lfs.get("oid") or row.get("oid","")
                if not isinstance(size,int) or not 1<=size<=1024*1024*1024 or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}",etag):raise ValueError("semantic_metadata")
                dest=stage/name;h=hashlib.sha256();git=hashlib.sha1(("blob "+str(size)+"\0").encode());count=0
                url="https://huggingface.co/"+REPO+"/resolve/"+REV+"/"+remote
                with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"NPR-RPG/3"}),timeout=90) as r,dest.open("wb") as f:
                    for b in iter(lambda:r.read(1024*1024),b""):
                        count+=len(b)
                        if count>size:raise ValueError("semantic_size")
                        h.update(b);git.update(b);f.write(b)
                    f.flush();os.fsync(f.fileno())
                if count!=size or (h.hexdigest() if len(etag)==64 else git.hexdigest())!=etag:raise ValueError("semantic_checksum")
                sums[name]=h.hexdigest();sizes[name]=size
            (stage/"MODEL.json").write_text(json.dumps({"repo":REPO,"revision":REV,"sha256":sums,"sizes":sizes}))
            if p.exists():
                old=p.parent/("corrupt-"+uuid.uuid4().hex);os.replace(p,old)
            else:old=None
            try:os.replace(stage,p)
            except Exception:
                if old:os.replace(old,p)
                raise
            if old:shutil.rmtree(old,ignore_errors=True)
        finally:shutil.rmtree(stage,ignore_errors=True)
    _ENCODERS.pop(str(p),None)
    enc=encoder(root)
    if enc is None:raise ValueError("semantic_probe_failed")
    return {"installed":True,"model":REPO}
def encoder(root):
    p=folder(root);key=str(p)
    if key in _ENCODERS:return _ENCODERS[key]
    if not available(root,True):return None
    from npr_mobile import MobileE5
    enc=MobileE5(p,REPO+"@"+REV[:7]);probe=enc(["query: проверка памяти"])
    if len(probe)!=1 or len(probe[0])!=384 or abs(sum(x*x for x in probe[0])-1)>0.01:raise ValueError("semantic_probe_failed")
    _ENCODERS[key]=enc;return enc
def atomic(p,data):
    p.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".index-",dir=p.parent)
    try:
        with os.fdopen(fd,"w") as f:json.dump(data,f,separators=(",",":"));f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def rank(root,cid,turns,query):
    if not turns:return []
    try:
        enc=encoder(root)
        if enc is None:return []
        p=Path(root)/".memory"/(cid+".json")
        try:cached=json.loads(p.read_text())
        except (OSError,ValueError):cached={}
        texts={t["id"]:("passage: "+t["player"]+"\n"+t["scene"])[:1600] for t in turns}
        hashes={k:hashlib.sha256(v.encode()).hexdigest() for k,v in texts.items()}
        cached={k:v for k,v in cached.items() if k in hashes and isinstance(v,list) and len(v)==2 and v[0]==hashes[k]}
        missing=[k for k in texts if k not in cached]
        batch=missing[:12]
        if batch:
            vectors=enc([texts[k] for k in batch])
            for k,v in zip(batch,vectors):cached[k]=[hashes[k],base64.b64encode(struct.pack("<384f",*v)).decode()]
            atomic(p,cached)
        q=enc(["query: "+query[:1200]])[0];scored=[]
        for t in turns:
            entry=cached.get(t["id"])
            if entry:
                v=struct.unpack("<384f",base64.b64decode(entry[1]));scored.append((sum(x*y for x,y in zip(q,v)),t["n"],t))
        return [t for _,_,t in sorted(scored,key=lambda x:(x[0],x[1]),reverse=True)[:5]]
    except Exception:
        # Retrieval is supplementary. The UI can explicitly probe the model.
        return []
