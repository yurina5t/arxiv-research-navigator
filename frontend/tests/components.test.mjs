import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const ui = await load(`
  import { createElement } from "react";
  import { renderToStaticMarkup } from "react-dom/server";
  import { MemoryRouter } from "react-router-dom";
  import { AnswerPanel } from "./src/components/AnswerPanel";
  import { ComparisonTable } from "./src/components/ComparisonTable";
  import { SearchForm } from "./src/components/SearchForm";
  import { EmptyPapers, SearchFailure, SearchProgress, VerificationNotice } from "./src/components/SearchStatus";
  import { HomePage } from "./src/pages/HomePage";
  import { DEFAULT_FILTERS } from "./src/data/demo";
  const parts = { AnswerPanel, ComparisonTable, SearchForm, EmptyPapers, SearchFailure, SearchProgress, VerificationNotice, HomePage };
  export const filters = DEFAULT_FILTERS;
  export const html = (name, props) =>
    renderToStaticMarkup(createElement(MemoryRouter, null, createElement(parts[name], props)));
`);
const noop = () => {};
const citation = (n) => ({ id: `c${n}`, paperId: "p1", section: "S", url: "https://arxiv.org/html/p1", quote: `quote-${n}` });
const answer = (citationIds, extra = {}) => ({ question: "Вопрос", summary: [{ text: "Текст", citationIds, ...extra }] });

test("на главной сказано о границах корпуса и времени поиска", () => {
  const page = ui.html("HomePage", { filters: ui.filters, onChange: noop });
  assert.match(page, /не по всему arXiv/);
  assert.match(page, /занимает до минуты/);
});

test("во время поиска видно ожидание, а долгий запрос отмечен", () => {
  assert.match(ui.html("SearchProgress", {}), /Ищем ответ.*до минуты.*Прошло 0 с/s);
  assert.match(ui.html("SearchProgress", { initialSeconds: 61 }), /Дольше обычного/);
});

test("ошибка: совет и повтор на виду, технический текст спрятан", () => {
  const page = ui.html("SearchFailure", { error: { title: "Сбой", hint: "Повторите", details: "HTTP 500" }, onRetry: noop });
  assert.match(page, /role="alert"/);
  assert.match(page, /Повторить поиск/);
  assert(page.indexOf("HTTP 500") > page.indexOf("<details"));
  assert.doesNotMatch(ui.html("SearchFailure", { error: { title: "Сбой", hint: "", details: "" }, onRetry: noop }), /<details/);
});

test("под ответом только процитированные источники, с теми же номерами", () => {
  const page = ui.html("AnswerPanel", { answer: answer(["c2"]), citations: [1, 2, 3].map(citation), papers: [], onOpenPaper: noop });
  assert.match(page, /quote-2/);
  assert.doesNotMatch(page, /quote-1|quote-3/);
  assert.match(page, /aria-label="Открыть источник 2"/);
  assert.match(page, />2<\/span>/);
});

test("если ответ ни на что не ссылается, показаны найденные фрагменты", () => {
  const page = ui.html("AnswerPanel", { answer: answer([]), citations: [1, 2, 3, 4, 5, 6].map(citation), papers: [], onOpenPaper: noop });
  assert.match(page, /Найденные фрагменты/);
  assert.match(page, /quote-5/);
  assert.doesNotMatch(page, /quote-6/);
});

test("неподтверждённое утверждение и ссылка на неизвестный источник", () => {
  const page = ui.html("AnswerPanel", { answer: answer(["c99"], { unverified: true }), citations: [], papers: [], onOpenPaper: noop });
  assert.match(page, /Не подтверждено цитатой/);
  assert.doesNotMatch(page, /Открыть источник/);
});

test("замечания свёрнуты, без замечаний блока нет", () => {
  assert.match(ui.html("VerificationNotice", { flags: ["а", "б"] }), /Замечаний: 2/);
  assert.equal(ui.html("VerificationNotice", { flags: [] }), "");
});

test("ограниченный режим: понятная фраза вместо кода ошибки", () => {
  const page = ui.html("VerificationNotice", { flags: ["LLM_TIMEOUT: Ответ не сформирован; найденные источники сохранены."], degraded: true, errorCode: "LLM_TIMEOUT" });
  assert.match(page, /Языковая модель не ответила вовремя/);
  assert.match(page, /Ответ не сформирован/);
  assert.doesNotMatch(page, /LLM_TIMEOUT/);
  assert.match(ui.html("VerificationNotice", { flags: [], degraded: true, errorCode: "НЕИЗВЕСТНЫЙ" }), /Часть результата подготовить не удалось/);
});

test("таблица показывает значения и переживает пустой список", () => {
  const cell = (value) => ({ value, unverified: false });
  const cells = { task: cell("QA"), method: cell("M"), datasets: cell("MIRACL"), metrics: cell("F1"), result: cell("0,9") };
  assert.match(ui.html("ComparisonTable", { rows: [{ paperId: "p1", cells }], papers: [], onOpenPaper: noop }), /MIRACL/);
  assert.equal(typeof ui.html("ComparisonTable", { rows: [], papers: [], onOpenPaper: noop }), "string");
});

test("нельзя искать пустой вопрос или запускать поиск дважды", () => {
  const button = (props) => ui.html("SearchForm", { onChange: noop, onSubmit: noop, ...props }).match(/<button type="submit"[^>]*>/)[0];
  assert.match(button({ filters: ui.filters }), /disabled=""/);
  assert.match(button({ filters: { ...ui.filters, query: "RAG" }, loading: true }), /disabled=""/);
  assert.doesNotMatch(button({ filters: { ...ui.filters, query: "RAG" } }), /disabled=""/);
});
