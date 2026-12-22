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
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--db',type=Path,required=True); p.add_argument('--hybrid',action='store_true'); args=p.parse_args()
    if not args.db.is_file(): p.error('Index not found')
    db=sqlite3.connect(args.db.resolve().as_uri()+'?mode=ro',uri=True); db.row_factory=sqlite3.Row
    try:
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

if __name__=='__main__': main()
