"""Private literary retrieval, independent of campaign state. Python 3.10+.
Build from local project files; reuse the optional E5 encoder in meaning.py.
"""
from __future__ import annotations
import argparse, hashlib, json, math, re, sqlite3, struct, subprocess
from pathlib import Path

BOOKS = ('dostoevsky_bratya_karamazovy','tolkien_01_khraniteli','tolkien_02_dve_bashni',
 'tolkien_03_vozvrashchenie_korolya','tolkien_silmarillion_bobyr','lovecraft_sobranie_sochineniy',
 'andreev_red_laughter_collection','mccarthy_blood_meridian','bakker_01_darkness_that_comes_before',
 'bakker_02_warrior_prophet','bakker_03_thousandfold_thought','ligotti_noctuary_teatro_grottesco')
PAPERS = ('dramaturgiya-televizionnogo-syuzheta','tochki-narusheniya-ravnovesiya-v-dinamike-syuzheta-filma-i-ih-struktura',
 'stsenariy-filma-kak-model-dinamicheskogo-protsessa','televizionnaya-dramaturgiya-formatnyy-podhod',
 'priroda-konflikta-i-tipy-dramaticheskogo-deystviya-v-proizvedeniyah-bashkirskoy-dramaturgii',
 'voprosy-zhanrovoy-identifikatsii-romana-uzhasa',
 'poetika-saspensa-v-sovremennyh-psihologicheskih-trillerah-na-materiale-romanov-uchenik-2018-g-i-proval-2019-g-m-yurta-i-h-rusenfeldta',
 'yazykovye-sredstva-sozdaniya-saspensa-v-proizvedeniyah-zhanra-triller-i-sposoby-ih-aktualizatsii-na-materiale-romanov-angloyazychnyh-avtorov')
SCHEMA = '''CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY,kind TEXT,sha TEXT,text TEXT);
CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY,source TEXT,start INTEGER,end INTEGER,heading TEXT,channel TEXT,note TEXT);
CREATE INDEX IF NOT EXISTS chunk_source ON chunks(source);
CREATE INDEX IF NOT EXISTS lit_spans ON chunks(source,start,end) WHERE channel='atlas';
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(id UNINDEXED,body,notes, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS vectors(id TEXT PRIMARY KEY,model TEXT,vec BLOB);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS active(scope TEXT,pos INTEGER,id TEXT,PRIMARY KEY(scope,pos));'''
HEADING = re.compile(r'(?i)^(глава\s+|книга\s+|часть\s+|пролог\b|эпилог\b|отрывок\s+|[IVXLCDM]{1,6}\.?$|\d{1,2}\.\s+[А-ЯA-Z])')
STOP = set('как для что чтобы это который при через между его ее их они она оно быть или еще уже так над под без про чем где когда более менее такой такой-то'.split())

