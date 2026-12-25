/** Ошибка поиска: title и hint — для человека, details — для разработчика. */
export class SearchError extends Error {
  readonly title: string;
  readonly hint: string;
  readonly details: string;

  constructor(title: string, hint: string, details = "") {
    super(title);
    this.name = "SearchError";
    this.title = title;
    this.hint = hint;
    this.details = details;
  }
}

/** FastAPI отдаёт detail строкой, а при ошибке в параметрах — списком. */
function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => (item && typeof item === "object" && "msg" in item ? String(item.msg) : ""))
      .filter(Boolean)
      .join("; ");
  }
  return "";
}

/** status — HTTP-код, code — код ошибки из ответа backend ({error: {code, ...}}), если он есть. */
export function errorFromStatus(status: number, detail?: unknown, code?: string): SearchError {
  const details = [`HTTP ${status}`, code, detailText(detail)].filter(Boolean).join(": ");
  if (code === "SOURCE_UNAVAILABLE") {
    return new SearchError(
      "arXiv временно недоступен",
      "Повторите поиск позже или выберите «Наш корпус», чтобы искать без подключения к arXiv.",
      details,
    );
  }
  if (status === 504 || code === "LLM_TIMEOUT") {
    return new SearchError(
      "Языковая модель не ответила вовремя",
      "Повторите поиск через минуту или сузьте вопрос: укажите тему точнее или сократите период.",
      details,
    );
  }
  if (status === 422) {
    return new SearchError(
      "Не получилось разобрать запрос",
      "Проверьте вопрос и даты: начало периода не должно быть позже конца.",
      details,
    );
  }
  if (status === 429) {
    return new SearchError("Слишком много запросов подряд", "Подождите минуту и повторите поиск.", details);
  }
  if (status === 503) {
    return new SearchError(
      "Поиск пока недоступен",
      "На сервере не подготовлены данные корпуса. Как это сделать, описано в README.",
      details,
    );
  }
  return new SearchError(
    "Не удалось подготовить ответ",
    "Скорее всего, языковая модель временно недоступна. Повторите поиск через минуту.",
    details,
  );
}

export function networkError(cause: unknown): SearchError {
  return new SearchError(
    // браузер не отличает выключенный сервер от внутреннего сбоя: в обоих случаях ответ ему недоступен
    "Не удалось получить ответ от сервера",
    "Повторите поиск через минуту. Если не поможет, проверьте, что backend запущен.",
    cause instanceof Error ? cause.message : "",
  );
}

export function timeoutError(seconds: number): SearchError {
  return new SearchError(
    "Ответ готовится слишком долго",
    "Попробуйте ещё раз или сузьте вопрос: укажите тему точнее или сократите период.",
    `Нет ответа за ${seconds} с`,
  );
}
