import { Fragment, type ReactNode } from "react";
import type { Citation } from "../types";

/** «[1]» и «[1, 2]» в тексте ответа. */
const REFERENCE = /\[(\d+(?:\s*,\s*\d+)*)\]/g;
const LIST_ITEM = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/;

/** Источники, на которые ссылается текст ответа. */
export function textCitationIds(text: string): string[] {
  return [...text.matchAll(REFERENCE)].flatMap((match) => match[1].split(",").map((number) => `c${number.trim()}`));
}

interface CitationLinkProps {
  citation: Citation;
  number: number;
  onOpen?: (citation: Citation) => void;
  /** На источник ссылаются только утверждения, которые он не подтвердил. */
  unverified?: boolean;
}

export function CitationLink({ citation, number, onOpen, unverified = false }: CitationLinkProps) {
  return (
    <a
      href={`#cite-${citation.id}`}
      aria-label={`Открыть источник ${number}${unverified ? ", утверждение не подтверждено цитатой" : ""}`}
      onClick={(event) => {
        if (onOpen) {
          event.preventDefault();
          onOpen(citation);
        }
      }}
      className={`ml-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1 align-super text-[11px] font-medium no-underline ${unverified ? "bg-warn-bg text-warn ring-1 ring-warn/40" : "bg-forest/10 text-forest-2"}`}
    >
      {number}
    </a>
  );
}

interface AnswerTextProps {
  text: string;
  citations: Citation[];
  onOpenCitation?: (citation: Citation) => void;
  unverifiedIds?: Set<string>;
}

/** Связный ответ модели: абзацы, списки, жирный текст и номера источников. Остальную разметку показываем как есть. */
export function AnswerText({ text, citations, onOpenCitation, unverifiedIds }: AnswerTextProps) {
  const byId = new Map(citations.map((citation) => [citation.id, citation]));

  const withReferences = (part: string): ReactNode[] => {
    const nodes: ReactNode[] = [];
    let end = 0;
    for (const match of part.matchAll(REFERENCE)) {
      const numbers = match[1].split(",").map((number) => Number(number));
      if (!numbers.every((number) => byId.has(`c${number}`))) continue; // нет такого источника — не ссылка
      nodes.push(part.slice(end, match.index));
      numbers.forEach((number) =>
        nodes.push(
          <CitationLink
            key={`${match.index}-${number}`}
            citation={byId.get(`c${number}`)!}
            number={number}
            onOpen={onOpenCitation}
            unverified={unverifiedIds?.has(`c${number}`)}
          />,
        ),
      );
      end = match.index + match[0].length;
    }
    nodes.push(part.slice(end));
    return nodes;
  };

  const inline = (line: string): ReactNode[] =>
    line.split(/\*\*(.+?)\*\*/g).map((part, index) => {
      const nodes = withReferences(part);
      return index % 2 ? <strong key={index}>{nodes}</strong> : <Fragment key={index}>{nodes}</Fragment>;
    });

  const blocks: ReactNode[] = [];
  let paragraph: string[] = [];
  let items: ReactNode[] = [];
  const flush = () => {
    if (paragraph.length) blocks.push(<p key={blocks.length}>{inline(paragraph.join(" "))}</p>);
    if (items.length) blocks.push(<ul key={blocks.length} className="space-y-2">{items}</ul>);
    paragraph = [];
    items = [];
  };
  for (const line of text.split("\n")) {
    const item = line.match(LIST_ITEM);
    if (item) {
      if (paragraph.length) flush();
      const nested = item[1].length > 1;
      items.push(
        <li key={items.length} className={`flex gap-2 ${nested ? "pl-6" : ""}`}>
          <span className="min-w-4 shrink-0 text-muted">{/\d/.test(item[2]) ? item[2] : "•"}</span>
          <span className="min-w-0">{inline(item[3])}</span>
        </li>,
      );
    } else if (line.trim()) {
      if (items.length) flush();
      paragraph.push(line.trim());
    } else if (paragraph.length) {
      flush(); // пустая строка между пунктами списка его не разрывает
    }
  }
  flush();
  return <>{blocks}</>;
}
