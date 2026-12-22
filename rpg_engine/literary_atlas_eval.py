"""Opt-in retrieval diagnostics for the private literary corpus; not a prose gate."""
from __future__ import annotations
import argparse, json, sqlite3, time
from pathlib import Path
from . import literary_atlas as a

CASES = [
    ('человек возвращается к работе после изменения жизненных обстоятельств','Дома целения: Арагорн','fiction'),
    ('любовь при несовместимых убеждениях','Братья знакомятся','fiction'),
    ('горе выражено повседневными действиями семьи','Жизнь Василия','fiction'),
    ('совместное дело как способ пережить смерть товарища','погребальная лодка','fiction'),
    ('телесная слабость после сражения и помощь близкого','Мерри и Пипин','fiction'),
    ('обыкновенная вещь нарушает привычный порядок и возникает непостижимое','авторское эссе','fiction'),
    ('отличие свидетельства от интерпретации при расследовании','архив совпадений','fiction'),
    ('прошлое наставничества и конфликт веры','Пройас вспоминает','fiction'),
    ('профессиональная роль близкого человека неожиданно открывается','Эсменет наблюдает','fiction'),
    ('историческая глубина через материальные развалины','развалины древней','fiction'),
    ('внутреннее действие без внешнего события','Внешнее и внутреннее','science'),
    ('необратимое событие открытое будущее','нарушение равновесия','science'),
    ('человеческое достоинство бедняка и стыд за жестокость','Баргамот и Гараська','fiction'),
    ('возвращение радости ребёнку через игру и исследование','Петька на даче','fiction'),
    ('спасение близкого и воссоединение после разлуки','Башня Кирит-Унгол','fiction'),
    ('выздоровление и желание понять события вопреки опеке','Много встреч: разговор','fiction'),
    ('воздействие тембра на разных собеседников','Голос Сарумана','fiction'),
    ('забота о близком против свободы и правил общества','О Маэглине','fiction'),
    ('исследователь читает архитектуру чтобы восстановить историю цивилизации','Хребты безумия: история','fiction'),
    ('доверие другу и невозможность рассказать о пережитом','Ахкеймион и Ксинем','fiction'),
    ('обида привязанность месть и противоречивость выбора','Луковка: Грушенька','fiction'),
    ('гротеск разных голосов группы недовольной поездкой','Эта тень, эта тьма','fiction'),
]
RAW = [
    ('Золотинка Том Бомбадил','tolkien_01_khraniteli'),
    ('Бильбо Фродо Ривенделл','tolkien_01_khraniteli'),
    ('Сесватха Гнозис','bakker_03_thousandfold_thought'),
    ('Тонкая Гора','ligotti_noctuary_teatro_grottesco'),
    ('Мокрое Перхотин','dostoevsky_bratya_karamazovy'),
    ('Ктулху Рльех','lovecraft_sobranie_sochineniy'),
]

def evaluate(db, enc=None, model=None):
    results=[]; started=time.monotonic()
    for query,target,kind,channel in [(*c,None) for c in CASES]+[(q,t,'fiction','text') for q,t in RAW]:
        hits=a.search(db,query,kind,8,enc,model,channel=channel)
        assert all(x['kind']==kind and (channel is None or x['channel']==channel) for x in hits)
        key='source' if channel=='text' else 'heading'
        rank=next((i for i,x in enumerate(hits,1) if target.casefold() in x[key].casefold()),None)
        for hit in hits:
            r=a.read(db,hit['id'],3000)
            original=db.execute('SELECT substr(text,?,?) FROM sources WHERE name=?',
                (r['context_start']+1,r['context_end']-r['context_start'],r['source'])).fetchone()[0]
            assert r['text']==original, 'context differs from stored source'
        results.append({'query':query,'target':target,'kind':kind,'channel':channel or 'all','rank':rank,
            'first_three':[{'source':x['source'],'heading':x['heading'],'channel':x['channel']} for x in hits[:3]]})
    def summary(rows):
        return {'cases':len(rows),**{f'top_{k}':sum(x['rank'] is not None and x['rank']<=k for x in rows) for k in (1,3,8)}}
    return {'mode':'hybrid' if enc is not None else 'lexical','model':model,'curated':summary(results[:len(CASES)]),
        'original_only':summary(results[len(CASES):]),'context_exact':True,'seconds':round(time.monotonic()-started,3),'results':results,
        'limitation':'Hand-picked diagnostic cases; not an independent relevance benchmark or a measure of prose quality.'}

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--db',type=Path,required=True); p.add_argument('--hybrid',action='store_true')
    p.add_argument('--compare',action='store_true')
    p.add_argument('--baseline',type=Path)
    p.add_argument('--complete-v4',type=Path)
    args=p.parse_args()
    if not args.db.is_file(): p.error('Index not found')
    db=sqlite3.connect(args.db.resolve().as_uri()+'?mode=ro',uri=True); db.row_factory=sqlite3.Row
    try:
        if args.compare:
            from contextlib import ExitStack, closing
            from . import meaning
            enc=meaning.encoder()
            if enc is None: p.error('E5 required for comparison')
            with ExitStack() as stack:
                def load(path):
                    if path is None: return None
                    c=stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)))
                    c.row_factory=sqlite3.Row
                    return c
                print(json.dumps(compare(db,enc,meaning.MODEL_ID,load(args.baseline),load(args.complete_v4)),
                                 ensure_ascii=False,indent=2))
                return
        report={'lexical':evaluate(db)}
        if args.hybrid:
            try:
                from . import meaning
                enc=meaning.encoder(); model=meaning.MODEL_ID
            except ImportError:
                enc=None; model=None
            ready=db.execute('SELECT count(*) FROM vectors WHERE model=?',(model,)).fetchone()[0]
            total=db.execute('SELECT count(*) FROM chunks').fetchone()[0]
            if enc is not None and ready:
                report['hybrid']={'vectors':ready,'total':total,**evaluate(db,enc,model)}
            else: report['hybrid']={'status':'unavailable','vectors':ready,'total':total}
        print(json.dumps(report,ensure_ascii=False,indent=2))
    finally: db.close()




