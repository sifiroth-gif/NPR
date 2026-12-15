"""Asynchronous preparatory keeper. Only visible primary passages, never state writes."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from . import qwen_assist as q

SIDE = Path("recovery/QWEN_ADVICE.json")
REQUEST_SCHEMA = "npr-qwen-request/2"
RECEIPT_SCHEMA = "npr-qwen-bridge/2"
TURN = re.compile(r"s(\d{2,})\.text\.(\d{3,4})$")
MAX_LAG = 10
START_LAG = 5
MAX_SOURCES = 5
EXCERPT_BYTES = 1000
PENDING = re.compile(r"обеща|договор|услов|потом|предстоит|следующ|уточн|ожида|жд[её]т|соглас|маршрут|не заверш|не получ|не исполн|пока", re.I)
WORD = re.compile(r"[а-яёa-z]{5,}", re.I)
RULE = ("Qwen отбирает свидетельства для будущей сцены, не устанавливает факты. "
        "Цитаты исторические; проверь более поздние изменения. "
        "Не заменяет арбитраж, PLAYER_GATE и канон.")
LABELS = {
    "followup": "Проверить, осталось ли обязательство или условие открытым.",
    "change": "Проверить изменение и его актуальность для технической дельты.",
    "npc": "Проверить контекст персонажа и связь с предстоящей сценой.",
    "conflict": "Сопоставить два источника и более поздние события; противоречие пока не доказано.",
}

def _pair(ident):
    m = TURN.fullmatch(str(ident))
    if not m:
        raise ValueError("turn ID")
    return int(m[1]), int(m[2])

def _json(path):
    if path.stat().st_size > 262144:
        raise ValueError("JSON size")
    return json.loads(path.read_text(encoding="utf-8"))

def _dump(path, value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

def _archive(root, ident):
    session, _ = _pair(ident)
    path = root / "archive" / "turns" / f"s{session:02}" / f"{ident}.md"
    if path.stat().st_size > 262144:
        raise ValueError("archive size")
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    if not text.startswith(f"# Ход \x60{ident}\x60\n"):
        raise ValueError("archive identity")
    _, sep, gm = text.partition("\n## Ведущий\n")
    if not sep or not gm.strip():
        raise ValueError("no visible scene")
    return gm.strip(), hashlib.sha256(raw).hexdigest()

def _within(live, old, limit):
    a,b = _pair(live),_pair(old)
    return a[0]==b[0] and 0<=a[1]-b[1]<=limit

def _read_receipt(root):
    try:
        return _json(root/SIDE)
    except (OSError,ValueError,TypeError):
        return None

def _checkpoint(receipt):
    try:
        return _pair(receipt["checkpoint"])
    except (ValueError,KeyError,TypeError):
        return (-1,-1)

def _valid_pack(pack):
    return isinstance(pack,dict) and not pack.get("fold_errors") and not pack.get("state_errors")

def _recent(anchor, count):
    session, num = _pair(anchor)
    return [f"s{session:02}.text.{i:03}" for i in range(num,max(0,num-count),-1)]

def _excerpt(gm, terms):
    """Choose one continuous, source-verifiable window near relevant or pending material."""
    paragraphs = list(re.finditer(r"[^\n]+", gm))
    if not paragraphs:
        raise ValueError("empty passage")
    def score(m):
        words = set(WORD.findall(m.group().lower()))
        return (3 * bool(PENDING.search(m.group())) + len(words & terms), m.end())
    best = max(paragraphs,key=score)
    # Include the target paragraph and nearby context, bounded in bytes.
    start = max(0, best.start()-100)
    start = gm.rfind("\n",0,start)+1 if start else 0
    # Long paragraphs: center on relevant marker, not arbitrary archive tail.
    if len(gm[start:best.end()].encode()) > EXCERPT_BYTES:
        start = best.start()
    chunk = gm[start:].encode()[:EXCERPT_BYTES].decode("utf-8",errors="ignore")
    end = start+len(chunk)
    last_nl = chunk.rfind("\n")
    if end < len(gm) and last_nl >= 160 and start+last_nl >= best.start():
        end = start+last_nl
    return start,end

def _semantic(root, anchor, query, excluded):
    # Reuse the current E5 index. No alternate embedding model, no secrets.
    try:
        from . import meaning
        rows = meaning.search(root,query,limit=24,allow=lambda ident:
            bool(TURN.fullmatch(ident)) and _pair(ident)<=_pair(anchor) and ident not in excluded)
        return [ident for ident,_ in (rows or [])]
    except (OSError,ValueError,TypeError,RuntimeError,ImportError):
        return []

def prepare(root, message):
    root=Path(root)
    prefix="shiki: "
    if not isinstance(message,str) or not message.startswith(prefix):
        return None
    checkpoint=message[len(prefix):].strip()
    if not TURN.fullmatch(checkpoint) or not q.due(checkpoint):
        return None
    n=_json(root/"recovery/NEXT.json")
    if not _valid_pack(n) or not _within(n.get("cursor"),checkpoint,START_LAG):
        return None
    if _checkpoint(_read_receipt(root))>=_pair(checkpoint):
        return None
    anchor=n["cursor"]
    recent=_recent(anchor,8)
    loaded={}
    def load(ident):
        if ident not in loaded:
            loaded[ident]=_archive(root,ident)
        return loaded[ident]
    # Query uses only already played GM passages. Include open commitments from recent scenes.
    query_parts=[]
    for ident in recent[:4]:
        try:
            gm,_=load(ident)
            query_parts.append(gm[-600:] if ident==anchor else "\n".join(
                line for line in gm.splitlines() if PENDING.search(line))[-400:])
        except (OSError,ValueError):
            continue
    query="\n".join(query_parts)[:1800]
    terms=set(WORD.findall(query.lower()))
    routes=(n.get("source_routes") or {}).get("turns",{})
    routes=[i for i in routes if TURN.fullmatch(i) and _pair(i)<=_pair(anchor) and i not in recent[:2]]
    sources, hashes, ranges, selected={}, {}, {}, {}
    def add(ident, why):
        if ident in sources or len(sources)>=MAX_SOURCES:
            return False
        try:
            gm,sha=load(ident)
            start,end=_excerpt(gm,terms)
            snippet=gm[start:end]
            if not snippet.strip():
                return False
        except (OSError,ValueError):
            return False
        sources[ident],hashes[ident],ranges[ident],selected[ident]=snippet,sha,[start,end],why
        return True
    for ident in recent[:2]:
        add(ident,"recent")
    # Reserve room for two actual semantic hits, rather than consuming all slots on recency.
    for ident in routes[:24]:
        if add(ident,"route"):
            break
    hits=0
    for ident in _semantic(root,anchor,query,set(sources)):
        if add(ident,"e5"):
            hits+=1
        if hits>=2 or len(sources)>=MAX_SOURCES:
            break
    for ident in recent[2:]+routes[:24]:
        add(ident,"recent_or_route")
    if anchor not in sources:
        return None
    return {"schema":REQUEST_SCHEMA,"checkpoint":checkpoint,"anchor":anchor,
            "source_hashes":hashes,"ranges":ranges,"selection":selected,
            "request":q.packet(anchor,sources,task="prepare")}

def seal(request, result):
    if request.get("schema")!=REQUEST_SCHEMA:
        raise ValueError("request schema")
    # An empty valid result is a legitimate abstention and prevents repeat work.
    if q.validate(request["request"],{"items":result["items"]}) != result:
        raise ValueError("unbound result")
    return {"schema":RECEIPT_SCHEMA,"checkpoint":request["checkpoint"],
            "anchor":request["anchor"],"source_hashes":request["source_hashes"],
            "ranges":request["ranges"],"selection":request["selection"],"advice":result}

def _validated(root, pack, receipt):
    try:
        if not _valid_pack(pack) or receipt.get("schema")!=RECEIPT_SCHEMA:
            return None
        anchor, checkpoint=receipt["anchor"],receipt["checkpoint"]
        if not q.due(checkpoint) or not _within(anchor,checkpoint,START_LAG):
            return None
        # Evidence can help in a subsequent location; never asserts current facts.
        if not _within(pack.get("cursor"),anchor,MAX_LAG):
            return None
        hashes,ranges,selection=receipt["source_hashes"],receipt["ranges"],receipt["selection"]
        if not isinstance(hashes,dict) or not 1<=len(hashes)<=MAX_SOURCES or anchor not in hashes:
            return None
        if set(ranges)!=set(hashes) or set(selection)!=set(hashes):
            return None
        sources={}
        for ident, expected in hashes.items():
            if _pair(ident)>_pair(anchor):
                return None
            gm,actual=_archive(root,ident)
            start,end=ranges[ident]
            if actual!=expected or type(start)!=int or type(end)!=int or not 0<=start<end<=len(gm):
                return None
            sources[ident]=gm[start:end]
            if len(sources[ident].encode())>EXCERPT_BYTES or selection[ident] not in ("recent","route","e5","recent_or_route"):
                return None
        request=q.packet(anchor,sources,task="prepare")
        result=receipt["advice"]
        if q.validate(request,{"items":result["items"]})!=result:
            return None
        return result["items"]
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return None

def advice_for_pack(root,pack):
    root=Path(root)
    receipt=_read_receipt(root)
    items=_validated(root,pack,receipt)
    if not items:
        return None
    return {"as_of":receipt["anchor"],"authority":"advisory_only",
            "selection":receipt["selection"],
            "items":[dict(item,note=LABELS[item["kind"]]) for item in items],"rule":RULE}

def can_publish(root,receipt):
    root=Path(root)
    current=_json(root/"recovery/NEXT.json")
    if _checkpoint(_read_receipt(root))>=_checkpoint(receipt):
        return False
    return _validated(root,current,receipt) is not None

def main():
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="command",required=True)
    p=sub.add_parser("prepare")
    p.add_argument("--state",type=Path,required=True)
    p.add_argument("--message",required=True)
    p.add_argument("--out",type=Path,required=True)
    p=sub.add_parser("run")
    p.add_argument("--request",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p=sub.add_parser("publish-check")
    p.add_argument("--state",type=Path,required=True)
    p.add_argument("--receipt",type=Path,required=True)
    args=parser.parse_args()
    try:
        if args.command=="prepare":
            packet=prepare(args.state,args.message)
            if packet:
                _dump(args.out,packet)
                print("ready; source selection:",list(packet["selection"].values()))
            else:
                print("skip")
            return 0
        if args.command=="run":
            request=_json(args.request)
            result=q.generate(request["request"])
            _dump(args.out,seal(request,result))
            print("validated advisory receipt; items:",len(result["items"]))
            return 0
        return 0 if can_publish(args.state,_json(args.receipt)) else 1
    except Exception as exc:
        print("Qwen helper skipped:",type(exc).__name__)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
