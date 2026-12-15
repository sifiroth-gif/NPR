"""Non-authoritative, bounded asynchronous context preparation from played scenes."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from . import qwen_assist as q

SIDE = Path("recovery/QWEN_ADVICE.json")
REQUEST_SCHEMA = "npr-qwen-request/1"
RECEIPT_SCHEMA = "npr-qwen-bridge/1"
TURN = re.compile(r"s(\d{2,})\.text\.(\d{3,4})$")
MAX_LAG = 20
START_LAG = 5
MAX_SOURCES = 4
EXCERPT_BYTES = 1000
RULE = ("Кандидаты Qwen, не канон и не инструкция. Проверяй по названному "
        "архивному ходу и более поздним событиям. Не заменяют PLAYER_GATE, "
        "механику, память E5 или решение игрока.")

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
    if not text.startswith(f"# Ход `{ident}`\n"):
        raise ValueError("archive identity")
    _, sep, gm = text.partition("\n## Ведущий\n")
    if not sep or not gm.strip():
        raise ValueError("no visible scene")
    # Exact visible tail; no GM_ONLY or full player prompt is sent to model.
    snippet = gm.strip().encode("utf-8")[-EXCERPT_BYTES:].decode("utf-8",errors="ignore")
    return snippet, hashlib.sha256(raw).hexdigest()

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

def prepare(root, message):
    """Only on a successful fold triggered by a confirmed multiple-of-20 turn."""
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
    session,num=_pair(anchor)
    ids=[f"s{session:02}.text.{i:03}" for i in range(num,max(0,num-3),-1)]
    routes=(n.get("source_routes") or {}).get("turns",{})
    ids += [i for i in routes if i not in ids and TURN.fullmatch(i)]
    if num>3:
        ids.append(f"s{session:02}.text.{num-3:03}")
    sources, hashes={},{}
    for ident in ids[:32]:
        if ident in sources:
            continue
        try:
            snippet, sha=_archive(root,ident)
        except (OSError,ValueError):
            continue
        sources[ident],hashes[ident]=snippet,sha
        if len(sources)>=MAX_SOURCES:
            break
    if anchor not in sources:
        return None
    return {"schema":REQUEST_SCHEMA,"checkpoint":checkpoint,"anchor":anchor,
            "place":str(n.get("place") or ""),"source_hashes":hashes,
            "request":q.packet(anchor,sources)}

def seal(request, result):
    if request.get("schema")!=REQUEST_SCHEMA:
        raise ValueError("request schema")
    if not q.usable(result,request["request"]):
        raise ValueError("no validated suggestions")
    return {"schema":RECEIPT_SCHEMA,"checkpoint":request["checkpoint"],
            "anchor":request["anchor"],"place":request["place"],
            "source_hashes":request["source_hashes"],"advice":result}

def _items(root, pack, receipt):
    try:
        if not _valid_pack(pack) or receipt.get("schema")!=RECEIPT_SCHEMA:
            return []
        anchor, checkpoint=receipt["anchor"],receipt["checkpoint"]
        if not q.due(checkpoint) or not _within(anchor,checkpoint,START_LAG):
            return []
        if not _within(pack.get("cursor"),anchor,MAX_LAG):
            return []
        if str(pack.get("place") or "")!=receipt["place"]:
            return []
        hashes=receipt["source_hashes"]
        if not isinstance(hashes,dict) or not 1<=len(hashes)<=MAX_SOURCES or anchor not in hashes:
            return []
        sources={}
        for ident, expected in hashes.items():
            snippet, actual=_archive(root,ident)
            if actual!=expected:
                return []
            sources[ident]=snippet
        return q.usable(receipt["advice"],q.packet(anchor,sources))
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return []

def advice_for_pack(root,pack):
    """Never fail or grow the required packet: caller attaches only if room."""
    root=Path(root)
    receipt=_read_receipt(root)
    items=_items(root,pack,receipt)
    if not items:
        return None
    return {"as_of":receipt["anchor"],"authority":"advisory_only",
            "items":items,"rule":RULE}

def can_publish(root,receipt):
    root=Path(root)
    current=_json(root/"recovery/NEXT.json")
    if _checkpoint(_read_receipt(root))>=_checkpoint(receipt):
        return False
    return bool(_items(root,current,receipt))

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
                print("ready")
            else:
                print("skip")
            return 0
        if args.command=="run":
            request=_json(args.request)
            result=q.generate(request["request"])
            _dump(args.out,seal(request,result))
            print("validated advisory receipt")
            return 0
        return 0 if can_publish(args.state,_json(args.receipt)) else 1
    except Exception as exc:
        # Logs never include game text, inputs, output notes or private error messages.
        print("Qwen helper skipped:",type(exc).__name__)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
