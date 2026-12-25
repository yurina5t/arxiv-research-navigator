import type {
  AnswerBlock,
  ArxivCategory,
  Citation,
  CompareCell,
  CompareRow,
  DemoAnswer,
  Paper,
  SearchFilters,
} from "../types";
import { ALL_CATEGORIES } from "../types";
import { errorFromStatus, networkError, timeoutError } from "./errors";

interface ApiPaper {
  arxiv_id: string;
  title?: string;
  abstract?: string;
  authors?: string[];
  published?: string | null;
  categories?: string[];
  citations?: number;
  venue?: string;
  tldr?: string;
  license?: string;
  html_url?: string;
  pdf_url?: string;
  url?: string;
}

interface ApiCitation {
  index: number;
  arxiv_id: string;
  section?: string;
  url?: string;
  text?: string;
  verified?: boolean;
}

interface ApiClaim {
  claim_text: string;
  citation_indices?: number[];
  verified?: boolean | null;
}

interface ApiTableRow {
  arxiv_id: string;
  status?: string;
  title?: string;
  task?: string;
  method?: string;
  datasets?: string[];
  metrics?: string[];
  result?: string;
  citation_indices?: number[];
  field_verification?: Record<string, boolean>;
  field_citation_indices?: Record<string, number[]>;
  display?: Record<string, string | string[]>;
}

interface ApiResponse {
  answer: string;
  review?: string;
  papers?: ApiPaper[];
  claims?: ApiClaim[];
  citations?: ApiCitation[];
  table?: ApiTableRow[];
  unverified_flags?: string[];
  degraded?: boolean;
  error_code?: string | null;
  error?: {
    code: string;
    message: string;
    details?: unknown;
    retryable: boolean;
  };
}

interface ApiStreamState {
  progress?: string | null;
  progress_detail?: Record<string, number> | null;
  result: ApiResponse;
}

export interface WorkspaceResult {
  answer: DemoAnswer;
  papers: Paper[];
  citations: Citation[];
  compareRows: CompareRow[];
  unverifiedFlags: string[];
  degraded: boolean;
  errorCode?: string;
  progress?: string;
  progressDetail?: Record<string, number>;
}

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000";

function toPaper(paper: ApiPaper): Paper {
  const categories = (paper.categories ?? []).filter(
    (category): category is ArxivCategory =>
      ALL_CATEGORIES.includes(category as ArxivCategory),
  );
  const abstract = paper.abstract ?? "";
  const url = paper.url ?? paper.html_url ?? "";

  return {
    id: paper.arxiv_id,
    arxivId: paper.arxiv_id,
    title: paper.title ?? paper.arxiv_id,
    authors: paper.authors ?? [],
    published: paper.published ?? "",
    categories,
    citations: paper.citations ?? 0,
    venue: paper.venue ?? "Не указано",
    tldr: paper.tldr ?? abstract,
    abstract,
    relevance: 0,
    license: paper.license === "cc" ? "cc" : "other",
    pdfUrl: paper.pdf_url ?? "",
    htmlUrl: paper.html_url ?? url,
  };
}

function toCitation(citation: ApiCitation): Citation {
  return {
    id: `c${citation.index}`,
    paperId: citation.arxiv_id,
    section: citation.section ?? "",
    url: citation.url ?? "",
    quote: citation.text ?? "",
    verified: citation.verified,
  };
}

function cellText(value: string | string[] | undefined): string {
  if (value === undefined || value === null) return "";
  if (Array.isArray(value)) return value.filter(Boolean).join(", ");
  return value.trim();
}

/** Статья выбрана для сравнения, но данных по ней нет: причина по статусу строки от backend. */
const ROW_PROBLEMS: Record<string, string> = {
  failed: "Не удалось извлечь данные: языковая модель не ответила или вернула неверный ответ.",
  timeout: "Не успели извлечь данные за отведённое время.",
  no_text: "Нет доступного текста статьи.",
};

/** N/A от модели — это «не нашла», а не значение. */
function isBlank(text: string): boolean {
  return /^(n\/?\s?a\.?|н\/д)?$/i.test(text.trim());
}

function toCompareCell(
  original: string | string[] | undefined,
  field: string,
  row: ApiTableRow,
): CompareCell {
  const originalText = cellText(original);
  if (isBlank(originalText)) return { value: originalText || "Не извлечено", empty: true, unverified: false };
  const displayValue = cellText(row.display?.[field]);
  const citationIndex =
    row.field_citation_indices?.[field]?.[0] ?? row.citation_indices?.[0];
  return {
    value: displayValue || originalText,
    citationId: citationIndex ? `c${citationIndex}` : undefined,
    unverified: !row.field_verification?.[field],
  };
}

function toCompareRow(row: ApiTableRow): CompareRow {
  return {
    paperId: row.arxiv_id,
    problem: row.status && row.status !== "ok" ? ROW_PROBLEMS[row.status] ?? ROW_PROBLEMS.failed : undefined,
    cells: {
      task: toCompareCell(row.task, "task", row),
      method: toCompareCell(row.method, "method", row),
      datasets: toCompareCell(row.datasets, "datasets", row),
      metrics: toCompareCell(row.metrics, "metrics", row),
      result: toCompareCell(row.result, "result", row),
    },
  };
}

