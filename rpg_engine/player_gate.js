(function () {
  "use strict";
  const roots = [];
  const constants = [];
  for (let n = 2; constants.length < 64; n++) {
    let prime = true;
    for (let k = 2; k * k <= n; k++) if (n % k === 0) { prime = false; break; }
    if (prime) {
      if (roots.length < 8) roots.push((Math.sqrt(n) % 1 * 2 ** 32) >>> 0);
      constants.push((Math.cbrt(n) % 1 * 2 ** 32) >>> 0);
    }
  }

  function digest(value) {
    const bytes = Array.from(encodeURIComponent(value).matchAll(/%([a-f0-9]{2})|(.)/gi),
      match => match[1] ? parseInt(match[1], 16) : match[2].charCodeAt(0));
    const bitLength = bytes.length * 8;
    bytes.push(128);
    while (bytes.length % 64 !== 56) bytes.push(0);
    for (let n = 7; n >= 0; n--) bytes.push(Math.floor(bitLength / 256 ** n) & 255);
    const hash = [...roots];
    const rotr = (word, bits) => (word >>> bits) | (word << (32 - bits));
    for (let start = 0; start < bytes.length; start += 64) {
      const words = new Uint32Array(64);
      for (let i = 0; i < 16; i++) {
        const offset = start + i * 4;
        words[i] = (bytes[offset] << 24) | (bytes[offset + 1] << 16)
          | (bytes[offset + 2] << 8) | bytes[offset + 3];
      }
      for (let i = 16; i < 64; i++) {
        const x = words[i - 15], y = words[i - 2];
        const low = rotr(x, 7) ^ rotr(x, 18) ^ (x >>> 3);
        const high = rotr(y, 17) ^ rotr(y, 19) ^ (y >>> 10);
        words[i] = words[i - 16] + low + words[i - 7] + high;
      }
      let [a, b, c, d, e, f, g, h] = hash;
      for (let i = 0; i < 64; i++) {
        const sumE = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const sumA = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const first = (h + sumE + ((e & f) ^ (~e & g)) + constants[i] + words[i]) | 0;
        const second = (sumA + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        [a, b, c, d, e, f, g, h] = [(first + second) | 0, a, b, c, (d + first) | 0, e, f, g];
      }
      [a, b, c, d, e, f, g, h].forEach((word, i) => { hash[i] = (hash[i] + word) >>> 0; });
    }
    return hash.map(word => word.toString(16).padStart(8, "0")).join("");
  }

  const litRefs = {"L1":"лицо прокуратора было грозно, но глаза тревожны","L2":"слышно было, как ворковали голуби","L3":"Гуров отрезал себе ломоть и стал есть не спеша.","L4":"неотвратимо глядел на своего сына","L5":"из этого воздуха прозрачный гражданин","R1":"В том-то и дело.","R2":"Я ведь на твою могилу ходила.","R3":"Сошлёшься на меня","R4":"Мисс Дойл преуменьшает","R5":"Я... Боже правый. Простите."};
  const litCriteria = ["voice","experience","dramaturgy","prose","continuity"];
  const litRequired = turn => {
    const m = /^s(\d+)\.text\.(\d+)$/.exec(String(turn?.id || ""));
    return !!m && (+m[1] === 44 && +m[2] >= 19 && +m[2] < 27)
      && !["ooc","technical","void"].includes(turn.kind);
  };
  function literary(turn) {
    if (!litRequired(turn)) return {ok:true,errors:[],exempt:true};
    const errors = [], raw = turn.gm, r = turn.coverage?.literary;
    if (typeof raw !== "string" || !raw.trim() || !r || r.mode !== "literary-v1")
      return {ok:false,errors:["LITERARY_GATE: отсутствует литературная редактура literary-v1"]};
    if (r.text_sha256 !== digest(raw)) errors.push("LITERARY_GATE: текст изменён после редакторской оценки");
    const visible = raw.replace(/\x60{3}[\s\S]*?\x60{3}/g,"").replace(/<(card|box|grid|row|col|caption|text|title|WritingBlock|AppBlock|escape)\b[^>]*>[\s\S]*?<\/\1>/gi,"")
      .replace(/^\s*\*\*Ход Шики\.\*\*\s*$/gm,"");
    const specific = s => typeof s === "string" && s.trim().length >= 16;
    const quote = q => typeof q === "string" && q.trim().length >= 8 && visible.includes(q) && !/[<>]/.test(q) && !/^\s*\*\*\d/.test(q);
    const ref = r.reference;
    if (!ref || !Object.hasOwn(litRefs,ref.id) || ref.excerpt !== litRefs[ref.id] || !specific(ref.application) || !quote(ref.quote))
      errors.push("LITERARY_GATE: нет конкретного референса и его применения в сцене");
    const checks = r.checks;
    if (!checks || typeof checks !== "object" || Array.isArray(checks) || Object.keys(checks).sort().join() !== [...litCriteria].sort().join())
      errors.push("LITERARY_GATE: неполный набор критериев");
    else {
      const reasons = new Set(), quotes = new Set();
      for (const key of litCriteria) {
        const c = checks[key];
        if (!c || c.ok !== true || !specific(c.reason) || !quote(c.quote))
          errors.push("LITERARY_GATE: отклонён или не обоснован критерий " + key);
        else { reasons.add(c.reason.trim().toLowerCase()); quotes.add(c.quote.trim()); }
      }
      if (reasons.size !== litCriteria.length || quotes.size < 2)
        errors.push("LITERARY_GATE: формальная одинаковая оценка вместо разных критериев");
    }
    return {ok:errors.length===0,errors};
  }

  // Match directives.validate_ops for new turns before CAS. Legacy coverage fixtures stay intact.
  function directiveErrors(turn) {
    const ops = turn?.d?.directive_ops;
    if (ops == null) return [];
    if (!Array.isArray(ops) || ops.some(x=>!x||typeof x!=="object"||Array.isArray(x)))
      return ["directive_ops: expected list of objects"];
    const norm=s=>String(s||"").trim().replace(/\s+/g," ");
    // JS \b is ASCII-oriented; use Unicode letter/number boundaries for Russian.
    const boundary="(?:(?<![\\p{L}\\p{N}_])(?=[\\p{L}\\p{N}_])|(?<=[\\p{L}\\p{N}_])(?![\\p{L}\\p{N}_]))";
    const rx=(s,flags="iu")=>new RegExp(s.replace(/\\b/g,boundary),flags);
    const permanent=rx("\\b(?:всегда|впредь|отныне|постоянно|до отмены|с этого момента|в каждом ходе|в каждой сцене|во всех сценах|на постоянной основе|новое постоянное правило)\\b");
    const cancel=rx("\\b(?:отмен[яи][\\p{L}\\p{N}_]*|отмена|сними|замени|заменяю|больше не действует)\\b");
    const one=rx("\\b(?:только сейчас|на этот ход|в этой сцене|один раз|перепиши|заново|выведи|покажи заново)\\b");
    const question=rx("^(?:мастеру\\s*[:,]?\\s*)?(?:а\\s+)?(?:как|почему|зачем|что|где|когда|кто|сколько|можешь ли)\\b");
    const head=rx("^\\s*(мастер[\\p{L}\\p{N}_]*|прошу\\b|перед тем как|учти\\b|не забы[\\p{L}\\p{N}_]+|сделай\\b|перепиши\\b|заново\\b|важно\\b|обязательно\\b|ooc\\b)");
    const line=rx("(мастеру\\s*:|перепиши|заново\\b|это важно|сделай так|оцени все|не теряй|не потеряй)");
    const text=turn.player, found=[];
    if(turn.kind==="ooc") found.push(norm(text.split(/по игре\s*:/i)[0]));
    else {
      for(const m of text.matchAll(/#([^#]+)#/g)){
        if(head.test(m[1])) found.push(m[1]);
        else {const h=/(?:^|[\s,;])мастеру?\s*:/i.exec(m[1]);if(h)found.push(m[1].slice(h.index).replace(/^[ ,;]+|[ ,;]+$/g,""));}
      }
      for(let s of text.replace(/#([^#]+)#/g," ").split(/[\n\r]+/)){
        const hit=line.exec(s);if(!hit)continue;
        if(s.includes("#")){
          let left=s.lastIndexOf("#",hit.index-1)+1;
          const matches=[...s.slice(0,hit.index+hit[0].length).matchAll(/(мастеру|прошу тебя|прошу|перепиши|сделай|учти)/gi)];
          if(matches.length)left=Math.max(left,matches[matches.length-1].index);
          const right=s.indexOf("#",hit.index);s=s.slice(left,right<0?undefined:right);
        }
        found.push(s.split(/по игре\s*:/i)[0]);
      }
    }
    const addressed=found.map(x=>turn.kind==="ooc"?norm(x):norm(x).replace(/^\s*мастеру\s*[:,]?\s*/i,"")).filter(x=>x.length>=8||turn.kind==="ooc");
    for(const op of ops){
      const k=op.op,quote=op.quote;
      if(!["add","revoke","replace"].includes(k)||typeof quote!=="string"||!quote.trim())return ["directive_ops: operation and verbatim quote required"];
      if(!text.includes(quote)||!addressed.some(x=>x.includes(norm(quote))))return ["directive_ops: quote is not in player GM address"];
      if(["revoke","replace"].includes(k)&&((typeof op.id!=="string"||!/^dir_[0-9a-f]{16}$/.test(op.id))||!cancel.test(quote)))return ["directive_ops: explicit cancellation and target ID required"];
      if(["add","replace"].includes(k)){
        if(typeof op.text!=="string"||!op.text.trim()||!quote.includes(op.text))return ["directive_ops: new text must be a verbatim part of quote"];
        if(!["general","shiki"].includes(Object.hasOwn(op,"scope")?op.scope:"shiki"))return ["directive_ops: invalid scope"];
        if(op.scope==="general"&&!rx("\\b(?:в любой игре|для всех игр|во всех кампаниях|общ[еи]е правил[\\p{L}\\p{N}_]*)\\b").test(quote))return ["directive_ops: general scope must be explicit"];
        if(k==="add"&&(!permanent.test(quote)||cancel.test(quote)||quote.includes("?")||question.test(quote)||one.test(quote)))return ["directive_ops: add requires explicit ongoing instruction, not question/one-shot"];
        if(k==="replace"&&(op.text.includes("?")||one.test(op.text)))return ["directive_ops: replacement cannot be a question/one-shot"];
      }
    }
    return [];
  }
  function reactionErrors(turn, previous) {
    const m=/^s(\d+)\.text\.(\d+)$/.exec(turn.id||"");
    if(!m || (+m[1]<45 || (+m[1]===45 && +m[2]<29)))return [];
    if(["ooc","technical","void"].includes(turn.kind))return turn.d?.fight?["REACTION_WINDOW: OOC не меняет бой"]:[];
    const d=turn.d||{}, f=d.fight||{}, rx=f.reaction||{}, op=rx.open, res=rx.resolve;
    const rolls=[...(d.rolls||[]),...(f.rolls||[])], tagged=rolls.filter(r=>r.reaction_id);
    const err=[], str=(x,n=500)=>typeof x==="string"&&x.trim().length>0&&x.length<=n;
    if(Boolean(previous)!==Boolean(res))err.push("REACTION_WINDOW: сначала разреши сохранённое окно");
    if(previous&&res){
      if(res.id!==previous.id||!["response","accept","prepared"].includes(res.mode)||!str(res.action)||f.start)err.push("REACTION_WINDOW: неверное разрешение окна");
      const a=new Map(previous.attacks.map(x=>[x.key,x])), seen=new Set();
      for(const r of tagged){
        const x=a.get(r.attack);
        if(!x||seen.has(r.attack)||r.reaction_id!==previous.id||r.by!==x.by||(r.vs??"shiki")!=="shiki"||r.skill!==x.skill||r.risk!==x.risk||r.kind==="world"||!str(r.vs_skill,40)||!Number.isInteger(r.value)||r.value<1||r.value>20||!Number.isInteger(r.cat)||r.cat<1||r.cat>7)err.push("REACTION_WINDOW: неверный бросок атаки");
        seen.add(r.attack);
      }
      for(const c of res.cancelled||[]){
        if(!a.has(c.attack)||seen.has(c.attack)||!str(c.reason)||!str(c.evidence,2000)||!(turn.gm||"").includes(c.evidence))err.push("REACTION_WINDOW: отмена без причины в сцене");
        seen.add(c.attack);
      }
      if(seen.size!==a.size||[...a.keys()].some(k=>!seen.has(k)))err.push("REACTION_WINDOW: не все угрозы разрешены");
    }else if(tagged.length)err.push("REACTION_WINDOW: бросок без открытого окна");
    for(const r of rolls){
      if(r.kind==="world"||!r.by||r.by==="shiki"||(r.vs??"shiki")!=="shiki"||r.reaction_id)continue;
      if(!["reflex","unavoidable","prepared","nonattack"].includes(r.reaction_mode)||!str(r.reaction_reason)||(r.reaction_mode==="reflex"&&(!str(r.vs_skill,40)||!Number.isInteger(r.value)||r.value<1||r.value>20||!Number.isInteger(r.cat)||r.cat<1||r.cat>7)))err.push("REACTION_WINDOW: бросок против Шики без окна или обоснованного исключения");
    }
    for(const w of f.wounds||[])if(w.reaction_id&&w.reaction_id!==previous?.id)err.push("REACTION_WINDOW: рана неразрешённой угрозы");
    if(op){
      if(op.id!==turn.id||f.end||!["perception","position","window"].every(k=>str(op[k]))||!Array.isArray(op.attacks)||!op.attacks.length||op.attacks.length>6)err.push("REACTION_WINDOW: неполное открытие");
      else if(new Set(op.attacks.map(a=>a.key)).size!==op.attacks.length||op.attacks.some(a=>a.by==="shiki"||!["key","by","skill","threat","risk"].every(k=>str(a[k],["key","by","skill"].includes(k)?80:500))))err.push("REACTION_WINDOW: неверная угроза");
      if((f.wounds||[]).some(w=>w.who==="shiki"&&!w.reaction_id))err.push("REACTION_WINDOW: преждевременная рана");
    }
    return err;
  }
  function playerGate(turn, previousWindow=null) {
  if(!turn||typeof turn.player!=="string")return {ok:false,errors:["Нет исходной заявки"]};
  const reactionIssues=reactionErrors(turn,previousWindow);if(reactionIssues.length)return {ok:false,errors:reactionIssues};
  const directiveCursor=/^s(\d+)\.text\.(\d+)$/.exec(String(turn.id||""));
  if(directiveCursor&&(+directiveCursor[1]>44||(+directiveCursor[1]===44&&+directiveCursor[2]>=44))){const errs=directiveErrors(turn);if(errs.length)return {ok:false,errors:errs};}
  if(["ooc","technical","void"].includes(turn.kind))return {ok:true,errors:[],exempt:true};
  if(typeof turn.gm!=="string"||!turn.gm.trim())return {ok:false,errors:["Пустая сцена"]};
  const lit = literary(turn); if (!lit.ok) return lit;
  let source=turn.player.replace(/^[ \t\r\n]*(?:(?:мастеру?|ooc|вне игры|режиссура|технически)(?:[ \t]|:|\r?\n)[\s\S]*?\r?\n[ \t]*)?по игре[ \t]*:[ \t]*/i,"");
  const oocCursor=/^s(\d+)\.text\.(\d+)$/.exec(String(turn.id||""));
  if(oocCursor && (+oocCursor[1]>44 || (+oocCursor[1]===44 && +oocCursor[2]>=30))){
    const tail=/[.!?…]\s+мастеру?\s*:/ig;
    for(const m of source.matchAll(tail)){
      if((source.slice(0,m.index).match(/#/g)||[]).length%2===0){source=source.slice(0,m.index+1);break;}
    }
  }
  const raw=turn.gm,errors=[],units=[];
  const sceneDelegation=/^(?:дальше по игре[ ,.!…]+пропиши эту сцену[ ,.!…]+можешь говорить за шики|дальше[ ,.!…]+можешь использовать право управлять речью шики)[.!…\s]*$/i.test(source.trim());
  // Exclude non-narrative UI, fenced code and hidden/checklist material.
  // Preserve offsets so evidence must be literal visible text.
  const mask=s=>s.replace(/[^\r\n]/g," ");
  const gm=raw.replace(/\x60{3}[\s\S]*?\x60{3}/g,mask)
    .replace(/<(card|box|grid|row|col|caption|text|title|WritingBlock|AppBlock|escape)\b[^>]*>[\s\S]*?<\/\1>/gi,mask);
  const words=s=>(s.toLowerCase().replace(/ё/g,"е").match(/[а-яa-z0-9]+/g)||[]);
  const pacing=/^(?:ну\s+)?(?:дальше(?:\s+по\s+(?:игре|сцене))?\s+до\s+(?:следующего\s+)?события(?:[,\s]+не\s*обязательно\s+сюжетного)?(?:[.!…]\s*ничего(?:\s+же)?\s+не\s+происходит(?:\s+как\s+такового)?)?|дальше(?: по (?:игре|сцене))?|далее|продолжай|продолжить|продолжи(?: игру)?|по игре|двигай (?:игру|сюжет)|ускорь(?: время)?|перемотай(?: время)?)[.!…\s]*$/i;
  const meta=/^(?:мастеру?|ooc|вне игры|режиссура|технически)(?:\s|:|$)/i;
  const metaTail=/(?:[,;]\s*|\s+)(?:мастеру?\s*:|а ты (?:видимо|снова|опять|забыл)|и тут ты не догада(?:ешься|ется)|в общем обыграй|не забывай(?: про| что)|но не в лоб)/i;
  function add(raw,type){
    let s=raw.trim();if(!s||!words(s).length||pacing.test(s)||meta.test(s))return;
    if(type==="action"){const m=metaTail.exec(s);if(m)s=s.slice(0,m.index).trim();}
    if(s&&words(s).length)units.push({type,source:s});
  }
  let at=0;
  for(const m of source.matchAll(/#[^#]*#/g)){add(source.slice(at,m.index),"speech");add(m[0].slice(1,-1),"action");at=m.index+m[0].length;}
  if(!sceneDelegation)add(source.slice(at),"speech");
  if((source.match(/#/g)||[]).length%2)errors.push("Незакрытый # в заявке");
  // Semantic mode deliberately verifies provenance and completeness, not synonym equivalence.
  // The literary editor checks meaning, facts, intent, negation, modality and agency.
  function semantic(){
    const cov=turn.coverage, rows=cov.units;
    // Unmarked natural-language action: explicit editorial classification, never rewrite player.
    const parts=(sceneDelegation?[]:units).map((u,i)=>u.type==="speech"&&rows?.[i]?.kind==="action"&&rows[i].source===u.source&&!/^[—–"«]/.test(u.source)?{...u,type:"action"}:u);
    const errs=errors.slice(), count=parts.filter(u=>u.type==="action").length;
    const result=()=>({ok:errs.length===0,errors:errs,units:parts,actions:count,mode:"semantic-v1"});
    const review=cov.review;
    const match=/^s(\d+)\.text\.(\d+)$/.exec(turn.id||"");
    const shared=!!match&&Number(match[1])===45&&Number(match[2])===24;
    const embodied=!!match&&(Number(match[1])>45||(Number(match[1])===45&&Number(match[2])>=25));
    if(!review||review.faithful!==true||(shared?review.character_consistent!==true:review.no_new_choices!==true)||typeof review.reason!=="string"||!review.reason.trim())errs.push("semantic-v1: нужна содержательная редакторская проверка смысла и субъектности");
    if(!Array.isArray(rows)||rows.length!==parts.length){errs.push("semantic-v1: требуется ровно "+parts.length+" свидетельств смысловых единиц");return result();}
    // One experimental shared-authorship turn: s45.024 only.
    // Evidence may be the world's interruption rather than a completed Shiki utterance.
    if(shared){
      for(let i=0;i<parts.length;i++){
        const u=parts[i],row=rows[i];
        if(!row||row.source!==u.source||typeof row.meaning!=="string"||!row.meaning.trim()||
           typeof row.evidence!=="string"||!row.evidence.trim()||!gm.includes(row.evidence)||/[<>]/.test(row.evidence)){
          errs.push("semantic-v1: нет точного источника, свидетельства или объяснения исхода: "+u.source);continue;
        }
        if(!["done","attempt","interrupted","reconsidered"].includes(row.outcome))
          errs.push("semantic-v1: намерение требует done/attempt/interrupted/reconsidered: "+u.source);
      }
      return result();
    }
    const actor=/^(?:Мугами[ \t]+)?Шики(?:[ \t,.:]|$)/;
    const named=/(?:^|[^а-яё])(?:Мугами[ \t]+)?Шики(?:$|[^а-яё])/i;
    const verb=/(?:сказал|ответил|добавил|спросил|заметил|проговорил|произ[н]?[её]с|уточнил|продолжил|повторил|пояснил|объяснил|признался|возразил|отозвался|прошептал|пробормотал|воскликнул|усмехнулся|рассмеялся|пошутил|попросил|согласился|буркнул|перебил|промолвил|улыбнулся)[ \t]+(?:Мугами[ \t]+)?Шики(?:$|[^а-яё])/i;
    const dialogue=line=>/^\s*\*\*Мугами Шики:\*\*\s*[—–-]/i.test(line)||(/^\s*[—–-]/.test(line)&&[...line.matchAll(/\*([^*\r\n]+)\*/g)].some(m=>named.test(m[1])&&(actor.test(m[1].trim())||verb.test(m[1]))))||[...line.matchAll(/^[ \t]*[—–-][ \t]*([^\r\n]+?)[ \t]+[—–-][ \t]+((?:[^*\r\n]*?)(?:сказал|ответил|добавил|спросил|заметил|проговорил|произ[н]?[её]с|уточнил|продолжил|повторил)[ \t]+(?:Мугами[ \t]+)?Шики(?:[, .!?]|$))/gi)].length>0;
    const lines=[...gm.matchAll(/[^\r\n]+/g)].filter(m=>m[0].trim()).map(m=>({start:m.index,end:m.index+m[0].length,text:m[0],speech:dialogue(m[0])}));
    const claimed=new Set();let last=-1;
    for(let i=0;i<parts.length;i++){
      const u=parts[i],row=rows[i];
      if(!row||row.source!==u.source||typeof row.evidence!=="string"||!row.evidence.trim()||typeof row.meaning!=="string"||!row.meaning.trim()){errs.push("semantic-v1: нет точного источника, свидетельства или смысловой сверки: "+u.source);continue;}
      const q=row.evidence,p=gm.indexOf(q,Math.max(0,last));
      if(p<0||/[<>]/.test(q)){errs.push("semantic-v1: свидетельство отсутствует в видимой сцене или нарушен порядок: "+u.source);continue;}
      const touched=lines.filter(l=>l.start<p+q.length&&l.end>p);
      const fullSpeech=touched.filter(l=>l.speech&&q.includes(l.text.trim()));
      if(embodied&&row.outcome==="interrupted"){
        // An external interruption may precede the first word or movement.
        for(const l of fullSpeech)if(u.type==="speech")claimed.add(l.start);
        last=p;continue;
      }
      if(embodied&&!["done","attempt"].includes(row.outcome))errs.push("semantic-v1: нужен исход done/attempt/interrupted: "+u.source);
      if(u.type==="speech"){
        if(!fullSpeech.length||touched.some(l=>!l.speech)){errs.push("semantic-v1: речь должна быть полной явно атрибутированной репликой Шики: "+u.source);continue;}
        for(const l of fullSpeech)claimed.add(l.start);
      }else{
        if(!touched.length||(!actor.test(q.trim())&&!fullSpeech.length)){errs.push("semantic-v1: действие должно принадлежать Шики в видимой прозе или его ремарке: "+u.source);continue;}
        if(!["done","attempt"].includes(row.outcome))errs.push("semantic-v1: действие требует done/attempt: "+u.source);
        if(row.outcome==="attempt"&&!/попыт|начал|потян|не смог|не успел|помеш|прерва|намерев|останов|не удалось|не вышло|преград|не дал|сорвал/i.test(q))errs.push("semantic-v1: попытка должна быть показана явно: "+u.source);
        if(/рассказыва|объясня|говор|отвеча|делегир|расскажи|объясни|перескаж|представля|прямой\s+речью\s+рассказ/i.test(u.source))for(const l of fullSpeech)claimed.add(l.start);
      }
      last=p;
    }
    if(!sceneDelegation&&lines.some(l=>l.speech&&!claimed.has(l.start)))errs.push("semantic-v1: есть неохваченная реплика Шики");
    return result();
  }
  if(turn.coverage?.mode==="semantic-v1")return semantic();
  if(turn.coverage?.mode!==undefined&&turn.coverage.mode!=="verbatim-v1")return {ok:false,errors:["Неизвестный режим PLAYER_GATE"]};
  const spoken=[],tags=[];
  const collect=(m,i)=>{if(!m[i])return;const begin=m.indices[i][0];for(const w of m[i].matchAll(/[а-яёa-z0-9]+/gi))spoken.push({w:words(w[0])[0],start:begin+w.index,end:begin+w.index+w[0].length});};
  for(const m of gm.matchAll(/^[ \t]*\*\*Мугами Шики:\*\*[ \t]*[—–-][ \t]*([^\r\n]*)/dgmi))collect(m,1);
  for(const m of gm.matchAll(/^[ \t]*[—–-][ \t]*([^\r\n]+?)[ \t]+[—–-][ \t]+(\*?(?:(?:тихо|спокойно|негромко|сдержанно|задумчиво|мягко|шутливо|смущ[её]нно|весело|серь[её]зно|устало|ласково|иронично|удивл[её]нно|сухо|резко|печально|радостно|неуверенно|несколько|немного|чуть|с[ \t]+(?:улыбкой|усмешкой|досадой|смешком|тревогой|шуткой|иронией|нежностью))[ \t]+)*(?:сказал|ответил|добавил|спросил|заметил|проговорил|произ[н]?[её]с|уточнил|продолжил|повторил)[ \t]+(?:Мугами[ \t]+)?Шики(?:,[ \t]+[^*\r\n—–]+)?\*?)[.!?]\*?(?:[ \t]+[—–-][ \t]*([^\r\n]+))?[ \t]*$/dgmi)){collect(m,1);collect(m,3);tags.push({start:m.indices[2][0],end:m.indices[2][1],speech:m.indices[1][0]});}
  spoken.sort((a,b)=>a.start-b.start);
  function eq(a,b){
    if(a===b)return true;
    if(a.length<5||b.length<5||Math.abs(a.length-b.length)>1)return false;
    let i=0;while(i<Math.min(a.length,b.length)&&a[i]===b[i])i++;
    if(a.length===b.length)return a.slice(i+1)===b.slice(i+1)||(a[i]===b[i+1]&&a[i+1]===b[i]&&a.slice(i+2)===b.slice(i+2));
    return a.length>b.length?a.slice(i+1)===b.slice(i):a.slice(i)===b.slice(i+1);
  }
  const stop=new Set("я мы и а но в во на с со к ко у из за от до по о об для же ли бы не что чтобы вот там тут это его ее их себя сам себе мне меня ему ей них еще уже потом далее дальше немного что-то как который которая котором кстати сейчас ну пожалуйста мастер если".split(" "));
  const variants=[["иду","идет","идти","пош","прош","направ","двин","отправ","шаг"],["выхож","выход","вышел","вышла","выхржу"],["целую","целует","целова","поцелов"],["подхож","подош","приблиз"],["отхож","отош","отступ"],["возвращ","верну"],["саж","сел","присел"],["вста","подня"],["бер","взя"],["даю","дает","дал","дать","пода","переда"],["срыв","сорв"],["протяг","протян","подал","передал"],["отда","отдал","передал"],["смеш","усмех","хмык","рассме"],["шутк","шутл"],["прохож","прош","проход"],["смотр","гля","взгляд"],["осматр","осмотр","обслед"],["рассматр","рассмотр","разгля"],["кива","кив"],["снима","сня"],["надева","надел"],["пью","выпил","глот"],["говор","сказ","произн"],["спраш","спрос"],["ищу","ищет","искал","искать","поиск"],["жду","ждет","ждал","дождал","ожида"],["чита","проч"],["откры","распах"],["закры","затвор"],["лож","полож","улож"],["леч","исцел","восстанов"],["меч","клин","дзанпакто"],["тринадцат","xiii"],["трет","треть","iii"]];
  const anchor=(a,b)=>a===b||eq(a,b)||(Math.min(a.length,b.length)>=4&&a.slice(0,4)===b.slice(0,4))||variants.some(g=>g.some(x=>a.startsWith(x))&&g.some(x=>b.startsWith(x)));
  const rows=turn.coverage?.actions, count=units.filter(u=>u.type==="action").length;
  if((count||rows!==undefined)&&(!Array.isArray(rows)||rows.length!==count))errors.push("coverage.actions: требуется ровно "+count+" свидетельств действий");
  let cursor=0,ai=0,si=0;
  for(const u of units){
    if(u.type==="speech"){
      const expected=words(u.source);
      if(spoken[si]&&spoken[si].start<cursor){errors.push("Речь Шики переставлена: "+u.source);continue;}
      if(expected.some((w,k)=>!spoken[si+k]||(w!==spoken[si+k].w&&!(k>0&&expected[k-1]==="по"&&w==="возвращению"&&spoken[si+k].w==="возвращении"))))errors.push("Речь Шики отсутствует, изменена или нарушен порядок: "+u.source);
      else{si+=expected.length;cursor=spoken[si-1].end;}
    }else{
      const row=Array.isArray(rows)?rows[ai]:null;ai++;
      if(!row||row.source!==u.source||typeof row.evidence!=="string"||!row.evidence.trim()){errors.push("Нет точного свидетельства действия: "+u.source);continue;}
      const q=row.evidence,p=gm.indexOf(q,cursor);
      if(p<0){errors.push("Действие отсутствует в видимой сцене или не в порядке: "+u.source);continue;}
      const ls=gm.lastIndexOf("\n",p-1)+1,le=gm.indexOf("\n",p),line=gm.slice(ls,le<0?gm.length:le);
      const inline=tags.find(t=>p>=t.start&&p+q.length<=t.end&&/(?:^|[^а-яё])Шики(?:$|[^а-яё])/i.test(q));
      const manner=/^(?:с (?:шуткой|смешком|улыбкой|усмешкой|досадой|тревогой|иронией|нежностью)|(?:несколько |немного |чуть )?(?:шутливо|смущенно|смущённо|серьезно|серьёзно|тихо|спокойно|мягко|задумчиво|устало|негромко|резко|весело|ласково))$/i.test(u.source);
      const pre=inline&&manner&&spoken[si]&&spoken[si].start===inline.speech&&cursor<=inline.speech;
      if((!inline&&(/^\s*(?:\*|#|>|<|—|–|-|\[)/.test(line)||!/^(?:Мугами\s+)?Шики(?:\s|[,.:])/.test(q.trim())))||/[<>]/.test(q)){
        errors.push("Действие должно быть явным поступком Шики в прозе: "+u.source);continue;
      }
      const srcWords=words(u.source),shown=words(q);
      const wanted=srcWords.filter(w=>w.length>=3&&!stop.has(w));
      const neg=srcWords.some(w=>w==="не"||w==="без");
      if(neg&&!shown.some(w=>w==="не"||w==="без"))errors.push("Утрачено отрицание действия: "+u.source);
      if(!neg&&row.outcome==="done"&&shown.some(w=>w==="не")&&wanted.some(w=>shown.some((v,i)=>anchor(w,v)&&shown[i-1]==="не")))
        errors.push("Действие отрицается в сцене: "+u.source);
      // The first meaningful source verb or action noun must occur near Shiki,
      // not merely in another character's later sentence.
      if(wanted.length&&!(inline?shown:shown.slice(1,9)).some(v=>anchor(wanted[0],v)))
        errors.push("Не показан собственный поступок Шики: "+u.source);
      const lost=wanted.filter(w=>!shown.some(v=>anchor(w,v)));
      if(lost.length)errors.push("Действие не покрыто по признакам "+lost.join(", ")+": "+u.source);
      if(!["done","attempt"].includes(row.outcome))errors.push("Действие: outcome done/attempt обязателен");
      if(row.outcome==="attempt"&&!/(попыт|начал|потян|не смог|не успел|помеш|прерва|намерев|останов)/i.test(q))errors.push("Прерванное действие не показано как попытка: "+u.source);
      if(!pre)cursor=p+q.length;
    }
  }
  if(si<spoken.length&&!sceneDelegation&&!units.some(u=>u.type==="action"&&/(рассказыва|объясня|говор|отвеча|делегир|расскажи|объясни|перескаж|представля|прямой\s+речью\s+рассказ)/i.test(u.source)))errors.push("У Шики появилась незаявленная речь");
  return {ok:errors.length===0,errors,units,actions:count};
  }
  playerGate.directiveErrors = directiveErrors;
  playerGate.digest = digest;
  playerGate.literary = literary;
  return playerGate;
})()
