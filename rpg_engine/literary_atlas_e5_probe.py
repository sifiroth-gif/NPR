"""Real E5 smoke/diagnostic over public literary annotations only.

No source books, game state, API keys or private SQLite are read. The result
does not certify full-corpus recall; use literary_atlas_eval for that locally.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from . import meaning, literary_atlas as atlas
from .literary_atlas_eval import CASES

DIM = 384


def verify_model(folder):
    folder = Path(folder)
    stamp = json.loads((folder / "MODEL.json").read_text(encoding="utf-8"))
    if stamp.get("repo") != meaning.REPO or stamp.get("revision") != meaning.REVISION:
        raise ValueError("Unexpected model revision")
    for name in meaning.FILES:
        path = folder / name
        sha = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                sha.update(block)
        if sha.hexdigest() != stamp["sha256"][name] or path.stat().st_size != stamp["sizes"][name]:
            raise ValueError("Model file failed integrity check: " + name)
    return stamp


def probe(path, enc):
    import numpy as np
    raw = Path(path).read_bytes()
    obj = json.loads(raw)
    if obj.get("schema") != "npr-literary-atlas/1":
        raise ValueError("Unknown atlas schema")
    rows = []
    for source, info in obj["sources"].items():
        kind = "fiction" if source in atlas.BOOKS else "science" if source in atlas.PAPERS else info.get("kind")
        if kind not in ("fiction", "science"):
            raise ValueError("Unknown source: " + source)
        for entry in info["entries"]:
            rows.append((source, kind, entry["title"], entry["note"]))
    if not rows:
        raise ValueError("Empty annotation set")
    matrix = np.asarray(enc([meaning.PASSAGE + atlas.normalize(t+" "+n) for _,_,t,n in rows]), dtype=np.float32)
    queries = np.asarray(enc([meaning.QUERY + q for q,_,_ in CASES]), dtype=np.float32)
    if matrix.shape != (len(rows), DIM) or queries.shape != (len(CASES), DIM):
        raise ValueError("Unexpected embedding dimensions")
    for vectors in (matrix, queries):
        if not np.isfinite(vectors).all() or not np.allclose(np.linalg.norm(vectors,axis=1),1,atol=1e-4):
            raise ValueError("Nonfinite or non-normalized embeddings")
    if float(np.linalg.norm(queries[0]-queries[1])) < 1e-4:
        raise ValueError("Encoder returned indistinguishable test queries")
    results = []
    for qvec,(query,target,kind) in zip(queries,CASES,strict=True):
        eligible = [i for i,r in enumerate(rows) if r[1]==kind]
        if not any(target.casefold() in rows[i][2].casefold() for i in eligible):
            raise ValueError("Missing benchmark target: "+target)
        ranked = sorted(eligible,key=lambda i:(-float(matrix[i]@qvec),rows[i][0],rows[i][2]))
        rank = next(i for i,j in enumerate(ranked,1) if target.casefold() in rows[j][2].casefold())
        results.append({"query":query,"target":target,"kind":kind,"rank":rank,
            "top":[{"source":rows[i][0],"title":rows[i][2],"cosine":round(float(matrix[i]@qvec),5)} for i in ranked[:3]]})
    return {"schema":"npr-literary-e5-probe/1","model":meaning.MODEL_ID,
        "atlas_sha256":hashlib.sha256(raw).hexdigest(),"dimension":DIM,
        "annotations":len(rows),"queries":len(results),
        "top_1":sum(x["rank"]<=1 for x in results),"top_3":sum(x["rank"]<=3 for x in results),
        "top_8":sum(x["rank"]<=8 for x in results),"results":results,
        "scope":"Public curated annotations only. Real E5 inference, not original-text or prose-quality validation."}


def main():
    import os
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--atlas",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    folder=os.environ.get(meaning.ENV)
    if not folder:
        p.error(meaning.ENV+" must point to the existing model")
    verify_model(folder)
    enc=meaning.encoder()
    if enc is None:
        p.error("E5 runtime unavailable")
    report=probe(args.atlas,enc)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k!="results"},ensure_ascii=False))


if __name__=="__main__":
    main()
