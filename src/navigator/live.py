"""Живой поиск по всему arXiv: находит статьи по вопросу, скачивает тексты и отдаёт фрагменты.

Класс ``LiveArxivSource`` повторяет интерфейс ``PaperSource`` бэкенда (search, get_chunks, search_with_chunks)
и возвращает статьи и фрагменты в том же формате, что поиск по корпусу. Источник подключён
к режиму production через ленивую фабрику бэкенда.

Шаги:
  1. запрос к arXiv API по словам вопроса (вопрос уже переведён на английский), фильтры по датам и категориям;
     если в вопросе есть имя метода или бенчмарка, а в заголовках выдачи его нет, — второй запрос точно по имени;
  2. отбор статей по названию и аннотации: BM25 + эмбеддинги, объединение рангов (RRF); редкое имя — вперёд;
  3. загрузка HTML (или PDF) и разбивка на фрагменты тем же кодом, что для корпуса; результат кэшируется на диск;
  4. отбор фрагментов внутри статей. Сначала top_k лучших для ответа, затем добор для таблицы сравнения,
     чтобы у каждой статьи было до ``TABLE_CHUNKS`` фрагментов.

Правила arXiv: API — не чаще запроса в 3 секунды и в одно соединение; тексты берём с export.arxiv.org,
который выделен для программ, не чаще запроса в секунду.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any

import feedparser
import numpy as np
import requests
from rank_bm25 import BM25Okapi

from .collect import arxiv_api, fulltext, http

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "data/raw/live"  # data/raw в .gitignore: полные тексты в репозиторий не попадают
TEXT_HOST = "https://export.arxiv.org"
CANDIDATES = 50    # сколько статей просить у arXiv API
MAX_PAPERS = 5     # сколько статей читать целиком: бэкенд заполняет не больше 5 строк таблицы
PDF_CHARS = 1000   # до какого размера склеивать строки PDF
MIN_CHARS = 100    # абзацы короче — заголовки, подписи, списки авторов
TABLE_CHUNKS = 8   # столько фрагментов одной статьи берёт узел таблицы в бэкенде (paper_chunks.TABLE_CHUNKS)
PER_PAPER = 15     # сколько фрагментов статьи оценивать эмбеддингами (все — слишком долго)
TIME_BUDGET = 25.0  # секунд на загрузку всех текстов; что не успели, отвечаем по аннотации
TEXT_TIMEOUT = 10  # секунд ждать один текст: arXiv обычно отвечает быстрее секунды
SEARCH_TIME_BUDGET = 30.0
MAX_PER_PAPER = 4  # не больше стольких фрагментов одной статьи среди top_k, чтобы одна статья не вытеснила остальные
TARGET_CHUNKS = 12  # предел для статьи, полное название которой есть в вопросе
TITLE_WORDS = 6     # более короткое название («Large Language Model Agents») считаем названием только в кавычках
SAME_WORDS = 5      # столько первых слов должно совпасть, если конец названия изменился

STOP = frozenset(
    "a an the of for in on to and or with by from at as is are be how what which who why when do does did can could "
    "vs versus using use used via into about between than that this these those it its their there paper papers study "
    "article articles show me find list compare comparison best most recent new main all any not".split()
)
# имена, которые встречаются в сотнях статей: искать по ним конкретную работу бесполезно
COMMON_NAMES = frozenset(
    "rag llm llms vlm vlms mllm nlp qa gpu cpu api sql json html pdf arxiv bert roberta gpt chatgpt llama qwen gemini "
    "claude mistral deepseek gemma falcon vicuna lora qlora sft rl rlhf grpo dpo ppo bm25 faiss rrf ndcg mrr rouge "
    "bleu f1 em mcp kv ocr graphrag".split()
)
# общие термины, похожие на имена; с дополнением (CoT-RAG) это уже может быть метод
COMMON_TERMS = frozenset("sota cot moe slm kg gnn cnn rnn ood phd ehr openai github".split())
MAX_NAMES = 3
RARE_NAME = 10     # имя из стольких найденных статей или меньше указывает на конкретную работу
NAMED_PAPERS = 3   # сколько мест отдать статьям с именем из вопроса, остальные — обычной выдаче
TABLE_QUERY = ("dataset datasets benchmark benchmarks evaluate evaluation metric metrics experiments results "
               "accuracy F1 recall precision table")
_lock = threading.Lock()  # одно соединение с arXiv на процесс
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="navigators-arxiv")
_slots = threading.BoundedSemaphore(2)


class LiveSearchTimeout(requests.Timeout):
    """Истёк бюджет ожидания источника, включая очередь и разбор документа."""


_cooldown_until = 0.0  # до этого момента arXiv просил не обращаться (429 с Retry-After)
MAX_COOLDOWN = 120.0
MODEL_RETRY = 300.0  # секунд до новой попытки загрузить модель эмбеддингов
DEFAULT_COOLDOWN = 30.0  # 429 без срока или с датой вместо секунд


class ArxivBusy(requests.ConnectionError):
    """arXiv ограничил частоту запросов. Не ждём с занятым соединением, а сразу сообщаем об этом."""


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise LiveSearchTimeout("Истекло время ожидания arXiv")
    return seconds


def bounded_call(function, deadline: float):
    """Ограничить ожидание HTTP/парсера; не накапливать фоновые задачи после таймаута.

    Начатый HTTP-запрос может завершиться в фоне. Просроченный результат не используется;
    его worker/слот освобождается только после фактического завершения.
    """
    if not _slots.acquire(timeout=remaining(deadline)):
        raise LiveSearchTimeout("Источник занят предыдущими запросами")
    try:
        future = _workers.submit(function)
    except BaseException:
        _slots.release()
        raise
    future.add_done_callback(lambda _: _slots.release())
    try:
        return future.result(timeout=remaining(deadline))
    except (FutureTimeout, LiveSearchTimeout) as error:
        future.cancel()
        raise LiveSearchTimeout("Истекло время ожидания arXiv") from error


def request(url: str, *, deadline: float, host_delay: float, **kwargs):
    """Включить ожидание общего соединения в deadline; во время паузы, о которой просил arXiv, не обращаться к нему."""
    global _cooldown_until
    if not _lock.acquire(timeout=remaining(deadline)):
        raise LiveSearchTimeout("Истекло время ожидания соединения с arXiv")
    try:
        if time.monotonic() < _cooldown_until:
            raise ArxivBusy("arXiv просит подождать")
        response = http.get(url, retries=1, host_delay=host_delay,
                            timeout=min(TEXT_TIMEOUT, remaining(deadline)), **kwargs)
        remaining(deadline)
        return response
    except requests.HTTPError as error:
        after = error.response.headers.get("Retry-After", "") if error.response is not None else ""
        if after.isdigit():
            _cooldown_until = time.monotonic() + min(int(after), MAX_COOLDOWN)
        elif error.response is not None and error.response.status_code == 429:
            _cooldown_until = time.monotonic() + DEFAULT_COOLDOWN
        raise
    finally:
        _lock.release()


def tokenize(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def query_terms(query: str) -> list[str]:
    """Слова для arXiv API: без служебных, без повторов, не больше 12. Кавычки и скобки запрос не ломают."""
    words = re.findall(r"[^\W_][\w-]*", query)
    return list(dict.fromkeys(w for w in words if w.casefold() not in STOP and len(w) > 1))[:12]


def query_names(query: str) -> list[str]:
    """Имена методов и бенчмарков из вопроса: SproutRAG, GSW, Q-CARE. Общеизвестные сокращения не берём."""
    if query.isupper():  # вопрос набран капсом: регистр ничего не говорит
        return []
    names = []
    for word in re.findall(r"[^\W_][\w-]*", query):
        parts = [part for part in word.split("-") if part]
        if re.sub(r"\d+$", "", parts[0].casefold()) in COMMON_NAMES or word.casefold() in COMMON_NAMES | COMMON_TERMS:
            continue
        if re.fullmatch(r"[A-Z]{2,}s", word):  # GPUs, MLLMs: множественное число — это термин, а не имя метода
            continue
        # MoE-based, multi-LLM: общий термин с обычным словом; CoT-RAG и SWE-bench остаются именами
        special = [part for part in parts if not (part.islower() and part.isalpha())]
        if len(special) < len(parts) and all(
            {part.casefold(), part.casefold().removesuffix("s")} & (COMMON_NAMES | COMMON_TERMS) for part in special
        ):
            continue

        def is_camel(part: str) -> bool:
            return bool(re.search(r"[a-z]", part) and re.search(r"[A-Z]", part[1:]))

        if len(parts) > 1 and is_camel(parts[0]) and parts[0].casefold() not in COMMON_TERMS:
            word = parts[0]  # InfiniteVL-Online, EpBench-200: в аннотации обычно только основа
        camel = any(is_camel(part) for part in parts)
        acronym = any(len(part) >= 3 and part.isupper() and part.isalpha() for part in parts)
        letter_name = len(parts) > 1 and all(part.isupper() for part in parts)  # Q-CARE
        if camel or acronym or letter_name:
            names.append(word)
    return list(dict.fromkeys(names))[:MAX_NAMES]


def in_text(name: str, text: str) -> bool:
    """Регистр важен: метод ETC — не «etc.»."""
    return bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text))


def mentions(name: str, paper: dict[str, Any]) -> bool:
    return in_text(name, f"{paper['title']} {paper['abstract']}")


def introduces(name: str, paper: dict[str, Any]) -> bool:
    """Похоже на статью о самом методе, а не на чужое упоминание: имя в заголовке, «We propose X» или «Full Name (X)»."""
    word = rf"{re.escape(name)}(?!\w)"
    return in_text(name, paper["title"]) or bool(re.search(
        rf"\({word}|(?i:\b(?:introduce|propose|present|develop|release|call|name|term)(?:s|d|ed)?)\b[^.;]{{0,80}}?(?<!\w){word}",
        paper["abstract"]))


def target_paper(question: str, papers: list[dict[str, Any]]) -> str | None:
    """arxiv_id статьи, если в вопросе есть её полное название. Имени метода мало: его упоминают и чужие работы."""
    text = f" {' '.join(tokenize(question))} "
    quoted = [tokenize(part) for part in re.findall(r"[«“\"]([^«»“”\"]+)[»”\"]", question)]
    exact, similar = [], []
    for paper in papers:
        words = tokenize(paper["title"])
        if words in quoted or (len(words) >= TITLE_WORDS and f" {' '.join(words)} " in text):
            exact.append(paper["arxiv_id"])
        # авторы меняют конец названия в новой версии: «SproutRAG: … Long-Context RAG» → «SproutRAG: … Long-Document RAG».
        # Имя до двоеточия должно совпасть целиком, иначе подойдёт любой «Survey of Large Language Models for …»
        elif ":" in paper["title"]:
            same = max((len(os.path.commonprefix([words, part])) for part in quoted), default=0)
            if same >= max(SAME_WORDS, len(words) / 2, len(tokenize(paper["title"].split(":")[0]))):
                similar.append(paper["arxiv_id"])
    found = exact or similar
    return found[0] if len(found) == 1 else None  # названы две статьи — им нужны равные доли


def build_query(query: str, period: dict[str, str] | None, categories: list[str] | None,
                names: list[str] | None = None) -> str:
    """Любое из слов вопроса в аннотации; если заданы names — точное имя в названии или аннотации."""
    terms = names or query_terms(query)
    if not terms:
        return ""
    if names:
        parts = ["(" + " OR ".join(f'ti:"{name}" OR abs:"{name}"' for name in names) + ")"]
    else:
        parts = ["(" + " OR ".join(f'abs:"{w}"' if "-" in w else f"abs:{w}" for w in terms) + ")"]
    cats = [c for c in categories or [] if re.fullmatch(r"[A-Za-z-]+(\.[A-Za-z-]+)?", c)]
    if cats:
        parts.append("(" + " OR ".join(f"cat:{c}" for c in cats) + ")")
    if period and (period.get("from") or period.get("to")):
        parts.append(arxiv_api._date_clause(period.get("from") or "1991-01-01", period.get("to") or "2100-01-01"))
    return " AND ".join(parts)


def merge_pdf(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """PDF часто разбит построчно: склеиваем соседние строки одной страницы в фрагменты около PDF_CHARS символов."""
    out: list[dict[str, Any]] = []
    for c in chunks:
        last = out[-1] if out else None
        if (c.get("source") == "pdf" and last and last.get("source") == "pdf" and last["url"] == c["url"]
                and len(last["text"]) + len(c["text"]) < PDF_CHARS):
            last["text"] += " " + c["text"]
        else:
            out.append(dict(c))
    return out


def is_bibliography(text: str) -> bool:
    """Список литературы: много годов и ссылочных слов подряд. Нужен для PDF, в HTML литература уже вырезана."""
    years = len(re.findall(r"\b(?:19|20)\d{2}\b", text))
    marks = len(re.findall(r"arXiv|doi\b|Proceedings|Proc\.|Conference|Journal|preprint|vol\.|pp\.", text, re.I))
    numbered = len(re.findall(r"(?:^|\s)\[?\d{1,3}[\].]\s+[A-Z][\w-]+,", text))  # «12. Smith, J.»
    return years >= 3 and marks + numbered >= 3  # «(Smith et al., 2020)» в обычном тексте сюда не попадает


def useful(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Убрать то, что похоже на запрос, но ничего не сообщает: название, ключевые слова, список литературы."""
    out = []
    for c in merge_pdf(chunks):
        text = (c.get("text") or "").strip()
        if c.get("type") == "paragraph" and (len(text) < MIN_CHARS or re.match(r"(keywords|index terms)\b", text, re.I)):
            continue
        if text and not (c.get("source") == "pdf" and is_bibliography(text)):
            out.append(c)
    return out