def digest(b): return hashlib.sha256(b).hexdigest()
def normalize(s): return ' '.join(s.casefold().replace('ё','е').split())
def spans(text, size=1300):
    """All characters covered, prefer newline/word boundaries; offsets are Unicode characters."""
    start=0; heading=''; pos=0; heads=[]
    lines=text.splitlines(keepends=True)
    toc=set()
    if text.lstrip().startswith('Содержание'):
        toc={normalize(x) for x in lines[:200] if 5<=len(x.strip())<=100 and x.lstrip()[0].isupper() and not x.rstrip().endswith(('.', '!', '?', ','))}
    for line in lines:
        if len(line.strip()) < 160 and (HEADING.match(line.strip()) or normalize(line) in toc): heads.append((pos,line.strip()))
        pos+=len(line)
    h=0
    while start<len(text):
        while h<len(heads) and heads[h][0]<=start: heading=heads[h][1]; h+=1
        end=min(start+size,len(text))
        boundary=h<len(heads) and start+200<=heads[h][0]<end
        if boundary: end=heads[h][0]
        if end<len(text) and not boundary:
            cut=max(text.rfind('\n',start+size//2,end),text.rfind(' ',start+size//2,end))
            if cut>start: end=cut+1
        yield start,end,heading
        start=end

def open_db(path):
    db=sqlite3.connect(path); db.row_factory=sqlite3.Row; db.executescript(SCHEMA); return db

def extract(path):
    raw=Path(path).read_bytes()
    body=(subprocess.check_output(['pdftotext','-enc','UTF-8',str(path),'-']).decode('utf-8')
          if Path(path).suffix=='.pdf' else raw.decode('utf-8-sig'))
    if not body.strip(): raise ValueError(f'No extracted text: {path}')
    return digest(raw),body

def bounds(body, entry):
    key='pages' if 'pages' in entry else 'lines'
    units=body.split('\f') if key=='pages' else body.splitlines(keepends=True)
    if key=='pages': units=[x+'\f' for x in units[:-1]]+([units[-1]] if units[-1] else [])
    a,b=entry[key]
    if not 1<=a<=b<=len(units): raise ValueError(f'Invalid {key}: {entry}')
    return sum(map(len,units[:a-1])),sum(map(len,units[:b]))

def build(db, root, atlas=None):
    annotations=json.loads(Path(atlas).read_text(encoding='utf-8')) if atlas else {'sources':{}}
    if atlas and annotations.get('schema')!='npr-literary-atlas/1': raise ValueError('Unknown atlas schema')
    stats={}; root=Path(root)
    inputs=[(kind,name,root/(name+ext)) for kind,names,ext in [('fiction',BOOKS,'.txt'),('science',PAPERS,'.pdf')] for name in names]
    # New works can be registered in the same manifest without changing Python.
    names={name for _,name,_ in inputs}
    for name,item in annotations['sources'].items():
        if name in names: continue
        if not re.fullmatch(r'[\w.-]+',name) or name in ('.','..') or item.get('kind') not in ('fiction','science'):
            raise ValueError(f'Invalid extra source: {name}')
        ext='.txt' if item['kind']=='fiction' else '.pdf'
        inputs.append((item['kind'],name,root/(name+ext)))
    # ChatGPT mounts the same originals with numbered filenames. SHA still required.
    files=list(root.iterdir())
    def locate(name,path):
        if path.is_file() or name not in annotations['sources']: return path
        found=[f for f in files if re.fullmatch(r'\d+-'+re.escape(path.name),f.name)]
        if len(found)>1: raise ValueError('Ambiguous input: '+name)
        return found[0] if found else path
    inputs=[(kind,n,locate(n,path)) for kind,n,path in inputs]
    missing=[p.name for _,_,p in inputs if not p.is_file()]
    if missing: raise FileNotFoundError('Missing: '+', '.join(missing))
    if set(annotations['sources'])-{n for _,n,_ in inputs}: raise ValueError('Unknown atlas source')
    with db:
        for kind,name,path in inputs:
            sha,body=extract(path); annotated=annotations['sources'].get(name,{})
            if annotated and annotated['sha']!=sha: raise ValueError(f'Stale annotation: {name}')
            entries=annotated.get('entries',[])
            indexed_entries=[{k:v for k,v in entry.items() if k in ('title','note','lines','pages')}
                             for entry in entries]
            signature=digest(json.dumps(['v3',sha,digest(body.encode()),indexed_entries],ensure_ascii=False,sort_keys=True).encode())
            previous=db.execute('SELECT value FROM meta WHERE key=?',(name,)).fetchone()
            if not previous or previous[0]!=signature or not db.execute(
                    "SELECT 1 FROM sources WHERE name=? AND kind=?",(name,kind)).fetchone():
                # Preserve vectors only when their exact encoder input stays unchanged.
                # Adding a literary annotation must not re-encode the entire book.
                cached={r['id']:(r['body'],r['notes'],r['model'],r['vec']) for r in db.execute(
                    'SELECT v.id,w.body,w.notes,v.model,v.vec FROM words w CROSS JOIN vectors v ON w.id=v.id CROSS JOIN chunks c ON c.id=v.id WHERE c.source=?',(name,))}
                for table in ('words','vectors'):
                    db.execute(f'DELETE FROM {table} WHERE id IN (SELECT id FROM chunks WHERE source=?)',(name,))
                db.execute('DELETE FROM chunks WHERE source=?',(name,))
                db.execute('INSERT OR REPLACE INTO sources VALUES (?,?,?,?)',(name,kind,sha,body))
                def add(start,end,heading,channel,note=''):
                    ident=f'{name}:{sha[:12]}:{channel}:{start}:{end}'
                    db.execute('INSERT INTO chunks VALUES (?,?,?,?,?,?,?)',(ident,name,start,end,heading,channel,note))
                    indexed=(normalize(heading+' '+body[start:end]) if channel=='text' else '',normalize(heading+' '+note) if channel=='atlas' else '')
                    db.execute('INSERT INTO words VALUES (?,?,?)',(ident,*indexed))
                    old=cached.get(ident)
                    if old is not None and old[:2]==indexed:
                        db.execute('INSERT INTO vectors VALUES (?,?,?)',(ident,old[2],old[3]))
                for start,end,heading in spans(body): add(start,end,heading,'text')
                for entry in entries:
                    a,b=bounds(body,entry); add(a,b,entry['title'],'atlas',entry['note'])
                db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(name,signature))
            stats[name]={r[0]:r[1] for r in db.execute('SELECT channel,count(*) FROM chunks WHERE source=? GROUP BY channel',(name,))}
    return {'sources':len(stats),'text_chunks':sum(x.get('text',0) for x in stats.values()),'atlas_entries':sum(x.get('atlas',0) for x in stats.values()),'per_source':stats}

def _encode_passages(enc, bodies):
    """Keep the original E5 path for normal inputs, including their batching.

    The pinned tokenizer exposes discarded tokens via overflowing. For longer
    inputs subdivide at word boundaries, with a passage prefix for every part.
    Pool normalized window vectors by the length of the original text.
    """
    tok = getattr(enc, 'tok', None)
    if tok is None:
        return enc(['passage: '+body for body in bodies])
    windows, owners = [], []

    def collect(i, text):
        value = 'passage: ' + text
        if not tok.encode(value).overflowing:
            windows.append(value)
            owners.append((i, len(text)))
            return
        mid = len(text)//2
        if not mid:
            raise ValueError('invalid tokenizer window')
        cut = text.rfind(' ', max(1, mid//2), mid+1)
        if cut < 1:
            cut = mid
        collect(i, text[:cut])
        collect(i, text[cut:])

    for i, body in enumerate(bodies):
        collect(i, body)
    vectors = enc(windows)
    if len(windows) == len(bodies):
        return vectors
    groups = [[] for _ in bodies]
    for (i, weight), vector in zip(owners, vectors, strict=True):
        groups[i].append((weight, vector))
    result = []
    for group in groups:
        if len(group) == 1:
            result.append(group[0][1])
            continue
        pooled = [sum(w*v[j] for w,v in group) for j in range(len(group[0][1]))]
        norm = math.hypot(*pooled)
        if not norm or not math.isfinite(norm):
            raise ValueError('invalid pooled embedding')
        result.append([x/norm for x in pooled])
    return result


def recheck_long(db, enc, model):
    """One-off migration for pre-windowing snapshots. Never discard an old vector on error."""
    if enc is None or not hasattr(enc, 'tok'):
        raise ValueError('E5 tokenizer required')
    checked = long = changed = 0
    rows = db.execute('SELECT w.id,w.body,w.notes,v.vec FROM words w JOIN vectors v ON v.id=w.id WHERE v.model=?',(model,))
    updates = []
    while batch := rows.fetchmany(128):
        bodies = [r['notes'] or r['body'] for r in batch]
        tokens = enc.tok.encode_batch(['passage: '+s for s in bodies])
        checked += len(batch)
        for r, body, item in zip(batch, bodies, tokens, strict=True):
            if not item.overflowing:
                continue
            long += 1
            vector = _encode_passages(enc, [body])[0]
            packed = struct.pack('<384f', *vector)
            if packed != r['vec']:
                updates.append((packed, r['id'], model, r['vec']))
    with db:
        for update in updates:
            changed += db.execute('UPDATE vectors SET vec=? WHERE id=? AND model=? AND vec=?',update).rowcount
        if changed != len(updates):
            raise ValueError('vector changed during migration')
    return {'checked':checked,'long':long,'changed':changed}


def vectorize(db, enc, model, batch=16, budget=None):
    if batch<1 or (budget is not None and budget<0): raise ValueError('invalid embedding budget')
    if enc is None: return {'status':'unavailable','encoded':0}
    if not model: raise ValueError('missing model id')
    count=0
    while budget is None or count<budget:
        step=batch if budget is None else min(batch,budget-count)
        rows=db.execute('SELECT w.id,w.body,w.notes FROM words w LEFT JOIN vectors v ON w.id=v.id AND v.model=? WHERE v.id IS NULL ORDER BY w.id LIMIT ?', (model,step)).fetchall()
        if not rows: break
        vectors=_encode_passages(enc,[r['notes'] or r['body'] for r in rows])
        with db:
            for r,v in zip(rows,vectors,strict=True):
                if len(v)==0 or not all(math.isfinite(x) for x in v): raise ValueError('invalid embedding')
                if model.startswith('intfloat/multilingual-e5-small@') and (
                        len(v)!=384 or abs(math.hypot(*v)-1)>1e-4):
                    raise ValueError('E5 dimension or normalization')
                db.execute('INSERT OR REPLACE INTO vectors VALUES (?,?,?)',(r['id'],model,struct.pack(f'<{len(v)}f',*v))); count+=1
    remaining=db.execute('SELECT count(*) FROM chunks c LEFT JOIN vectors v ON c.id=v.id AND v.model=? WHERE v.id IS NULL',(model,)).fetchone()[0]
    return {'status':'partial' if remaining else 'ready','encoded':count,'remaining':remaining}

def semantic_coverage(db, kind, model, channel=None):
    """Report separate coverage for original passages and authored annotations."""
    return {r[0]:{'total':r[1],'ready':r[2]} for r in db.execute(
        'SELECT c.channel,count(*),count(v.id) FROM chunks c JOIN sources s ON s.name=c.source LEFT JOIN vectors v ON c.id=v.id AND v.model=? WHERE s.kind=? AND (? IS NULL OR c.channel=?) GROUP BY c.channel',
        (model,kind,channel,channel))}

def search(db, query, kind='fiction', limit=8, enc=None, model=None, *, channel=None, allow_partial=False):
    if kind not in ('fiction','science') or not 1<=limit<=100 or channel not in (None,'text','atlas'): raise ValueError('invalid search scope')
    terms=[t for t in dict.fromkeys(re.findall(r'[^\W_]+',normalize(query))) if len(t)>2 and t not in STOP]
    if not terms: return []
    expr=' OR '.join('"'+(t[:-2] if len(t)>=6 else t)+'"*' for t in terms)
    scores={}
    def merge(ids, weight=1.0):
        for i,ident in enumerate(ids,1): scores[ident]=scores.get(ident,0)+weight/(60+i)
    for column in ('body','notes'):
        if channel is not None and channel!=('text' if column=='body' else 'atlas'): continue
        lex=db.execute('SELECT w.id FROM words w JOIN chunks c ON c.id=w.id JOIN sources s ON s.name=c.source WHERE words MATCH ? AND s.kind=? ORDER BY bm25(words),w.id LIMIT ?', (column+' : ('+expr+')',kind,max(100,limit*10)))
        merge((r[0] for r in lex),1.10 if column=='notes' else 1.0)
    coverage=semantic_coverage(db,kind,model,channel) if enc is not None and model else {}
    eligible={c for c,r in coverage.items() if r['ready'] and (allow_partial or r['ready']==r['total'])}
    if eligible:
        q=enc(['query: '+query])[0]; qnorm=math.sqrt(sum(x*x for x in q)) or 1
        semantic={'text':[],'atlas':[]}
        rows=[r for r in db.execute('SELECT v.id,v.vec,c.channel FROM vectors v JOIN chunks c ON c.id=v.id JOIN sources s ON s.name=c.source WHERE v.model=? AND s.kind=? AND (? IS NULL OR c.channel=?)',(model,kind,channel,channel)) if r[2] in eligible]
        if any(len(r[1])!=4*len(q) for r in rows): raise ValueError('embedding dimension mismatch')
        # NumPy is already installed with ONNX. Keep the scalar path for custom encoders.
        np=getattr(enc,'np',None)
        if np is not None and rows:
            mat=np.frombuffer(b''.join(r[1] for r in rows),dtype='<f4').reshape(len(rows),len(q))
            norms=np.linalg.norm(mat,axis=1)
            if not np.isfinite(norms).all() or not (norms>0).all(): raise ValueError('invalid vector')
            values=(mat @ np.asarray(q,dtype=np.float32))/(norms*qnorm)
            for r,score in zip(rows,values,strict=True): semantic[r[2]].append((float(score),r[0]))
        else:
            for r in rows:
                v=struct.unpack(f'<{len(q)}f',r[1])
                score=sum(a*b for a,b in zip(v,q))/((math.sqrt(sum(x*x for x in v)) or 1)*qnorm)
                semantic[r[2]].append((score,r[0]))
        for ranked in semantic.values(): merge(ident for _,ident in sorted(ranked,key=lambda x:(-x[0],x[1]))[:max(100,limit*10)])
    result=[]
    for ident,score in sorted(scores.items(),key=lambda x:(-x[1],x[0])):
        item=read(db,ident,context=0); item.pop('text'); item['score']=score
        if any(x['source']==item['source'] and x['start']<item['end']+1300 and item['start']<x['end']+1300 for x in result): continue
        result.append(item)
        if len(result)>=limit: break
    return result

def read(db, ident, context=3000):
    if not 0<=context<=50000: raise ValueError('invalid context')
    r=db.execute('SELECT c.*,s.sha,s.kind,s.text FROM chunks c JOIN sources s ON s.name=c.source WHERE c.id=?',(ident,)).fetchone()
    if r is None: raise KeyError(ident)
    body=r['text']; start=max(0,r['start']-context); end=min(len(body),r['end']+context)
    a=body.rfind('\n',max(0,start-1500),start); b=body.find('\n',end,min(len(body),end+1500))
    if context and a>=0: start=a+1
    if context and b>=0: end=b+1
    sep='\f' if r['kind']=='science' else '\n'; unit='page' if sep=='\f' else 'line'
    return {k:r[k] for k in ('id','source','sha','kind','start','end','heading','channel','note')} | {'context_start':start,'context_end':end,unit+'_start':body.count(sep,0,r['start'])+1,unit+'_end':body.count(sep,0,r['end']-1)+1,'text':body[start:end]}

def pin(db, scope, ids):
    if not scope.strip(): raise ValueError('Empty scene scope')
    for ident in ids: read(db,ident,context=0)
    with db:
        db.execute('DELETE FROM active WHERE scope=?',(scope,))
        db.executemany('INSERT INTO active VALUES (?,?,?)',((scope,i,x) for i,x in enumerate(dict.fromkeys(ids))))

def active(db,scope,context=3000):
    ids=[r[0] for r in db.execute('SELECT id FROM active WHERE scope=? ORDER BY pos',(scope,))]
    result=[]; stale=[]
    for ident in ids:
        try: result.append(read(db,ident,context))
        except KeyError: stale.append(ident)
    return {'results':result,'stale':stale}

def status(db):
    sources=[]; total=0
    for s in db.execute('SELECT name,kind,sha,length(text) AS chars FROM sources ORDER BY kind,name'):
        counts={r[0]:r[1] for r in db.execute('SELECT channel,count(*) FROM chunks WHERE source=? GROUP BY channel',(s['name'],))}
        pos=0; covered=True
        for row in db.execute("SELECT start,end FROM chunks WHERE source=? AND channel='text' ORDER BY start",(s['name'],)):
            if row[0]!=pos or row[1]<=pos: covered=False
            pos=row[1]
        total+=sum(counts.values()); sources.append(dict(s)|{'counts':counts,'covered':covered and pos==s['chars']})
    return {'sources':sources,'chunks':total,'vectors':{r[0]:r[1] for r in db.execute('SELECT model,count(*) FROM vectors GROUP BY model')},'integrity':db.execute('PRAGMA quick_check').fetchone()[0]}

def verify(db, model, *, dim=384, root=None):
    """Offline maintenance only. Check every FTS payload, passage and unit vector."""
    report=status(db)
    if not report['chunks'] or report['integrity']!='ok' or not all(s['covered'] for s in report['sources']):
        raise ValueError('incomplete source coverage or damaged SQLite')
    n=report['chunks']
    if any(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]!=n for table in ('words','vectors')):
        raise ValueError('incomplete or orphaned index')
    if db.execute('SELECT count(DISTINCT id) FROM words').fetchone()[0]!=n:
        raise ValueError('duplicate FTS id')
    # FTS5 checks its inverted index against its own content table.
    with db:
        db.execute("INSERT INTO words(words) VALUES ('integrity-check')")
    sources={r['name']:r for r in db.execute('SELECT * FROM sources')}
    if root is not None:
        files=list(Path(root).iterdir())
        for name,source in sources.items():
            filename=name+('.txt' if source['kind']=='fiction' else '.pdf')
            found=[p for p in files if re.fullmatch(r'(?:\d+-)?'+re.escape(filename),p.name)]
            if len(found)!=1 or extract(found[0])!=(source['sha'],source['text']):
                raise ValueError('original differs: '+name)
    fingerprint=hashlib.sha256()
    checked=0
    for r in db.execute('SELECT c.*,w.body,w.notes,v.vec FROM words w JOIN chunks c ON w.id=c.id JOIN vectors v ON c.id=v.id WHERE v.model=? ORDER BY c.id',(model,)):
        src=sources[r['source']]
        a,b,ch=r['start'],r['end'],r['channel']
        if not (0<=a<b<=len(src['text'])) or ch not in ('text','atlas') or r['id']!=f"{r['source']}:{src['sha'][:12]}:{ch}:{a}:{b}":
            raise ValueError('invalid passage id: '+r['id'])
        expected=normalize(r['heading']+' '+(src['text'][a:b] if ch=='text' else r['note']))
        if (r['body'],r['notes'])!=((expected,'') if ch=='text' else ('',expected)):
            raise ValueError('FTS input differs: '+r['id'])
        if len(r['vec'])!=4*dim: raise ValueError('invalid dimension: '+r['id'])
        norm=math.hypot(*struct.unpack(f'<{dim}f',r['vec']))
        if not math.isfinite(norm) or abs(norm-1)>1e-4: raise ValueError('invalid norm: '+r['id'])
        fingerprint.update(json.dumps([model,r['id'],expected],ensure_ascii=False).encode())
        fingerprint.update(r['vec'])
        checked+=1
    if checked!=n: raise ValueError('missing or wrong model, FTS id or vector')
    return {'verified':checked,'sources':len(sources),'originals_compared':root is not None,
            'model':model,'dimensions':dim,'sha256':fingerprint.hexdigest()}


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--db',required=True,type=Path); sub=p.add_subparsers(dest='command',required=True)
    b=sub.add_parser('build'); b.add_argument('root',type=Path); b.add_argument('--atlas',type=Path)
    e=sub.add_parser('embed'); e.add_argument('--budget',type=int); sub.add_parser('status'); s=sub.add_parser('search'); s.add_argument('query'); s.add_argument('--kind',choices=['fiction','science'],default='fiction'); s.add_argument('--limit',type=int,default=8); s.add_argument('--channel',choices=['all','text','atlas'],default='all'); s.add_argument('--allow-partial-semantic',action='store_true')
    s.add_argument('--lexical', action='store_true', help='Use FTS5 alone, even with E5 installed')
    r=sub.add_parser('read'); r.add_argument('id'); r.add_argument('--context',type=int,default=3000)
    pin_cmd=sub.add_parser('pin'); pin_cmd.add_argument('scope'); pin_cmd.add_argument('ids',nargs='*')
    a=sub.add_parser('active'); a.add_argument('scope'); a.add_argument('--context',type=int,default=3000)
    check=sub.add_parser('verify'); check.add_argument('--root',type=Path)
    sub.add_parser('recheck-long')
    from . import literary_graph
    literary_graph.arguments(sub)
    args=p.parse_args()
    if args.command!='build' and not args.db.is_file(): p.error('Build the index first')
    db=open_db(args.db)
    if args.command=='verify':
        from .meaning import MODEL_ID
        out=verify(db,MODEL_ID,root=args.root)
    elif args.command in ('link','explore'):
        out=literary_graph.command(db,args)
    elif args.command=='build': out=build(db,args.root,args.atlas)
    elif args.command=='status': out=status(db)
    elif args.command=='read': out=read(db,args.id,args.context)
    elif args.command=='pin': pin(db,args.scope,args.ids); out={'pinned':len(set(args.ids))}
    elif args.command=='active': out=active(db,args.scope,args.context)
    else:
        try:
            from . import meaning
            enc = None if getattr(args, 'lexical', False) else meaning.encoder()
            model = meaning.MODEL_ID
        except ImportError: enc=None; model=None
        if args.command=='recheck-long': out=recheck_long(db,enc,model)
        elif args.command=='embed': out=vectorize(db,enc,model,budget=args.budget)
        else:
            total=db.execute('SELECT count(*) FROM chunks').fetchone()[0]
            ready=db.execute('SELECT count(*) FROM vectors WHERE model=?',(model,)).fetchone()[0] if model else 0
            channel=None if args.channel=='all' else args.channel
            coverage=semantic_coverage(db,args.kind,model,channel)
            eligible_query=any(len(t)>2 and t not in STOP for t in re.findall(r'[^\W_]+',normalize(args.query)))
            used=[c for c,r in coverage.items() if eligible_query and enc is not None and r['ready'] and (args.allow_partial_semantic or r['ready']==r['total'])]
            complete=bool(coverage) and all(r['ready']==r['total'] for r in coverage.values())
            out={'mode':'hybrid' if used and complete else 'hybrid-limited' if used else 'lexical','vectors':ready,'chunks':total,'channel':args.channel,'coverage':coverage,'semantic_channels':used,'results':search(db,args.query,args.kind,args.limit,enc,model,channel=channel,allow_partial=args.allow_partial_semantic)}
    print(json.dumps(out,ensure_ascii=False,indent=2)); db.close()
if __name__=='__main__': main()
