import { ExternalLink, ShieldAlert } from "lucide-react";
import type { Citation, DemoAnswer, Paper, SearchMode } from "../types";
import { formatAuthors } from "../lib/format";
import { AnswerText, CitationLink, textCitationIds } from "./AnswerText";

interface AnswerPanelProps {
  answer: DemoAnswer;
  citations: Citation[];
  papers: Paper[];
  onOpenPaper: (paperId: string) => void;
  onOpenCitation?: (citation: Citation) => void;
  /** Где искали: подпись над ответом должна совпадать с выбранным источником. */
  mode?: SearchMode;
}

export function AnswerPanel({
  answer,
  citations,
  papers,
  onOpenPaper,
  onOpenCitation,
  mode = "test",
}: AnswerPanelProps) {
  const text = answer.text?.trim() ?? "";
  const textIds = textCitationIds(`${text} ${answer.review ?? ""}`);
  const papersById = Object.fromEntries(papers.map((item) => [item.id, item]));
  // среди источников есть и фрагменты, отобранные только для таблицы: под ответом показываем те, на которые он ссылается
  const cited = new Set([...textIds, ...answer.summary.flatMap((block) => block.citationIds)]);
  const sources = citations.map((citation, index) => ({ citation, number: index + 1 }));
  const shown = sources.filter(({ citation }) => cited.has(citation.id));
  const visible = shown.length > 0 ? shown : sources.slice(0, 5);

  const confirmed = answer.summary.filter((block) => !block.unverified && !block.pending).length;
  const unconfirmed = answer.summary.filter((block) => block.unverified);
  const confirmedIds = new Set(answer.summary.filter((block) => !block.unverified).flatMap((block) => block.citationIds));
  const unverifiedIds = new Set(unconfirmed.flatMap((block) => block.citationIds).filter((id) => !confirmedIds.has(id)));
  const pending = answer.summary.some((block) => block.pending);
  // раскрываем сразу, если есть что проверить глазами или в тексте ответа нет номеров источников
  const openClaims = !text || textIds.length === 0 || unconfirmed.length > 0;

  return (
    <div className="mx-auto max-w-[1000px] space-y-7">
      <section className="rounded-2xl border border-line bg-card p-5 shadow-sm sm:p-7 xl:p-9">
        <p className="text-xs font-medium tracking-wide text-muted uppercase">
          {mode === "production" ? "Ответ по arXiv" : "Ответ по корпусу"}
        </p>
        <h2 className="mt-3 text-2xl font-semibold leading-snug text-ink xl:text-[28px]">
          {answer.question}
        </h2>
        {text && unconfirmed.length > 0 && (
          <p className="mt-5 flex max-w-[80ch] items-start gap-2 rounded-xl bg-warn-bg/70 px-3 py-2 text-sm leading-6 text-warn">
            <ShieldAlert className="mt-1 h-4 w-4 shrink-0" />
            <span>
              Не подтверждено цитатой: {unconfirmed.length} из {answer.summary.length} утверждений.{" "}
              <a href="#claims" className="underline">Они выделены в списке под ответом</a>
              {textCitationIds(text).some((id) => unverifiedIds.has(id)) && ". Янтарный номер в тексте — источник, который утверждение не подтвердил"}.
            </span>
          </p>
        )}
        {text && (
          <div className="mt-6 max-w-[80ch] space-y-4 text-base leading-7 text-ink/90">
            <AnswerText text={text} citations={citations} onOpenCitation={onOpenCitation} unverifiedIds={unverifiedIds} />
          </div>
        )}
        {answer.review?.trim() && (
          <details className="mt-6 max-w-[80ch] border-t border-line pt-5" open={!text}>
            <summary className="cursor-pointer text-sm font-semibold text-ink">Обзор по найденным статьям</summary>
            <div className="mt-4 space-y-3 text-[15px] leading-7 text-ink/90">
              <AnswerText text={answer.review} citations={citations} onOpenCitation={onOpenCitation} unverifiedIds={unverifiedIds} />
            </div>
          </details>
        )}
        {answer.summary.length > 0 && (
          <details id="claims" className="mt-6 max-w-[80ch] scroll-mt-48 border-t border-line pt-5" open={openClaims}>
            <summary className="cursor-pointer text-sm font-semibold text-ink">
              {pending ? `Утверждения и цитаты: ${answer.summary.length}, проверка не завершена` : `Утверждения с цитатами: подтверждено ${confirmed} из ${answer.summary.length}`}
            </summary>
            <ul className="mt-4 space-y-3 text-[15px] leading-7 text-ink/90">
              {answer.summary.map((block, index) => (
                <li key={index} className={block.unverified ? "rounded-xl bg-warn-bg/70 px-3 py-2" : undefined}>
                  {block.unverified && (
                    <span className="mb-1 flex items-center gap-1.5 text-xs font-medium text-warn">
                      <ShieldAlert className="h-3.5 w-3.5" />
                      Не подтверждено цитатой
                    </span>
                  )}
                  {block.text}{" "}
                  {block.citationIds.map((id) => {
                    const source = sources.find(({ citation }) => citation.id === id);
                    return source && <CitationLink key={id} {...source} onOpen={onOpenCitation} />;
                  })}
                </li>
              ))}
            </ul>
          </details>
        )}
      </section>

      <section>
        <h3 className="mb-3 text-base font-semibold text-ink">{shown.length > 0 ? "Источники" : "Найденные фрагменты"}</h3>
        <ol className="space-y-3">
          {visible.map(({ citation, number }) => {
            const paper = papersById[citation.paperId];
            return (
              <li
                id={`cite-${citation.id}`}
                key={citation.id}
                className="scroll-mt-48 rounded-xl border border-line bg-card p-4"
              >
                <div className="flex items-start gap-3">
                  <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-forest text-xs text-paper">
                    {number}
                  </span>
                  <div className="min-w-0 flex-1">
                    <button
                      type="button"
                      onClick={() => onOpenPaper(citation.paperId)}
                      className="text-left text-[15px] font-semibold leading-6 text-ink hover:text-forest-2"
                    >
                      {paper?.title ?? citation.paperId}
                    </button>
                    {paper && (
                      <p className="mt-1 text-sm leading-relaxed text-muted">
                        {formatAuthors(paper.authors)} · {citation.section}
                      </p>
                    )}
                    <blockquote className="mt-2 border-l-2 border-forest/25 pl-3 text-sm leading-relaxed text-ink/80">
                      {citation.quote}
                    </blockquote>
                    <a
                      href={citation.url}
                      target="_blank"
                      rel="noreferrer"
                      className="mt-2 inline-flex items-center gap-1 text-sm font-medium text-forest-2 hover:underline"
                    >
                      {citation.url.includes("/abs/") ? "Открыть аннотацию в arXiv" : "Открыть абзац в arXiv"}
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  </div>
                </div>
              </li>
            );
          })}
        </ol>
      </section>
    </div>
  );
}
