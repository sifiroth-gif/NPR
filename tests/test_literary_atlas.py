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
    def test_pdf_bounds(self):
        self.assertEqual(a.bounds('one\fsecond\f',{'pages':[2,2]}),(4,11))

if __name__=='__main__': unittest.main()
