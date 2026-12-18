"""Peer consultation over the same read-only campaign snapshot.
No new service, permanent queues or consensus gates. Advice is not canon.
"""
from .agent_api import PeerQuestion, ProviderUnavailable, require
from .episode import ACTOR, ID, public_text
from .writer_memory import WriterMemory

ADVICE_PROMPT = """Ты участник сети NPR, коллега, а не начальник другого агента.
Ответь на вопрос в своей компетенции. Используй первоисточники, отличай факты
от трактовок. Новое художественное решение допустимо, но не превращай гипотезу
о прошлом в факт. Не придумывай волю Шики. Не утверждай и не отклоняй сцену,
не меняй мир, не пиши продолжение. При отсутствии данных обозначь неопределённость.
Ответ краткий, с ID первоисточников, которые действительно поддерживают ответ."""


class Network:
    def __init__(self, context, models, sources, *, gpt_answer="", legacy_keeper=False):
        self.ctx, self.models = context, models
        self.legacy_keeper = legacy_keeper
        self.memory = WriterMemory(context, sources)
        self.gpt_answer = gpt_answer

    def ask(self, sender, request):
        require(sender in ("gpt", "writer", "keeper"), "Unknown peer")
        require(isinstance(request, dict) and set(request) == {"target", "query", "turns", "actors"},
                "Invalid peer question")
        target = request["target"]
        require(target in {"gpt", "writer", "keeper"} - {sender}, "Unknown peer target")
        query = public_text(request["query"])
        require(len(query) <= 1200, "Question is not focused")
        # Advisory pointers are optional. A display name, malformed ID or a
        # provider's invented source must never become a file path or a fact.
        lookup = {"query": query}
        for field, pattern in (("turns", ID), ("actors", ACTOR)):
            require(isinstance(request[field], list), "Invalid question references")
            lookup[field] = [s for s in request[field] if isinstance(s, str) and pattern.fullmatch(s)]
        context = self.memory.lookup(lookup)
        if target == "keeper" and not self.legacy_keeper:
            return {"status": "answered", "from": "memory", "memory": context,
                    "rule": "Хранитель — GPT. Вот первоисточники, без удалённого проверяющего."}
        if target == "gpt":
            if self.gpt_answer:
                return {"status": "answered", "from": "gpt", "answer": self.gpt_answer,
                        "memory": context}
            raise PeerQuestion(sender, {"query": query, "turns": list(context["sources"]),
                                       "actors": list(context["cards"])})
        if sender == "gpt":
            # Standalone advice travels via a public response. Keep only the
            # public card projection, not author-only psychology.
            context["cards"] = {actor: {k: v for k, v in card.items()
                                        if k not in ("author_only_character", "relationship_to_shiki")}
                                for actor, card in context["cards"].items()}
        payload = {"question": query, "from": sender, "cursor": self.ctx.nxt["cursor"],
                   "sources": context["sources"], "cards": context["cards"],
                   "missing_turns": context["missing_turns"],
                   "individual_voice": context.get("individual_voice", {}),
                   "player_corrections": context.get("relevant_player_corrections", [])}
        try:
            answer = self.models.call(target, "advise", ADVICE_PROMPT, payload)
        except (ProviderUnavailable, ValueError, TypeError, KeyError):
            return {"status": "unavailable", "from": target, "memory": context,
                    "rule": "Продолжай по источникам, если достаточно. Не выдумывай неизвестное."}
        if not isinstance(answer, dict) or not isinstance(answer.get("answer"), str):
            return {"status": "unavailable", "from": target, "memory": context}
        refs = answer.get("sources")
        refs = [ref for ref in refs if isinstance(ref, str) and ref in context["sources"]] if isinstance(refs, list) else []
        return {"status": "answered", "from": target, "answer": answer["answer"],
                "uncertainty": answer.get("uncertainty", ""), "sources": refs, "memory": context,
                "rule": "Совет коллеги не меняет канон; проверяй по приложенным первоисточникам."}
