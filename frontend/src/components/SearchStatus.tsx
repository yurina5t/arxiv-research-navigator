import { useEffect, useState } from "react";
import { AlertTriangle, RotateCw } from "lucide-react";
import { sourceNote, SLOW_AFTER_SECONDS, waitNote } from "../lib/corpus";
import type { SearchError } from "../lib/errors";
import type { SearchMode } from "../types";

export function SearchProgress({ initialSeconds = 0, mode, progress, skeleton = true }: { initialSeconds?: number; mode?: SearchMode; progress?: string; skeleton?: boolean }) {
  const [seconds, setSeconds] = useState(initialSeconds);
  useEffect(() => {
    const started = Date.now() - initialSeconds * 1000;
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [initialSeconds]);

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-line bg-card px-4 py-3 text-sm leading-relaxed">
        <p className="font-medium text-ink" role="status">
          {seconds >= SLOW_AFTER_SECONDS ? "Дольше обычного, но запрос ещё выполняется" : "Ищем ответ"}
        </p>
        {progress && <p className="mt-1 text-ink/80" aria-live="polite">{progress}</p>}
        <p className="mt-1 text-muted">{waitNote(mode)}</p>
        <p className="mt-1 text-muted" aria-hidden="true">Прошло {seconds} с</p>
      </div>
      {skeleton && (
        <div className="space-y-3" aria-hidden="true">
          <div className="h-8 w-2/3 animate-pulse rounded-lg bg-line/70" />
          <div className="h-40 animate-pulse rounded-2xl bg-line/40" />
          <div className="h-24 animate-pulse rounded-xl bg-line/30" />
        </div>
      )}
    </div>
  );
}

export function SearchFailure({ error, onRetry }: { error: SearchError; onRetry: () => void }) {
  return (
    <div className="rounded-xl border border-warn/30 bg-warn-bg/50 px-5 py-4 text-sm leading-relaxed" role="alert">
      <p className="flex items-center gap-2 text-base font-semibold text-warn">
        <AlertTriangle className="h-4 w-4" aria-hidden="true" />
        {error.title}
      </p>
      <p className="mt-1 text-ink/90">{error.hint}</p>
      <button
        type="button"
        onClick={onRetry}
        className="mt-3 inline-flex items-center gap-2 rounded-lg bg-forest px-3 py-2 font-medium text-paper hover:bg-forest-2"
      >
        <RotateCw className="h-4 w-4" aria-hidden="true" />
        Повторить поиск
      </button>
      {error.details && (
        <details className="mt-3 text-xs text-muted">
          <summary className="cursor-pointer">Подробности для разработчика</summary>
          <p className="mt-1 break-words">{error.details}</p>
        </details>
      )}
    </div>
  );
}

/** Что сказать человеку, если backend вернул ответ в ограниченном режиме (degraded). */
const DEGRADED_NOTES: Record<string, string> = {
  SOURCE_PARTIAL: "При получении текстов возникли ограничения. Некоторые статьи могут быть представлены только аннотацией. Проверьте подробности и источники.",
  LLM_UNAVAILABLE: "Языковая модель не ответила, поэтому ответ или таблица неполные. Найденные статьи и цитаты сохранены.",
  LLM_TIMEOUT: "Языковая модель не ответила вовремя, поэтому ответ или таблица неполные. Найденные статьи и цитаты сохранены.",
  LLM_BAD_RESPONSE: "Языковая модель вернула ответ в неверном виде, поэтому часть результата пропущена. Найденные статьи и цитаты сохранены.",
  QUERY_TIMEOUT: "Поиск не успел завершиться за отведённое время. Показано то, что удалось найти.",
  DENSE_UNAVAILABLE: "Поиск работал в упрощённом режиме, только по совпадению слов, поэтому подборка может быть хуже обычной.",
};
const DEFAULT_DEGRADED_NOTE = "Часть результата подготовить не удалось. Найденные статьи и цитаты сохранены.";

/** Флаги backend выглядят как «КОД: текст»; код человеку не нужен. */
function flagText(flag: string): string {
  return flag.replace(/^[A-Z_]+:\s*/, "");
}

/** Предупреждения бэкенда: коротко, а полный список — по нажатию. */
export function VerificationNotice({ flags, degraded = false, errorCode }: { flags: string[]; degraded?: boolean; errorCode?: string }) {
  if (flags.length === 0 && !degraded) return null;
  const note = degraded ? (errorCode && DEGRADED_NOTES[errorCode]) || DEFAULT_DEGRADED_NOTE : "";
  return (
    <div className="space-y-2">
      {note && <p className="rounded-lg bg-warn-bg/50 px-3 py-2 text-sm text-warn" role="status">{note}</p>}
      {flags.length > 0 && (
        <details className="rounded-lg bg-warn-bg/50 px-3 py-2 text-sm text-warn">
          <summary className="cursor-pointer">{degraded ? "Подробности" : "Не всё удалось подтвердить цитатами"}. Замечаний: {flags.length}</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            {flags.map((flag, index) => <li key={`${index}-${flag}`} className="break-words">{flagText(flag)}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

export function EmptyPapers({ mode }: { mode?: SearchMode }) {
  return (
    <p className="rounded-xl border border-dashed border-line bg-card px-4 py-8 text-sm leading-relaxed text-muted">
      По этим условиям статьи не найдены. Попробуйте расширить период, добавить категории или сформулировать вопрос иначе.{" "}
      {sourceNote(mode)}
    </p>
  );
}
