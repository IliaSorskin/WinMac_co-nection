"""Очистка реплик от идентифицирующих данных через локальную Ollama (S6).

Порядок обработки одной реплики:
1. Детерминированные правила находят телефоны, почту, номера документов.
2. Модель qwen3:4b возвращает JSON со списком найденных подстрок и их типом.
3. Ответ проверяется по схеме; принимаются только подстроки, точно
   присутствующие в тексте. Числа с единицами измерения, дозировки и
   длительности модель скрыть не может.
4. Пересекающиеся диапазоны объединяются, каждое значение получает стабильную
   метку в пределах сеанса: [ИМЯ_1], [ТЕЛЕФОН_2]…

Любая ошибка (сеть, тайм-аут, неверная схема) → AnonymizerError; вызывающий код
скрывает реплику, не публикуя исходный текст."""
from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field

LABELS = {
    "NAME": "ИМЯ", "ADDRESS": "АДРЕС", "PHONE": "ТЕЛЕФОН", "EMAIL": "ПОЧТА",
    "DOCUMENT": "ДОКУМЕНТ", "BIRTHDATE": "ДАТА_РОЖДЕНИЯ", "ORGANIZATION": "ОРГАНИЗАЦИЯ",
}
TYPES = tuple(LABELS)

SCHEMA = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "type": {"type": "string", "enum": list(TYPES)}},
                "required": ["text", "type"],
            },
        }
    },
    "required": ["entities"],
}

SYSTEM_PROMPT = """Ты — фильтр персональных данных в расшифровке медицинской консультации.
Найди в реплике фрагменты, по которым можно установить личность человека:
NAME — имена, фамилии, отчества людей (не названия лекарств и болезней);
ADDRESS — адреса, улицы, дома, квартиры, населённые пункты проживания;
PHONE — номера телефонов; EMAIL — адреса почты;
DOCUMENT — номера паспортов, полисов, СНИЛС, медицинских карт и других документов;
BIRTHDATE — даты рождения и возраст в связке с датой рождения;
ORGANIZATION — места работы и учёбы, по которым можно узнать человека.
НЕ отмечай: симптомы, диагнозы, лекарства, дозировки, числа с единицами измерения,
длительность («три дня», «две недели»), время приёма, должности без названия места.
Каждый фрагмент копируй из реплики дословно, без изменений.
Ответ строго в JSON: {"entities":[{"text":"...","type":"NAME"}]}. Если ничего нет — {"entities":[]}."""

# Детерминированные правила
RULES = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")),
    ("DOCUMENT", re.compile(r"(?<!\d)\d{3}-\d{3}-\d{3}[ -]\d{2}(?!\d)")),          # СНИЛС
    ("DOCUMENT", re.compile(r"(?<!\d)\d{4}\s?№?\s?\d{6}(?!\d)")),                   # паспорт
    ("DOCUMENT", re.compile(r"(?<!\d)\d{16}(?!\d)")),                                # полис ОМС
]

# Фрагменты, которые нельзя скрывать: дозировки, измерения, длительности.
PROTECTED = re.compile(
    r"^\s*(?:\d+(?:[.,]\d+)?|один|одна|две|два|три|четыре|пять|шесть|семь|восемь|девять|десять|"
    r"полтора|пол|несколько)\s*(?:мг|мкг|г|грамм\w*|мл|л|ед|единиц\w*|таблет\w*|капсул\w*|капел\w*|"
    r"раз\w*|дн\w*|день|недел\w*|месяц\w*|год\w*|лет|час\w*|ч|мин\w*|сек\w*|%|°|градус\w*|мм)\b.*$",
    re.IGNORECASE,
)


class AnonymizerError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class LabelBook:
    """Метки, стабильные в пределах одного сеанса (epoch)."""
    labels: dict = field(default_factory=dict)
    counters: dict = field(default_factory=dict)

    def label(self, kind: str, value: str) -> str:
        key = (kind, re.sub(r"\s+", " ", value.strip().lower()))
        if key not in self.labels:
            n = self.counters.get(kind, 0) + 1
            self.counters[kind] = n
            self.labels[key] = f"[{LABELS[kind]}_{n}]"
        return self.labels[key]


def rule_spans(text: str) -> list[tuple[int, int, str]]:
    spans = []
    for kind, rx in RULES:
        for m in rx.finditer(text):
            spans.append((m.start(), m.end(), kind))
    return spans


