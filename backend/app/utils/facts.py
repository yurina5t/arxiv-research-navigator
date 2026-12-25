"""Факты, которые нельзя менять при пересказе и переводе: числа, отрицания, названия.

Общие правила для проверки цитат и перевода таблицы. Спорный случай считаем расхождением:
лучше показать «не проверено» или оригинал, чем подтвердить изменённое значение.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from decimal import Decimal

_NUMBER = r"(?:\d[\d,]*(?:\.\d+)?|\.\d+)"
# цифры внутри названия (Qwen3, F1) — часть названия, а не отдельное число
_NUMBERS = re.compile(rf"(?<![\w.])(-?)({_NUMBER})(\s*%)?")
# минус стоит вплотную к числу и не после другого числа или слова: «10-20» и «top-5» — не минус
_NOT_MINUS = re.compile(r"(?<=[\w.%)])-|(?<=[\d%]\s)-|-(?![\d.])")
_PERCENT = re.compile(r"\s*(?:\bper\s?cents?\b|\bpercents?\b|\bпроцент\w*)", re.I)
_RANGE = re.compile(rf"({_NUMBER})\s*[-~–—]\s*({_NUMBER})\s*%")
_MINUS_WORD = re.compile(r"\b(?:minus|минус)\s+(?=[\d.])", re.I)
_VERSIONED_NAME = re.compile(r"[a-z]+\d+(?:\.\d+)?")
_WORDS = {
    word: str(value)
    for value, word in enumerate(
        "two three four five six seven eight nine ten eleven twelve".split(), start=2
    )
}
_NEGATION_EN = re.compile(
    r"\b(?:not|no|never|without|cannot|neither|nor|none|fail(?:s|ed)?)\b|n't\b", re.I
)
_NEGATION_RU = re.compile(r"\b(?:не|нет|ни|без|никогда|невозможно|нельзя|отсутств\w*)\b", re.I)
# по-русски отрицание законно появляется в «unsupervised» → «без учителя», «only» → «не только»
_NEGATION_LIKE_EN = re.compile(r"\b(?:un|in|im|non)[a-z-]{3,}|\b\w+(?:less|-free)\b|\b(?:lack\w*|only|rather|instead|out)\b", re.I)
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def _number(text: str) -> Decimal:
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")  # 1,200
    return Decimal(text.rstrip(",").replace(",", ".")).normalize()


def numbers(text: str, *, words: bool = False) -> Counter:
    """Числа со знаком и признаком процента: «10,5 percent» и «10.5%» — одно и то же, «-10%» и «10%» — разное."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[−–]", "-", text)
    text = _MINUS_WORD.sub("-", text)
    if words:
        text = re.sub(r"\b(?:%s)\b" % "|".join(_WORDS), lambda m: _WORDS[m[0]], text)
    text = _PERCENT.sub("%", text)
    text = _RANGE.sub(r"\1% - \2%", text)
    text = _NOT_MINUS.sub("\N{EN DASH}", text)
    found: Counter = Counter()
    for minus, number, percent in _NUMBERS.findall(text):
        try:
            value = _number(number)
            found[(-value if minus else value, bool(percent))] += 1
        except ArithmeticError:  # 1,2,3 — перечисление, а не число
            for part in filter(None, number.split(",")):
                found[(_number(part), False)] += 1
    return found


_SENTENCE = re.compile(r"(?<=[.!?;])\s+")
_CLAUSE = re.compile(r"[,;:.!?]\s+|\s[-–—]\s|\b(?:and|but|while|yet|whereas|although|however)\b", re.I)
_COMMON = frozenset(
    "a an the of for in on to by with from at as is are was were be been it its this that these those we our "
    "their which than up over all both each does do did has have can may only also more most".split()
)


def _stems(text: str) -> set[str]:
    """Содержательные слова без окончаний: reduces, reduced и reducing совпадают."""
    text = _NEGATION_EN.sub(" ", unicodedata.normalize("NFKC", text).casefold())
    words = re.findall(r"[a-z][\w-]*", text)
    return {re.sub(r"(?:ing|ed|es|s|e)$", "", w) if len(w) > 4 else w for w in words if w not in _COMMON}


