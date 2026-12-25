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
  verified?: boolean;
}

interface ApiTableRow {
  arxiv_id: string;
  title?: string;
  task?: string;
  method?: string;
  datasets?: string[];
  metrics?: string[];
  result?: string;
  citation_indices?: number[];
  field_verification?: Record<string, boolean>;
  field_citation_indices?: Record<string, number[]>;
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

export interface WorkspaceResult {
  answer: DemoAnswer;
  papers: Paper[];
  citations: Citation[];
  compareRows: CompareRow[];
  unverifiedFlags: string[];
  degraded: boolean;
  errorCode?: string;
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

function toCompareCell(
  value: string,
  field: string,
  row: ApiTableRow,
): CompareCell {
  const citationIndex =
    row.field_citation_indices?.[field]?.[0] ?? row.citation_indices?.[0];
  return {
    value: value || "Не извлечено",
    citationId: citationIndex ? `c${citationIndex}` : undefined,
    unverified: !row.field_verification?.[field],
  };
}

function toCompareRow(row: ApiTableRow): CompareRow {
  return {
    paperId: row.arxiv_id,
    cells: {
      task: toCompareCell(row.task ?? "", "task", row),
      method: toCompareCell(row.method ?? "", "method", row),
      datasets: toCompareCell((row.datasets ?? []).join(", "), "datasets", row),
      metrics: toCompareCell((row.metrics ?? []).join(", "), "metrics", row),
      result: toCompareCell(row.result ?? "", "result", row),
    },
  };
}

function toAnswerBlocks(
  answer: string,
  review: string,
  claims: ApiClaim[],
): AnswerBlock[] {
  const blocks = claims.map((claim) => ({
    text: claim.claim_text,
    citationIds: (claim.citation_indices ?? []).map((index) => `c${index}`),
    unverified: !claim.verified,
  }));

  if (blocks.length === 0 && answer) {
    blocks.push({ text: answer, citationIds: [], unverified: false });
  }
  if (review) {
    blocks.push({ text: `Краткий обзор: ${review}`, citationIds: [], unverified: false });
  }
  return blocks;
}

/** Запрос с ограничением по времени. Отмену пользователем отличаем от истёкшего времени. */
async function request(init: RequestInit, signal: AbortSignal, timeoutMs: number): Promise<{ response: Response; body: string }> {
  const controller = new AbortController();
  const cancel = () => controller.abort(signal.reason);
  if (signal.aborted) cancel();
  signal.addEventListener("abort", cancel);
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    const response = await fetch(`${API_BASE_URL}/query`, { ...init, signal: controller.signal });
    return { response, body: await response.text() };
  } catch (error) {
    if (signal.aborted) throw error;
    throw timedOut ? timeoutError(Math.round(timeoutMs / 1000)) : networkError(error);
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
  }
}

function parseJson(body: string): (ApiResponse & { detail?: unknown }) | null {
  try {
    const value: unknown = JSON.parse(body);
    return value && typeof value === "object" ? (value as ApiResponse) : null;
  } catch {
    return null; // при внутреннем сбое сервер отдаёт обычный текст, а не JSON
  }
}

export async function queryBackend(
  filters: SearchFilters,
  signal: AbortSignal,
  timeoutMs = 180_000,
): Promise<WorkspaceResult> {
  const { response, body } = await request({
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({
      question: filters.query,
      mode: filters.mode ?? "test",
      period: { from: filters.from, to: filters.to },
      categories: filters.categories,
    }),
  }, signal, timeoutMs);

  const payload = parseJson(body);
  if (!response.ok || !payload) {
    // новый формат backend: {error: {code, message, details}}; старый: {detail}
    const detail = payload?.error ? payload.error.details ?? payload.error.message : payload?.detail;
    throw errorFromStatus(response.status, detail ?? (response.ok ? "ответ не в формате JSON" : ""), payload?.error?.code);
  }

  const citations = (payload.citations ?? []).map(toCitation);
  return {
    answer: {
      question: filters.query,
      summary: toAnswerBlocks(payload.answer, payload.review ?? "", payload.claims ?? []),
    },
    papers: (payload.papers ?? []).map(toPaper),
    citations,
    compareRows: (payload.table ?? []).map(toCompareRow),
    unverifiedFlags: payload.unverified_flags ?? [],
    degraded: payload.degraded ?? false,
    errorCode: payload.error_code ?? undefined,
  };
}