def rrf(*scores: np.ndarray) -> np.ndarray:
    """Объединение рангов нескольких способов поиска, как в бэкенде (константа 60)."""
    total = np.zeros(len(scores[0]))
    for s in scores:
        for rank, i in enumerate(np.argsort(-np.asarray(s), kind="stable"), 1):
            total[i] += 1 / (60 + rank)
    return total


def bm25(texts: list[str], query: str) -> np.ndarray:
    docs = [tokenize(t) or ["_"] for t in texts]
    return np.asarray(BM25Okapi(docs).get_scores(tokenize(query)))


class LiveArxivSource:
    def __init__(self, *, embed_model: Any | None = None, cache_dir: Path = CACHE, max_papers: int = MAX_PAPERS,
                 model_name: str = "sentence-transformers/all-MiniLM-L6-v2"):
        self._embed_model = embed_model
        self.model_name = model_name
        self.cache_dir = Path(cache_dir)
        self.max_papers = max_papers
        self._local = threading.local()
        self._paper_records: dict[str, dict[str, Any]] = {}
        self._records_lock = threading.Lock()
        self._embedding_lock = threading.Lock()
        self._retry_model_at = 0.0
        self.dense_problem = ""  # почему отбор идёт только по словам; пусто — эмбеддинги работают
        self.notes = []

    @property
    def notes(self) -> list[str]:
        """Диагностика текущего запроса не смешивается между потоками API."""
        if not hasattr(self._local, "notes"):
            self._local.notes = []
        return self._local.notes

    @notes.setter
    def notes(self, value: list[str]) -> None:
        self._local.notes = value

    # --- поиск статей -------------------------------------------------------------------------------------------

    def search(self, query: str, period: dict[str, str] | None, categories: list[str] | None,
               max_papers: int, top_k: int) -> list[dict[str, Any]]:
        self.notes = []
        q = build_query(query, period, categories)
        if not q or max_papers <= 0 or self.max_papers <= 0:
            return []
        deadline = time.monotonic() + SEARCH_TIME_BUDGET

        def fetch(search_query: str):
            for attempt in range(2):
                try:
                    response = request(arxiv_api.API, deadline=deadline, host_delay=3.0, params={
                        "search_query": search_query, "start": 0, "max_results": CANDIDATES,
                        "sortBy": "relevance", "sortOrder": "descending",
                    })
                    break
                except LiveSearchTimeout:
                    raise
                except requests.RequestException:
                    if attempt:
                        raise
                    remaining(deadline)
            response.raise_for_status()
            feed = feedparser.parse(response.text)
            if not feed.get("version", "").startswith("atom"):
                raise requests.HTTPError("arXiv вернул ответ не в формате Atom")
            entries = feed.entries
            if any("/api/errors" in e.get("id", "") for e in entries):
                raise requests.HTTPError("arXiv отклонил поисковый запрос")
            return [e for e in entries if "/abs/" in e.get("id", "")]

        def find(search_query: str) -> list[dict[str, Any]]:
            entries = bounded_call(lambda: fetch(search_query), deadline)
            return [self._record(arxiv_api.parse_entry(e)) for e in entries]

        papers = find(q)
        # Имени нет ни в одном заголовке — ищем его точным запросом. Упоминания в чужой аннотации мало:
        # обзор «сравниваем методы, включая X» не заменяет саму статью об X.
        names = query_names(query)
        missing = [name for name in names if not any(in_text(name, p["title"]) for p in papers)]
        if missing:
            try:
                known = {p["arxiv_id"] for p in papers}
                papers += [p for p in find(build_query(query, period, categories, missing))
                           if p["arxiv_id"] not in known and any(mentions(name, p) for name in missing)]
            except requests.RequestException as error:  # отвечаем по обычной выдаче, но не молчим
                logger.warning("arXiv name search failed: %s", type(error).__name__)
                self.notes.append(f"Поиск по названию {', '.join(missing)} не завершился: "
                                  "нужной статьи может не быть в выдаче")
        if not papers:
            return []
        texts = [f"{p['title']}. {p['abstract']}" for p in papers]
        order = np.argsort(-self._scores(query, texts), kind="stable")
        ranked = [papers[i] for i in order]
        # общие слова вопроса перевешивают редкое имя в BM25 и эмбеддингах, поэтому такие статьи поднимаем явно
        rare = [name for name in names if 0 < sum(mentions(name, p) for p in papers) <= RARE_NAME]
        # частое имя (бенчмарк из десятков работ) поднимает только статьи, которые его вводят
        named = [p for p in ranked if any(mentions(name, p) for name in rare) or any(introduces(name, p) for name in names)]
        named.sort(key=lambda p: not any(introduces(name, p) for name in names))
        first = named[:NAMED_PAPERS]
        selected = (first + [p for p in ranked if p not in first])[: min(max_papers, self.max_papers)]
        with self._records_lock:
            for paper in selected:
                self._paper_records[paper["arxiv_id"]] = paper
            while len(self._paper_records) > 100:
                self._paper_records.pop(next(iter(self._paper_records)))
        return selected

    @staticmethod
    def _record(p: dict[str, Any]) -> dict[str, Any]:
        """Тот же набор полей, что отдаёт поиск по корпусу."""
        return {
            "arxiv_id": p["arxiv_id"], "title": p["title"], "abstract": p["abstract"], "authors": p["authors"],
            "url": p["abs_url"], "published": p["published"], "categories": p["categories"],
            "citations": 0,  # arXiv не знает число цитирований
            "venue": p.get("journal_ref") or "Не указано", "tldr": p["abstract"],
            "license": "other",  # лицензию не проверяем, поэтому считаем закрытой
            "html_url": p["html_url"], "pdf_url": p["pdf_url"], "source": "arxiv",
        }

    # --- полные тексты ------------------------------------------------------------------------------------------

    def load_chunks(self, paper: dict[str, Any], deadline: float | None = None) -> list[dict[str, Any]]:
        """Фрагменты статьи из кэша или с arXiv. Если текста нет или время вышло — только аннотация."""
        pid = paper["arxiv_id"]
        path = self.cache_dir / f"{pid.replace('/', '_')}.json.gz"
        deadline = deadline if deadline is not None else time.monotonic() + TIME_BUDGET
        if path.exists():
            try:
                cached = bounded_call(lambda: json.loads(gzip.decompress(path.read_bytes())), deadline)
                if not isinstance(cached, list) or not cached or any(
                    not isinstance(c, dict) or c.get("arxiv_id") != pid
                    or not isinstance(c.get("text"), str) or not c.get("chunk_id") for c in cached
                ):
                    raise ValueError("Неверный формат кэша")
                return cached
            except LiveSearchTimeout:
                self.notes.append(f"{pid}: не успели прочитать кэш, взята аннотация")
            except (OSError, EOFError, ValueError):
                self.notes.append(f"{pid}: повреждён кэш, пробуем загрузить текст заново")
        abstract = [{
            "type": "abstract", "section": "Abstract", "anchor": "abstract", "text": paper.get("abstract", ""),
            "arxiv_id": pid, "chunk_id": f"{pid}#abstract", "url": f"https://arxiv.org/abs/{pid}", "source": "api",
        }] if paper.get("abstract") else []
        if time.monotonic() >= deadline:
            self.notes.append(f"{pid}: не успели скачать текст, взята аннотация")
            return abstract
        try:
            chunks = bounded_call(lambda: self._download(pid, paper.get("abstract"), deadline=deadline), deadline)
        except Exception as error:  # noqa: BLE001 — одна недоступная статья не должна ронять весь ответ
            self.notes.append(f"{pid}: текст не загрузился ({type(error).__name__}), взята аннотация")
            return abstract
        if not chunks:
            self.notes.append(f"{pid}: полного текста нет, взята аннотация")
            return abstract
        if not any(c["type"] == "abstract" for c in chunks):  # в PDF аннотация отдельно не выделена
            chunks = abstract + chunks
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(gzip.compress(json.dumps(chunks, ensure_ascii=False).encode()))
            tmp.replace(path)  # прерванная запись не оставит битый файл
        except OSError:
            self.notes.append(f"{pid}: текст получен, но кэш недоступен для записи")
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return chunks

    @staticmethod
    def _download(pid: str, abstract: str | None, *, deadline: float) -> list[dict[str, Any]]:
        try:
            r = request(f"{TEXT_HOST}/html/{pid}", host_delay=1.0, deadline=deadline)
            if r.status_code == 200 and "ltx_document" in r.text:
                chunks = fulltext.parse_html(pid, r.text, abstract_fallback=abstract)
                if any(c.get("type") != "abstract" for c in chunks):
                    return chunks
        except (requests.RequestException, ConnectionError, OSError, ValueError):
            remaining(deadline)
        r = request(f"{TEXT_HOST}/pdf/{pid}", host_delay=1.0, deadline=deadline)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            return fulltext.parse_pdf(pid, r.content)
        return []

    # --- отбор фрагментов ---------------------------------------------------------------------------------------

    def select(self, query: str, by_paper: list[list[dict[str, Any]]], top_k: int,
               target: str | None = None) -> list[dict[str, Any]]:
        """top_k лучших фрагментов для ответа, затем добор до TABLE_CHUNKS на статью для таблицы."""
        if top_k <= 0:
            return []
        by_paper = [useful(chunks) for chunks in by_paper]
        pool: list[dict[str, Any]] = []
        for chunks in by_paper:
            if chunks:
                best = np.argsort(-bm25([c["text"] for c in chunks], query), kind="stable")[:PER_PAPER]
                pool += [chunks[i] for i in best]
        if not pool:
            return []
        texts = [c["text"] for c in pool]
        order = np.argsort(-self._scores(query, texts), kind="stable")
        # одна статья не занимает весь ответ, если статей несколько; статье, о которой спросили, отдаём больше места
        paper_count = sum(bool(c) for c in by_paper)
        limit = top_k if paper_count < 2 else max(MAX_PER_PAPER, (top_k + paper_count - 1) // paper_count)
        count: dict[str, int] = {}
        chosen: list[dict[str, Any]] = []
        for i in order:
            c = pool[i]
            allowed = max(limit, TARGET_CHUNKS) if c["arxiv_id"] == target else limit
            if len(chosen) < top_k and count.get(c["arxiv_id"], 0) < allowed:
                chosen.append(c)
                count[c["arxiv_id"]] = count.get(c["arxiv_id"], 0) + 1
        # Отдельный набор для таблицы: как в двухэтапном поиске по корпусу.
        # Метки позволяют extract выбрать экспериментальные фрагменты, даже если
        # начало массива уже занято фрагментами для ответа.
        table_selected: list[dict[str, Any]] = []
        for chunks in by_paper:
            abstract = [c for c in chunks if c.get("type") == "abstract"][:1]
            rest = [c for c in chunks if c.get("type") != "abstract"]
            best = np.argsort(-bm25([c["text"] for c in rest], TABLE_QUERY), kind="stable") if rest else []
            table_selected += (abstract + [rest[i] for i in best])[:TABLE_CHUNKS]
        table_ids = {c["chunk_id"] for c in table_selected}
        taken = {c["chunk_id"] for c in chosen}
        result = [{**c, "for_table": True} if c["chunk_id"] in table_ids else c for c in chosen]
        result += [{**c, "for_table": True} for c in table_selected if c["chunk_id"] not in taken]
        return result

    def search_with_chunks(self, query: str, period: dict[str, str] | None, categories: list[str] | None,
                           max_papers: int, top_k: int, question: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """question — вопрос пользователя до перевода: перевод часто сокращает название статьи."""
        if top_k <= 0:
            self.notes = []
            return [], []
        papers = self.search(query, period, categories, max_papers, top_k)
        return papers, self._chunks_for(papers, query, top_k, target_paper(question or query, papers))

    def get_chunks(self, paper_ids: list[str], query: str, period: dict[str, str] | None,
                   categories: list[str] | None, max_papers: int, top_k: int) -> list[dict[str, Any]]:
        self.notes = []
        if max_papers <= 0 or top_k <= 0:
            return []
        with self._records_lock:
            papers = [dict(self._paper_records.get(i, {"arxiv_id": i, "abstract": ""}))
                      for i in paper_ids[: min(max_papers, self.max_papers)]]
        return self._chunks_for(papers, query, top_k)

    def _chunks_for(self, papers: list[dict[str, Any]], query: str, top_k: int,
                    target: str | None = None) -> list[dict[str, Any]]:
        deadline = time.monotonic() + TIME_BUDGET
        return self.select(query, [self.load_chunks(p, deadline) for p in papers], top_k, target)

    def _scores(self, query: str, texts: list[str]) -> np.ndarray:
        """BM25 и эмбеддинги вместе; если модель эмбеддингов недоступна — только BM25."""
        words = bm25(texts, query)
        if time.monotonic() >= self._retry_model_at:
            try:
                scores = rrf(words, self._similarity(query, texts))
                self.dense_problem = ""
                return scores
            except Exception:  # noqa: BLE001 — нет сети к хранилищу моделей, повреждён кэш
                logger.exception("Embedding model is unavailable; using BM25 only")
                self._retry_model_at = time.monotonic() + MODEL_RETRY
                self.dense_problem = "Не удалось загрузить модель эмбеддингов."
        return rrf(words)

    def _similarity(self, query: str, texts: list[str]) -> np.ndarray:
        with self._embedding_lock:
            if self._embed_model is None:
                from fastembed import TextEmbedding  # грузим только при первом запросе

                self._embed_model = TextEmbedding(model_name=self.model_name)
            docs = np.asarray(list(self._embed_model.embed(texts)), dtype=np.float32)
            q = np.asarray(list(self._embed_model.query_embed(query)), dtype=np.float32)[0]
        norm = np.linalg.norm(docs, axis=1) * np.linalg.norm(q)
        return docs @ q / np.where(norm == 0, 1, norm)