function toClaimBlock(claim: ApiClaim): AnswerBlock {
  return {
    text: claim.claim_text,
    citationIds: (claim.citation_indices ?? []).map((index) => `c${index}`),
    unverified: claim.verified === false,
    pending: claim.verified === undefined || claim.verified === null,
  };
}

function parseJson(body: string): (ApiResponse & { detail?: unknown }) | null {
  try {
    const value: unknown = JSON.parse(body);
    return value && typeof value === "object" ? (value as ApiResponse) : null;
  } catch {
    return null; // при внутреннем сбое сервер отдаёт обычный текст, а не JSON
  }
}

/** Понятная ошибка из ответа backend: новый формат {error: {code, message, details}} или старый {detail}. */
function backendError(status: number, payload: (ApiResponse & { detail?: unknown }) | null, fallback = ""): Error {
  const detail = payload?.error ? payload.error.details ?? payload.error.message : payload?.detail;
  return errorFromStatus(status, detail ?? fallback, payload?.error?.code);
}

function toWorkspaceResult(filters: SearchFilters, payload: ApiResponse): WorkspaceResult {
  const citations = (payload.citations ?? []).map(toCitation);
  return {
    answer: {
      question: filters.query,
      text: payload.answer ?? "",
      review: payload.review ?? "",
      summary: (payload.claims ?? []).map(toClaimBlock),
    },
    papers: (payload.papers ?? []).map(toPaper),
    citations,
    compareRows: (payload.table ?? []).map(toCompareRow),
    unverifiedFlags: payload.unverified_flags ?? [],
    degraded: payload.degraded ?? false,
    errorCode: payload.error_code ?? undefined,
  };
}

/**
 * Поток ответа backend (/query/stream). idleTimeoutMs — сколько ждать следующего события:
 * общий дедлайн задаёт сервер, а клиент прерывает запрос, только если поток замолчал.
 */
export async function queryBackend(
  filters: SearchFilters,
  signal: AbortSignal,
  onUpdate?: (result: WorkspaceResult) => void,
  onProgress?: (progress: string) => void,
  idleTimeoutMs = 180_000,
): Promise<WorkspaceResult> {
  const controller = new AbortController();
  const cancel = () => controller.abort(signal.reason);
  if (signal.aborted) cancel();
  signal.addEventListener("abort", cancel);
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const restartTimer = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, idleTimeoutMs);
  };
  // отмену пользователем пробрасываем как есть, остальное — понятной ошибкой
  const networkFailure = (error: unknown): Error => {
    if (signal.aborted) return error as Error;
    return timedOut ? timeoutError(Math.round(idleTimeoutMs / 1000)) : networkError(error);
  };

  restartTimer();
  try {
    let response: Response;
    try {
      response = await fetch(`${API_BASE_URL}/query/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({
          question: filters.query,
          mode: filters.mode ?? "test",
          period: { from: filters.from, to: filters.to },
          categories: filters.categories,
        }),
        signal: controller.signal,
      });
    } catch (error) {
      throw networkFailure(error);
    }

    if (!response.ok) {
      const body = await response.text().catch(() => "");
      throw backendError(response.status, parseJson(body));
    }
    if (!response.body) throw errorFromStatus(response.status, "сервер не открыл поток ответа");

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalResult: WorkspaceResult | undefined;

    const handleFrame = (frame: string) => {
      let event = "message";
      const data: string[] = [];
      for (const line of frame.split(/\r?\n/)) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      if (!data.length) return;
      const message = parseJson(data.join("\n"));
      if (!message) throw errorFromStatus(response.status, "событие потока не в формате JSON");
      if (event === "error") {
        // сервер уже ответил 200, поэтому статус берём по коду ошибки
        const code = message.error?.code;
        const status = code && ["CORPUS_MISSING", "INDEX_MISSING", "INDEX_MISMATCH", "SOURCE_UNAVAILABLE"].includes(code) ? 503 : 500;
        throw backendError(status, message);
      }
      if (event === "state") {
        const state = message as unknown as ApiStreamState;
        onProgress?.(state.progress ?? "");
        if (state.result) {
          const update = toWorkspaceResult(filters, state.result);
          update.progress = state.progress ?? undefined;
          update.progressDetail = state.progress_detail ?? undefined;
          onUpdate?.(update);
        }
      }
      if (event === "done") {
        finalResult = toWorkspaceResult(filters, message);
        onUpdate?.(finalResult);
      }
    };

    while (true) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch (error) {
        throw networkFailure(error);
      }
      restartTimer();
      buffer += decoder.decode(chunk.value, { stream: !chunk.done });
      let separator = buffer.match(/\r?\n\r?\n/);
      while (separator?.index !== undefined) {
        handleFrame(buffer.slice(0, separator.index));
        buffer = buffer.slice(separator.index + separator[0].length);
        separator = buffer.match(/\r?\n\r?\n/);
      }
      if (chunk.done) break;
    }

    if (buffer.trim()) handleFrame(buffer);
    if (!finalResult) throw errorFromStatus(response.status, "поток ответа завершился без итогового события");
    return finalResult;
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
  }
}