# Method questions, with no titles, proper names or targets. Calibration, not a held-out test.
TASKS = {
    "pressure": "Гнетущая атмосфера медленно входит в знакомую комнату, никто не называет тревогу",
    "values": "Нравственный конфликт между благодарностью спасителю и отказом признать его правоту",
    "loss": "Переживание утраты, тело умершего, последнее поручение и забота о живых",
    "kinship": "Семейная близость, смешное за общим столом и страх предстоящей разлуки",
    "joy": "Радость открытия, когда знакомая вещь вдруг становится понятной ребёнку",
    "inquiry": "Исследовательское приключение, проверка догадки о чужой истории по материальным следам",
    "scale": "Эпический конфликт народов меняет привычную географию и судьбу отдельного человека",
    "limit": "Космический ужас, наблюдаемые следы опровергают человеческое объяснение",
    "ensemble": "Ансамблевый диалог, несколько собеседников по-разному понимают одну просьбу",
    "combat": "Динамическая боевая сцена, удар меняет опору и возможность вмешаться товарищу",
    "s45": "Спасение одного помешало прийти на помощь другу, слабость изменила роли, радость встречи и вина",
    "s50": "Кому принадлежит право распорядиться останками друга, если память, долг и польза расходятся",
}


def compare(db, enc, model, base=None, complete=None):
    """Optional V4 / completed V4 / current / graph ablation, on private copies.

    Only locators leave the reader. Methods and quality require a human reading.
    """
    from . import literary_graph as graph
    def compact(row):
        return [row["source"], row["channel"], row["line_start"], row["line_end"], row["id"]]
    def stage(conn, q):
        return [compact(x) for x in a.search(conn, q, limit=4, enc=enc, model=model)]
    stages = {"v4": base, "complete_v4": complete, "current": db}
    result = {"coverage": {k: a.semantic_coverage(c, "fiction", model)
                           for k, c in stages.items() if c is not None}, "cases": {}}
    for key, query in TASKS.items():
        rec = {"query": query}
        for name, conn in stages.items():
            if conn is not None:
                rec[name] = stage(conn, query)
        nav = graph.explore(db, query, enc, model)
        rec["paths"] = [{k: p[k] for k in ("from", "to", "relation", "examples", "study")}
                        for p in nav["paths"]]
        rec["graph"] = [compact(a.read(db, e["id"], 0)) for e in list(nav["examples"].values())[:4]]
        rec["proposed"] = [p["id"] for p in nav["proposals"]]
        result["cases"][key] = rec
    for name in (*stages, "graph"):
        hits = [rec[name] for rec in result["cases"].values() if name in rec]
        if hits:
            result[name] = {"queries": len(hits), "slots": sum(map(len, hits)),
                            "unique_spans": len({r[-1] for rows in hits for r in rows}),
                            "titles": len({r[0] for rows in hits for r in rows}),
                            "original_channel": sum(r[1] == "text" for rows in hits for r in rows)}
    return result



if __name__=='__main__': main()