def _shares(context: set[str], other: set[str], share: float) -> bool:
    common = len(context & other)
    return common >= min(2, len(context)) and common >= share * len(context)


def _numbers_in_context(value: str, source: str) -> bool:
    """Каждое число значения стоит в предложении источника с теми же словами вокруг."""
    sentences = [(numbers(part, words=True), _stems(part)) for part in _SENTENCE.split(source)]
    tokens = _MINUS_WORD.sub("-", value).split()
    checked: Counter = Counter()
    for position, token in enumerate(tokens):
        unit = " " + tokens[position + 1] if position + 1 < len(tokens) else ""
        found = numbers(token + (unit if _PERCENT.match(unit) else ""), words=True)
        if not found:
            continue
        checked += found
        context = _stems(" ".join(tokens[max(0, position - 7) : position + 8]))
        if not any(not set(found) - set(have) and _shares(context, words, 0.34) for have, words in sentences):
            return False
    # число, разбитое пробелами иначе, чем выше, проверяем хотя бы на наличие
    return not (set(numbers(value, words=True)) - set(checked)) - set(numbers(source, words=True))


def _negations_match(value: str, source: str) -> bool:
    """Самая похожая часть предложения в источнике тоже с отрицанием (или тоже без него)."""
    clauses = [(_stems(part), bool(_NEGATION_EN.search(part))) for part in _CLAUSE.split(source)]
    for part in _CLAUSE.split(value):
        words, negated = _stems(part), bool(_NEGATION_EN.search(part))
        if len(words) < 2 and not negated:
            continue
        best = max((len(words & other) for other, _ in clauses), default=0)
        if best >= 0.6 * len(words) and best:
            if not any(len(words & other) == best and has == negated for other, has in clauses):
                return False
        elif negated:
            return False
    return True


# общие сокращения: в статье термин может быть написан полностью
_GENERAL_TERMS = frozenset({"qa", "rag", "llm", "nlp", "ai", "ir", "ml"})


def _names_match(value: str, source: str) -> bool:
    """Названия и сокращения из пересказа (HotpotQA, NQ) должны быть в источнике."""
    known = {word.casefold().rstrip("s") for word in _LATIN_WORD.findall(source)}
    names = {
        word.casefold().rstrip("s")
        for word in _LATIN_WORD.findall(value)
        if _is_name(word) or (len(word) > 1 and word.isupper())
    }
    return names - _GENERAL_TERMS <= known


def same_facts(value: str, source: str) -> bool:
    """Пересказ сохраняет числа, названия, версии моделей и отрицания источника. Оба текста на английском."""
    versions = lambda text: set(_VERSIONED_NAME.findall(re.sub(r"(?<=[a-z])-(?=\d)", "", text.casefold())))
    return (
        not versions(value) - versions(source)
        and _names_match(value, source)
        and _numbers_in_context(value, source)
        and _negations_match(value, source)
    )


def _is_name(word: str) -> bool:
    """SQuAD, HotpotQA, Qwen3 — да; RAG и QA — нет: сокращение можно раскрыть по-русски."""
    return any(c.isdigit() for c in word) or (word[1:] != word[1:].lower() and word != word.upper())


def translation_problem(original: str, translated: str) -> str:
    """Почему русский перевод нельзя показать вместо английского оригинала; пусто — можно."""
    if numbers(original) != numbers(translated):
        return "изменены числа"
    source_words = {word.casefold().rstrip("s") for word in _LATIN_WORD.findall(original)}
    words = {word.casefold().rstrip("s") for word in _LATIN_WORD.findall(translated)}
    if words - source_words:
        return "появились новые названия"
    names = {word.casefold().rstrip("s") for word in _LATIN_WORD.findall(original) if _is_name(word)}
    if names - words:
        return "пропали названия"
    negated, negated_ru = bool(_NEGATION_EN.search(original)), bool(_NEGATION_RU.search(translated))
    if negated and not negated_ru:
        return "пропало отрицание"
    if negated_ru and not negated and not _NEGATION_LIKE_EN.search(original):
        return "появилось отрицание"
    return ""
