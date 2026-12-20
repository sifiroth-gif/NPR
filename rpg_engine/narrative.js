(function narrativeEngine() {
  "use strict";

  const MARK = /^[es][0-9]{2,3}$/;
  const CLUE = /^c[0-9]{2,3}$/;
  const AT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/;
  const CHANNELS = ["witness", "message", "document", "trace"];
  const PACING = /^(?:ну\s+)?(?:дальше(?: по игре)?|далее|продолжай|продолжи(?: игру)?|продолжить|по игре|двигай (?:игру|сюжет)|ускорь(?: время)?|перемотай(?: время)?)[.!…\s]*$/i;
  const TIME_SKIP = /^(?:ну\s+)?(?:дальше(?:\s+по\s+(?:игре|сцене))?\s+до\s+(?:следующего\s+)?события(?:[,\s]+не\s*обязательно\s+сюжетного)?(?:[.!…]\s*ничего(?:\s+же)?\s+не\s+происходит(?:\s+как\s+такового)?)?[.!…\s]*$|(?:перемотай|пропусти)(?:[.!…\s]|$)|ускорь(?:\s+время(?:[.!…,\s]|$)|[.!…\s]*$))/i;
  const isText = value => typeof value === "string" && Boolean(value.trim());
  const copy = value => JSON.parse(JSON.stringify(value));

  function require(condition, message) {
    if (!condition) throw new Error("Narrative Engine: " + message);
  }

  function moment(value) {
    return typeof value === "string" && AT.test(value)
      && !value.startsWith("0000-") && Number.isFinite(Date.parse(value + "Z"))
      && new Date(value + "Z").toISOString().slice(0, 19) === value;
  }

  // Code-mode V8 has neither Web Crypto nor Node. SHA-256 binds the exact
  // UTF-8 draft submitted to GitHub and can be verified by Python in the fold.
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

  function open(binding, file) {
    require(binding?.schema === "npr-narrative/1" && !binding.progress?.closed
      && file?.sha === binding.source.blob && digest(file.content) === binding.source.digest,
      "версия закрытой главы не совпала с NEXT");
    const plan = JSON.parse(file.content);
    require(plan?.schema === "npr-narrative-plan/1" && plan.id === binding.id && plan.after === binding.after
      && moment(plan.start) && Array.isArray(plan.events) && plan.events.length > 0 && plan.events.length <= 32
      && plan.actors && plan.signals && isText(plan.truth) && Object.keys(plan.sources || {}).length,
      "недействительный замысел главы");
    const signals = Object.keys(plan.signals);
    const events = plan.events.map(row => row?.id);
    const ids = new Set([...signals, ...events]);
    require(ids.size === signals.length + events.length && [...ids].every(id => MARK.test(id))
      && signals.every(id => id.startsWith("s")) && events.every(id => id.startsWith("e")),
      "повтор или неверный ID события");
    const clues = new Set();
    const validGuards = row => [row.needs, row.blocks].every(list => Array.isArray(list)
      && list.every(id => ids.has(id) && id !== row.id));
    for (const [id, signal] of Object.entries(plan.signals)) {
      require(isText(signal?.criterion) && ["player", "npc"].includes(signal.owner)
        && validGuards({id, ...signal}), "недействительное условие вмешательства");
    }
    for (const row of plan.events) {
      require(moment(row.at) && row.at >= plan.start && plan.actors[row.actor] && isText(row.change)
        && typeof row.terminal === "boolean" && Array.isArray(row.clues) && validGuards(row)
        && (row.interrupt === undefined || typeof row.interrupt === "boolean"),
        "недействительное событие главы");
      for (const clue of row.clues) {
        require(CLUE.test(clue?.id) && !clues.has(clue.id) && CHANNELS.includes(clue.channel)
          && isText(clue.access) && isText(clue.content), "недействительный канал свидетельства");
        clues.add(clue.id);
      }
    }
    const possible = new Set(signals);
    for (const row of plan.events) {
      require(row.needs.every(id => possible.has(id)), "событие зависит от более поздней записи или образует цикл");
      possible.add(row.id);
    }
    require(plan.events.filter(row => row.terminal).length >= 2, "глава требует нескольких развязок");
    return {basis: binding.source.blob, proof: binding.source.digest, content: file.content};
  }

  function read(opened) {
    require(digest(opened.content) === opened.proof, "замысел изменился после загрузки");
    return JSON.parse(opened.content);
  }

  function pace(player, skips = 0, ident = "") {
    const intent = String(player).trim().replace(/^#([^#]+)#$/, "$1").trim();
    const m = /^s(\d+)\.text\.(\d+)$/.exec(ident);
    const live = m && (+m[1] > 45 || (+m[1] === 45 && +m[2] >= 24));
    return (live ? TIME_SKIP : PACING).test(intent) ? {skip: true, mode: "compress", repeated: skips >= 1}
      : {skip: false, mode: "follow-scene", repeated: false};
  }

  function project(packet, receipts) {
    if (!receipts.length) return packet;
    const result = copy(packet);
    const chapter = result.narrative;
    require(chapter && !packet.fold_errors?.length && !packet.state_errors?.length
      && packet.lag_status?.write_allowed !== false, "нельзя проецировать заблокированный NEXT");
    const progress = chapter.progress;
    let {cursor, next_id: expected} = result;
    let at = result.lag.at;
    let reactionWindow = packet.reaction_window ?? packet.fight?.active?.reaction_window ?? null;
    let acknowledged = result.lag.recorded_turn === cursor;
    for (const {turn, sha} of receipts) {
      require(turn?.id === expected && turn.review?.predecessor === cursor && /^[a-f0-9]{40}$/.test(sha)
        && moment(turn.at) && turn.at >= at, "неполная цепочка подтверждённых TURN");
      if (turn.id === result.lag.recorded_turn && sha === packet.turn_file) acknowledged = true;
      if (["ooc", "technical", "void"].includes(turn.kind)) {
        require(turn.at === at && !turn.narrative, "технический ход изменил время главы");
      } else if (!progress.closed) {
        const row = turn.narrative;
        require(row?.basis === progress.basis && digest(turn.gm) === row.prose,
          "неподтверждённая квитанция главы");
        let last = at;
        for (const mark of row.marks) {
          require(MARK.test(mark.id) && !progress.marks[mark.id] && moment(mark.at)
            && last <= mark.at && mark.at <= turn.at, "повтор или нарушение времени главы");
          progress.marks[mark.id] = mark.at;
          last = mark.at;
        }
        for (const clue of row.seen) {
          require(CLUE.test(clue) && !progress.seen.includes(clue), "повтор свидетельства");
          progress.seen.push(clue);
        }
        progress.skips = row.skip ? Math.min(3, progress.skips + 1) : 0;
        progress.closed = row.closed;
      }
      const reaction = turn.d?.fight?.reaction;
      if (reaction?.resolve) {
        require(reaction.resolve.id === reactionWindow?.id, "окно реакции не совпало с подтверждённой цепочкой");
        reactionWindow = null;
      }
      if (reaction?.open) reactionWindow = reaction.open;
      at = turn.at;
      cursor = turn.id;
      const [session, , number] = cursor.split(".");
      expected = session + ".text." + String(Number(number) + 1).padStart(3, "0");
      result.turn_file = sha;
    }
    require(acknowledged, "TURN из NEXT отсутствует в подтверждённой цепочке");
    result.cursor = cursor;
    result.next_id = expected;
    result.lag = {at, recorded_turn: cursor};
    for (const field of ["dice", "chakra", "must", "must_ids", "must_pending", "due", "present", "fences", "news_offer", "scene_context", "story", "medical", "fight", "gemma_draft", "deepseek_advice", "qwen_advice", "reaction_window"])
      delete result[field];
    if (reactionWindow) result.reaction_window = copy(reactionWindow);
    if (progress.closed) delete result.narrative;
    return result;
  }

  function qualifies(mark, signal, packet, turn) {
    require(["certain", "rolled", "agreement"].includes(mark.mode) && isText(mark.basis),
      "вмешательство требует установленного результата и основания");
    if (mark.mode === "rolled") {
      const rows = [...(turn.d?.rolls || []), ...(turn.d?.fight?.rolls || [])];
      const row = rows[mark.roll];
      require(Number.isInteger(mark.roll) && packet.lag?.dice_for === turn.id
        && row && row.value === packet.dice?.[mark.roll] && Number.isInteger(row.cat) && row.cat >= 5,
        "вмешательство не подтверждено успешным броском текущего хода");
    }
    require(signal.owner !== "player" || Boolean(turn.player?.trim())
      && !pace(turn.player).skip && !pace(turn.player, 0, turn.id).skip,
      "перемотка не считается действием Шики");
  }

  function run(opened, packet, turn, interventions = []) {
    const active = packet.narrative;
    const plan = read(opened);
    const {basis, proof} = opened;
    const start = packet.lag?.at;
    require(active?.source?.blob === basis && active.source.digest === proof
      && active.progress?.basis === basis && !active.progress.closed
      && !packet.fold_errors?.length && !packet.state_errors?.length && packet.lag_status?.write_allowed !== false
      && moment(start) && start >= plan.start && moment(turn.at) && turn.at >= start
      && packet.cursor === turn.review?.predecessor && packet.next_id === turn.id,
      "курсор или время не совпали с подтверждённым ходом");
    const history = {...active.progress.marks};
    const seen = new Set(active.progress.seen);
    const marks = [], passed = [];
    const pending = interventions.map(mark => {
      const signal = plan.signals[mark.id];
      require(signal && !history[mark.id] && moment(mark.at) && start <= mark.at && mark.at <= turn.at,
        "неизвестное, повторное или несвоевременное вмешательство");
      qualifies(mark, signal, packet, turn);
      return mark;
    }).sort((left, right) => left.at.localeCompare(right.at));
    require(new Set(pending.map(mark => mark.id)).size === pending.length, "повтор вмешательства");
    let now = start;
    let closed = false;
    const allowed = row => row.needs.every(id => history[id]) && !row.blocks.some(id => history[id]);
    const record = (id, at) => { history[id] = at; marks.push({id, at}); now = at; };
    while (!closed) {
      const upcoming = plan.events.filter(row => !history[row.id] && row.at <= turn.at && allowed(row))
        .sort((left, right) => left.at.localeCompare(right.at))[0];
      const due = upcoming && (upcoming.at > now ? upcoming.at : now);
      const input = pending[0];
      if (upcoming && (!input || due <= input.at)) {
        record(upcoming.id, due);
        passed.push(upcoming);
        closed = upcoming.terminal;
      } else if (input) {
        require(allowed(plan.signals[input.id]), "причинные условия вмешательства не выполнены к сроку");
        pending.shift();
        record(input.id, input.at);
      } else {
        break;
      }
    }
    require(!pending.length, "вмешательство во время уже завершённой главы");
    const available = plan.events.filter(row => history[row.id]).flatMap(row => row.clues
      .filter(clue => !seen.has(clue.id)).map(clue => ({...clue, event: row.id, at: history[row.id]})));
    return {history, marks, closed, available, passed};
  }

  function perspective(opened, actor, progress) {
    const profile = read(opened).actors[actor];
    if (!profile) return null;
    const result = copy(profile);
    delete result.changes;
    // A profile changes only through an already recorded subjective turn.
    // Effects can target separate beliefs/relations without overwriting peers.
    for (const change of profile.changes || []) {
      if (!progress[change.after]) continue;
      for (const [field, value] of Object.entries(change.patch)) {
        result[field] = field === "beliefs" || field === "relations"
          ? {...result[field], ...value} : value;
      }
    }
    return result;
  }

  // Private, read-only comparison on the same horizon. Only explicit signals
  // are removed in the counterfactual. No new rolls, moves or time advances.
  function contrast(opened, packet, turn, world) {
    const changed = world.marks.some(mark => mark.id.startsWith("s"));
    const baseline = changed ? run(opened, packet, turn, []) : world;
    const eventTimes = run => new Map(run.passed.map(e => [e.id, run.history[e.id]]));
    const actual = eventTimes(world), otherwise = eventTimes(baseline);
    const difference = (left, right) => [...left.keys()].filter(id => !right.has(id));
    const enabled = (row, facts) => row.needs.every(id => facts[id]) && !row.blocks.some(id => facts[id]);
    const pending = changed && !world.closed && !baseline.closed ? read(opened).events
      .filter(row => !world.history[row.id] && !baseline.history[row.id]) : [];
    // Guard changes are only possibilities. A deadline or another intervention
    // may still prevent even a currently enabled event.
    const frontier = pending
      .filter(row => enabled(row, world.history) !== enabled(row, baseline.history))
      .map(row => ({id: row.id, enabled: enabled(row, world.history)}));
    return {
      occurredOnlyWith: difference(actual, otherwise),
      occurredOnlyWithout: difference(otherwise, actual),
      retimed: [...actual.keys()].filter(id => otherwise.has(id) && actual.get(id) !== otherwise.get(id))
        .map(id => ({id, at: actual.get(id), otherwise: otherwise.get(id)})),
      frontier,
      // Leads to inspect, never an assertion of perception or an automatic disclosure.
      routes: world.available.map(({event, id, channel}) => ({event, id, channel}))
    };
  }

  function lock(opened, packet, turn, decision, probe = false) {
    require(turn && !Object.hasOwn(turn, "gm") && !Object.hasOwn(turn, "coverage")
      && !Object.hasOwn(turn, "narrative") && isText(turn.player) && turn.d && isText(turn.place)
      && !["ooc", "technical", "void"].includes(turn.kind), "исход фиксируется до появления прозы");
    require(isText(decision?.result) && isText(decision?.cause) && isText(decision?.change)
      && Array.isArray(decision.acts) && decision.acts.every(isText)
      && Array.isArray(decision.disclosures), "не задан наблюдаемый исход хода");
    const world = run(opened, packet, turn, decision.interventions);
    if (world.closed && !probe) {
      for (const id of read(opened).plot || []) {
        require(isText(turn.d.plot?.[id]?.closed), "развязка должна закрыть действующий сюжетный узел " + id);
      }
    }
    const revealed = new Set();
    const observations = decision.disclosures.map(row => {
      const clue = world.available.find(item => item.id === row?.id);
      require(clue && !revealed.has(clue.id) && clue.channel === row.channel && isText(row.access),
        "нет наблюдаемого канала раскрытия или свидетельство уже показано");
      revealed.add(clue.id);
      return {id: clue.id, channel: clue.channel, access: row.access, content: clue.content};
    });
    const rhythm = pace(turn.player, packet.narrative.progress.skips, turn.id);
    const writer = {place: turn.place, at: turn.at, player: turn.player, result: decision.result,
      change: decision.change, acts: decision.acts, observations, rhythm};
    const reactionWindow = packet.reaction_window ?? packet.fight?.active?.reaction_window ?? null;
    const seed = JSON.stringify({turn, writer, reactionWindow, receipt: {basis: opened.basis, marks: world.marks,
      seen: [...revealed], skip: rhythm.skip, closed: world.closed}});
    return {writer: copy(writer), seed, seal: digest(seed),
      dramaturgy: contrast(opened, packet, turn, world),
      events: world.passed.map(row => ({id: row.id, at: world.history[row.id], interrupt: row.interrupt === true}))};
  }

  function submit(locked, draft, _legacy, playerGate) {
    require(locked?.seal === digest(locked.seed), "исход изменён после фиксации");
    const record = JSON.parse(locked.seed);
    require(isText(draft?.gm), "нет художественного текста");
    const prose = digest(draft.gm);
    for (const clue of record.writer.observations) {
      const quote = draft.evidence?.[clue.id];
      require(isText(quote) && draft.gm.includes(quote), "в прозе отсутствует допущенное свидетельство");
    }
    const turn = {...record.turn, gm: draft.gm,
      narrative: {...record.receipt, prose}};
    if (draft.coverage !== undefined) turn.coverage = draft.coverage;
    const verdict = playerGate(turn, record.reactionWindow);
    require(verdict.ok, verdict.errors.join("; "));
    return turn;
  }

  function explore(opened, packet, turn, interventions = []) {
    return contrast(opened, packet, turn, run(opened, packet, turn, interventions));
  }

  return {open, run, explore, perspective, pace, project, lock, submit, digest};
})
