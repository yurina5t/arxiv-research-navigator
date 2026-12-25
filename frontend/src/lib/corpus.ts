import type { SearchMode } from "../types";

/** Границы корпуса, по которому ищет сайт. При пересборке корпуса обновить вместе с data/STATS.md и data/demo/papers.txt. */
export const CORPUS_NOTE =
  "Поиск идёт не по всему arXiv, а по нашему корпусу статей про RAG и LLM-агентов за ноябрь 2025 — октябрь 2026: в полном около 440 статей, в демо-корпусе из репозитория 33. На вопросы по другим темам ответа может не быть.";

export const ARXIV_NOTE = "Поиск через интернет по arXiv с выбранными датами и категориями. Читаем до 5 подходящих статей. Если полный текст недоступен, используем аннотацию и показываем предупреждение.";

export function sourceNote(mode: SearchMode = "test"): string {
  return mode === "production" ? ARXIV_NOTE : CORPUS_NOTE;
}

export const WAIT_NOTE = "Поиск обычно занимает до минуты: система читает статьи, пишет ответ и сверяет цитаты.";
export const ARXIV_WAIT_NOTE = "Ищем статьи в arXiv и загружаем тексты. Поиск может занять больше минуты и зависит от доступности arXiv.";

export function waitNote(mode: SearchMode = "test"): string {
  return mode === "production" ? ARXIV_WAIT_NOTE : WAIT_NOTE;
}

/** После этого времени показываем, что запрос идёт дольше обычного. */
export const SLOW_AFTER_SECONDS = 60;