def validate_response(raw: str, text: str) -> list[tuple[int, int, str]]:
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as e:
        raise AnonymizerError("bad_json") from e
    if not isinstance(data, dict) or not isinstance(data.get("entities"), list):
        raise AnonymizerError("bad_schema")
    spans: list[tuple[int, int, str]] = []
    for ent in data["entities"]:
        if not isinstance(ent, dict):
            raise AnonymizerError("bad_schema")
        value, kind = ent.get("text"), ent.get("type")
        if not isinstance(value, str) or kind not in TYPES:
            raise AnonymizerError("bad_schema")
        value = value.strip()
        if not value:
            continue
        if PROTECTED.match(value):
            continue  # дозировки и длительности не скрываем
        found = False
        start = 0
        while True:
            i = text.find(value, start)
            if i < 0:
                break
            found = True
            spans.append((i, i + len(value), kind))
            start = i + len(value)
        if not found:
            # подстрока отсутствует точно: игнорируем (модель исказила фрагмент)
            continue
    return spans


def merge_spans(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    spans = sorted(spans, key=lambda s: (s[0], -(s[1] - s[0])))
    merged: list[list] = []
    for s, e, k in spans:
        if merged and s < merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1][1] = e
            continue
        merged.append([s, e, k])
    return [(s, e, k) for s, e, k in merged]


def apply_spans(text: str, spans: list[tuple[int, int, str]], book: LabelBook) -> str:
    out = []
    pos = 0
    for s, e, k in merge_spans(spans):
        out.append(text[pos:s])
        out.append(book.label(k, text[s:e]))
        pos = e
    out.append(text[pos:])
    return "".join(out)


class OllamaAnonymizer:
    def __init__(self, cfg: dict):
        self.url = cfg["ollama_url"].rstrip("/")
        self.model = cfg["model"]
        self.timeout = float(cfg.get("timeout_seconds", 30))
        self.temperature = float(cfg.get("temperature", 0.0))
        self.status = "unknown"
        self.error = ""

    def _post(self, path: str, body: dict | None, timeout: float) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec: только 127.0.0.1
            return json.loads(r.read().decode())

    async def check(self) -> None:
        try:
            tags = await asyncio.to_thread(self._post, "/api/tags", None, 3.0)
            names = {m.get("name", "") for m in tags.get("models", [])}
            if not any(n == self.model or n.startswith(self.model + ":") or n.split(":")[0] == self.model
                       for n in names) and self.model not in names:
                self.status, self.error = "unavailable", f"В Ollama нет модели {self.model}"
                return
            self.status, self.error = "ready", ""
        except Exception as e:
            self.status, self.error = "unavailable", f"Ollama недоступна ({type(e).__name__})"

    def _ask(self, text: str) -> str:
        body = {
            "model": self.model, "stream": False, "think": False, "format": SCHEMA,
            "options": {"temperature": self.temperature},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": "Реплика: " + text}],
        }
        try:
            resp = self._post("/api/chat", body, self.timeout)
        except urllib.error.URLError as e:
            raise AnonymizerError("ollama_unreachable") from e
        except TimeoutError as e:
            raise AnonymizerError("timeout") from e
        except Exception as e:
            raise AnonymizerError("ollama_error") from e
        content = (resp.get("message") or {}).get("content")
        if not isinstance(content, str):
            raise AnonymizerError("bad_schema")
        return content

    async def clean(self, text: str, book: LabelBook) -> str:
        spans = rule_spans(text)
        raw = await asyncio.to_thread(self._ask, text)
        spans += validate_response(raw, text)
        return apply_spans(text, spans, book)


class RulesOnlyAnonymizer:
    """Только детерминированные правила. Для тестов; в работе не используется,
    потому что не скрывает имена и адреса."""

    synthetic = True
    status = "ready"
    error = ""

    async def check(self) -> None:
        return None

    async def clean(self, text: str, book: LabelBook) -> str:
        return apply_spans(text, rule_spans(text), book)


class ScriptedAnonymizer:
    """Тестовый: ответ модели задаётся функцией text -> raw JSON | исключение."""

    synthetic = True
    status = "ready"
    error = ""

    def __init__(self, responder):
        self.responder = responder

    async def check(self) -> None:
        return None

    async def clean(self, text: str, book: LabelBook) -> str:
        raw = self.responder(text)
        if isinstance(raw, Exception):
            raise raw
        spans = rule_spans(text) + validate_response(raw, text)
        return apply_spans(text, spans, book)
