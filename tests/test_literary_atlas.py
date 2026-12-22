import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from rpg_engine import literary_atlas as a

class LiteraryAtlasTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/'book.txt'
        self.body='Глава 1\n\n'+('Обычный день. Солнечный свет и теплый дом.\n'*65)+'Глава 2\n\nОпытный врач вернулся к работе.\nОн помог товарищу.\n'
        self.path.write_text(self.body,encoding='utf-8')
        self.atlas=self.root/'atlas.json'
        self.write_atlas()
        self.db=a.open_db(self.root/'library.sqlite'); self.addCleanup(self.db.close)
        self.build()
    def write_atlas(self):
        lines=self.body.splitlines(); start=lines.index('Глава 2')+1
        self.atlas.write_text(json.dumps({'schema':'npr-literary-atlas/1','sources':{'book':{'sha':a.digest(self.path.read_bytes()),'entries':[{'lines':[start,len(lines)],'title':'Профессиональная идентичность','note':'Компетентность, возвращение к работе и помощь близкому.'}]}}},ensure_ascii=False),encoding='utf-8')
    def build(self):
        with patch.object(a,'BOOKS',('book',)),patch.object(a,'PAPERS',()): return a.build(self.db,self.root,self.atlas)
    def test_coverage(self):
        r=a.status(self.db); self.assertEqual(r['integrity'],'ok'); self.assertTrue(r['sources'][0]['covered']); self.assertEqual(r['sources'][0]['counts']['atlas'],1)
    def test_original_and_context(self):
        hits=a.search(self.db,'профессиональная компетентность'); self.assertEqual(hits[0]['channel'],'atlas')
        r=a.read(self.db,hits[0]['id'],0); self.assertEqual(r['text'],self.body[r['start']:r['end']]); self.assertIn('вернулся к работе',r['text'])
        self.assertIn('Солнечный свет',a.read(self.db,r['id'],3000)['text'])
    def test_scope_and_query(self):
        self.assertEqual(a.search(self.db,'врач','science'),[]); self.assertIsInstance(a.search(self.db,'" AND * врач'),list)
    def test_incremental_and_stale(self):
        first=a.search(self.db,'компетентность')[0]['id']; a.pin(self.db,'scene',[first]); self.assertEqual(a.active(self.db,'scene',0)['results'][0]['id'],first)
        self.assertEqual(self.build()['atlas_entries'],1)
        self.body+='Еще один день.\n'; self.path.write_text(self.body,encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'Stale'): self.build()
        self.assertEqual(a.active(self.db,'scene',0)['results'][0]['id'],first)
        self.write_atlas(); self.build(); self.assertEqual(a.active(self.db,'scene',0)['stale'],[first])
    def test_e5_adapter(self):
        self.assertEqual(a.vectorize(self.db,None,'fake')['status'],'unavailable')
        def enc(texts): return [[1.,0.] if 'компетентность' in t.casefold() else [0.,1.] for t in texts]
        total=a.status(self.db)['chunks']; self.assertEqual(a.vectorize(self.db,enc,'fake')['encoded'],total)
        self.assertEqual(a.vectorize(self.db,enc,'fake')['encoded'],0)
        self.assertEqual(a.search(self.db,'компетентность',enc=enc,model='fake')[0]['channel'],'atlas')
    def test_channels(self):
        query='врач компетентность'
        self.assertTrue(a.search(self.db,query,channel='text'))
        self.assertTrue(a.search(self.db,query,channel='atlas'))
        for channel in ('text','atlas'):
            self.assertTrue(all(x['channel']==channel for x in a.search(self.db,query,channel=channel)))
        def enc(texts): return [[1.,1.] for t in texts]
        a.vectorize(self.db,enc,'fake')
        for channel in ('text','atlas'):
            self.assertTrue(all(x['channel']==channel for x in a.search(self.db,query,enc=enc,model='fake',channel=channel)))
        with self.assertRaises(ValueError): a.search(self.db,query,channel='unknown')
    def test_budget_resume(self):
        def enc(texts): return [[1.,2.] for t in texts]
        total=a.status(self.db)['chunks']
        self.assertGreater(total,2)
        self.assertEqual(a.vectorize(self.db,enc,'fake',budget=0),{'status':'partial','encoded':0,'remaining':total})
        self.assertEqual(a.vectorize(self.db,enc,'fake',budget=2),{'status':'partial','encoded':2,'remaining':total-2})
        self.assertEqual(a.vectorize(self.db,enc,'fake'),{'status':'ready','encoded':total-2,'remaining':0})
        with self.assertRaises(ValueError): a.vectorize(self.db,enc,'fake',budget=-1)
    def test_annotation_update_preserves_unchanged_vectors(self):
        def enc(texts): return [[1.,2.] for t in texts]
        a.vectorize(self.db,enc,'fake')
        total=a.status(self.db)['chunks']
        before={r['id']:r['vec'] for r in self.db.execute('SELECT * FROM vectors')}
        data=json.loads(self.atlas.read_text())
        entries=data['sources']['book']['entries']
        entries.append({'lines':[1,3],'title':'Другое наблюдение','note':'Свет и дом.'})
        self.atlas.write_text(json.dumps(data),encoding='utf-8'); self.build()
        self.assertEqual({r['id']:r['vec'] for r in self.db.execute('SELECT * FROM vectors')},before)
        self.assertEqual(a.vectorize(self.db,enc,'fake')['encoded'],1)
        entries[0]['note']='Измененное описание.'
        self.atlas.write_text(json.dumps(data),encoding='utf-8'); self.build()
        self.assertEqual(a.status(self.db)['vectors']['fake'],total)
        self.assertEqual(a.vectorize(self.db,enc,'fake')['encoded'],1)
    def test_partial_semantic_is_opt_in(self):
        import struct
        first=self.db.execute("SELECT id FROM chunks WHERE channel='text' ORDER BY id LIMIT 1").fetchone()[0]
        with self.db:
            self.db.execute('INSERT INTO vectors VALUES (?,?,?)',(first,'fake',struct.pack('<2f',1.,0.)))
        coverage=a.semantic_coverage(self.db,'fiction','fake','text')['text']
        self.assertEqual(coverage['ready'],1); self.assertGreater(coverage['total'],1)
        calls=[]
        def enc(texts):
            calls.extend(texts); return [[1.,0.] for t in texts]
        a.search(self.db,'врач',enc=enc,model='fake',channel='text')
        self.assertEqual(calls,[])
        a.search(self.db,'врач',enc=enc,model='fake',channel='text',allow_partial=True)
        self.assertEqual(calls,['query: врач'])
    def test_pdf_bounds(self):
        self.assertEqual(a.bounds('one\fsecond\f',{'pages':[2,2]}),(4,11))

if __name__=='__main__': unittest.main()
