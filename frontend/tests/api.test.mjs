import assert from "node:assert/strict";
import test, { afterEach } from "node:test";
import { load } from "./load.mjs";

const { queryBackend, SearchError } = await load(
  'export { queryBackend } from "./src/lib/api"; export { SearchError } from "./src/lib/errors";',
);
const filters = { query: "Что такое RAG?", from: "2025-11-01", to: "2026-10-31", categories: ["cs.CL"] };
const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

// успешный ответ backend приходит потоком событий; итог — событие done
const sse = (...events) => events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join("");
const reply = (body, status = 200) => {
  const text = typeof body === "string" ? body : status === 200 ? sse(["done", body]) : JSON.stringify(body);
  globalThis.fetch = async () => new Response(text, { status });
};
const ask = (signal = new AbortController().signal, timeout) => queryBackend(filters, signal, undefined, undefined, timeout);
const failure = async (promise) => {
  const error = await promise.then(() => assert.fail("ожидали ошибку"), (reason) => reason);
  assert(error instanceof SearchError, String(error));
  return error;
};

test("отправляет вопрос, период и категории", async () => {
  let sent;
  globalThis.fetch = async (url, init) => {
    sent = { url, method: init.method, body: JSON.parse(init.body) };
    return new Response(sse(["done", { answer: "" }]));
  };
  await ask();
  assert.equal(sent.url, "http://backend.test/query/stream");
  assert.equal(sent.method, "POST");
  assert.deepEqual(sent.body, {
    question: "Что такое RAG?", mode: "test",
    period: { from: "2025-11-01", to: "2026-10-31" }, categories: ["cs.CL"],
  });
});

test("выбранный arXiv передаётся как production, фильтры сохраняются", async () => {
  let sent;
  globalThis.fetch = async (_url, init) => {
    sent = JSON.parse(init.body);
    return new Response(sse(["done", { answer: "", papers: [] }]));
  };
  await queryBackend({ ...filters, mode: "production" }, new AbortController().signal);
  assert.equal(sent.mode, "production");
  assert.deepEqual(sent.period, { from: filters.from, to: filters.to });
  assert.deepEqual(sent.categories, filters.categories);
});

test("поток: промежуточные состояния доходят до страницы, итог — событие done", async () => {
  globalThis.fetch = async () => new Response(sse(
    ["state", { progress: "Ищем статьи", result: { answer: "", papers: [{ arxiv_id: "2601.1" }] } }],
    ["done", { answer: "Готово", papers: [{ arxiv_id: "2601.1" }] }],
  ));
  const updates = [];
  const progress = [];
  const result = await queryBackend(filters, new AbortController().signal, (u) => updates.push(u), (p) => progress.push(p));
  assert.deepEqual(progress, ["Ищем статьи"]);
  assert.equal(updates.length, 2);
  assert.equal(updates[0].papers.length, 1);
  assert.equal(result.answer.text, "Готово");
});

test("поток: ошибка arXiv внутри потока — понятное сообщение", async () => {
  reply(sse(["error", { error: { code: "SOURCE_UNAVAILABLE", message: "arXiv недоступен", retryable: true } }]));
  assert.equal((await failure(ask())).title, "arXiv временно недоступен");
});

test("поток: keep-alive продлевает ожидание долгого шага", async () => {
  const encoder = new TextEncoder();
  globalThis.fetch = async () => new Response(new ReadableStream({
    async start(controller) {
      for (let i = 0; i < 6; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 40));
        controller.enqueue(encoder.encode(": keep-alive\n\n"));
      }
      controller.enqueue(encoder.encode(sse(["done", { answer: "Готово" }])));
      controller.close();
    },
  }));
  // всего около 240 мс, но без событий поток молчит не больше 40
  assert.equal((await ask(undefined, 150)).answer.text, "Готово");
});

test("поток оборвался без итога — понятная ошибка", async () => {
  reply(sse(["state", { progress: "Формируем ответ", result: { answer: "" } }]));
  const error = await failure(ask());
  assert.equal(error.title, "Не удалось подготовить ответ");
  assert.match(error.details, /без итогового события/);
});

test("ошибка arXiv не выдаётся за отсутствие корпуса или сбой модели", async () => {
  reply({ error: { code: "SOURCE_UNAVAILABLE", message: "arXiv недоступен", retryable: true } }, 503);
  const error = await failure(ask());
  assert.equal(error.title, "arXiv временно недоступен");
  assert.match(error.hint, /Наш корпус/);
  assert.doesNotMatch(error.hint, /не подготовлены|языковая модель/);
});

test("связывает утверждения, источники и ячейки таблицы", async () => {
  reply({
    answer: "Полный ответ",
    review: "Обзор",
    claims: [
      { claim_text: "Подтверждено", citation_indices: [1], verified: true },
      { claim_text: "Без цитаты", citation_indices: [2], verified: false },
      { claim_text: "Ещё не проверено", citation_indices: [1], verified: null },
    ],
    papers: [{ arxiv_id: "2601.1", title: "Paper", categories: ["cs.CL", "math.CO"], license: "cc" }],
    citations: [{ index: 1, arxiv_id: "2601.1", text: "quote" }, { index: 21, arxiv_id: "2601.1", text: "table" }],
    table: [{
      arxiv_id: "2601.1", datasets: ["MIRACL", "NQ"], metrics: [], citation_indices: [1],
      field_verification: { datasets: true }, field_citation_indices: { datasets: [21] },
    }],
    unverified_flags: ["флаг"],
  });
  const result = await ask();
  assert.deepEqual([result.answer.text, result.answer.review], ["Полный ответ", "Обзор"]);
  assert.deepEqual(result.answer.summary.map((b) => [b.text, b.citationIds, b.unverified, b.pending]), [
    ["Подтверждено", ["c1"], false, false], ["Без цитаты", ["c2"], true, false], ["Ещё не проверено", ["c1"], false, true],
  ]);
  assert.deepEqual(result.papers[0].categories, ["cs.CL"]);
  assert.deepEqual(result.compareRows[0].cells.datasets, { value: "MIRACL, NQ", citationId: "c21", unverified: false });
  assert.deepEqual(result.compareRows[0].cells.metrics, { value: "Не извлечено", empty: true, unverified: false });
  assert.deepEqual(result.unverifiedFlags, ["флаг"]);
});

test("таблица различает пустое, неподтверждённое и неудачное", async () => {
  reply({ answer: "x", papers: [{ arxiv_id: "1" }, { arxiv_id: "2" }], table: [
    { arxiv_id: "1", status: "ok", task: "N/A", method: "NAS", datasets: ["N/A"], metrics: ["F1"], result: "",
      field_verification: { task: false, method: false, datasets: false, metrics: true, result: true },
      display: { task: "Н/Д", method: "NAS", datasets: ["N/A"], metrics: ["F1"], result: "" } },
    { arxiv_id: "2", status: "failed", task: "", method: "", datasets: [], metrics: [], result: "" },
  ] });
  const [first, second] = (await ask()).compareRows;
  assert.deepEqual(Object.values(first.cells).map((c) => [c.empty ?? false, c.unverified]), [
    [true, false], [false, true], [true, false], [false, false], [true, false],
  ]);
  assert.deepEqual([first.cells.task.value, first.cells.datasets.value, first.cells.method.value], ["N/A", "N/A", "NAS"]);
  assert.equal(first.problem, undefined);
  assert.match(second.problem, /Не удалось извлечь данные/);
});

test("ответ без утверждений и без статей не ломает страницу", async () => {
  reply({ answer: "Ничего не найдено" });
  const result = await ask();
  assert.equal(result.answer.text, "Ничего не найдено");
  assert.deepEqual(result.answer.summary, []);
  assert.deepEqual([result.papers, result.citations, result.compareRows], [[], [], []]);
});

test("если ответа нет, найденные статьи всё равно доходят до страницы", async () => {
  reply({ answer: "Не удалось сформировать ответ", papers: [{ arxiv_id: "2601.1" }, { arxiv_id: "2601.2" }] });
  assert.deepEqual((await ask()).papers.map((p) => p.title), ["2601.1", "2601.2"]);
});

test("внутренний сбой сервера приходит текстом, а не JSON", async () => {
  reply("Internal Server Error", 500);
  const error = await failure(ask());
  assert.equal(error.title, "Не удалось подготовить ответ");
  assert.match(error.details, /HTTP 500/);
  assert.doesNotMatch(error.title + error.hint, /JSON|token|HTTP/);
});

test("нет корпуса: путь к файлу виден только в подробностях", async () => {
  reply({ detail: "Full-text chunks not found: /srv/chunks.jsonl" }, 503);
  const error = await failure(ask());
  assert.equal(error.title, "Поиск пока недоступен");
  assert.doesNotMatch(error.hint, /srv/);
  assert.match(error.details, /chunks\.jsonl/);
});

test("ошибка параметров: список detail превращается в текст", async () => {
  reply({ detail: [{ msg: "from must be earlier" }, { msg: "bad date" }] }, 422);
  assert.equal((await failure(ask())).details, "HTTP 422: from must be earlier; bad date");
});

test("новый формат ошибок backend: нет корпуса", async () => {
  reply({ error: { code: "CORPUS_MISSING", message: "Необходимый корпус или индекс не найден.", details: "/srv/chunks.jsonl", retryable: false } }, 503);
  const error = await failure(ask());
  assert.equal(error.title, "Поиск пока недоступен");
  assert.doesNotMatch(error.hint, /srv|CORPUS/);
  assert.match(error.details, /CORPUS_MISSING.*chunks\.jsonl/);
});

test("новый формат ошибок backend: модель не ответила вовремя", async () => {
  reply({ error: { code: "LLM_TIMEOUT", message: "Время ожидания LLM истекло.", details: null, retryable: true } }, 504);
  const error = await failure(ask());
  assert.equal(error.title, "Языковая модель не ответила вовремя");
  assert.doesNotMatch(error.title + error.hint, /LLM_|HTTP/);
});

test("ограниченный режим доходит до страницы", async () => {
  reply({ answer: "x", papers: [], degraded: true, error_code: "LLM_TIMEOUT" });
  const result = await ask();
  assert.equal(result.degraded, true);
  assert.equal(result.errorCode, "LLM_TIMEOUT");
});

test("успешный статус с не-JSON телом — тоже понятная ошибка", async () => {
  for (const body of ["<html>proxy</html>", "null", ""]) {
    reply(body);
    assert.equal((await failure(ask())).title, "Не удалось подготовить ответ");
  }
});

test("сервер выключен", async () => {
  globalThis.fetch = async () => { throw new TypeError("fetch failed"); };
  assert.equal((await failure(ask())).title, "Не удалось получить ответ от сервера");
});

const hanging = (_url, { signal }) => new Promise((_resolve, reject) => {
  const abort = () => reject(new DOMException("Aborted", "AbortError"));
  if (signal.aborted) abort(); else signal.addEventListener("abort", abort);
});

test("слишком долгий ответ прерывается", async () => {
  globalThis.fetch = hanging;
  assert.equal((await failure(ask(undefined, 20))).title, "Ответ готовится слишком долго");
});

test("новый поиск отменяет старый без сообщения об ошибке", async () => {
  globalThis.fetch = hanging;
  const controller = new AbortController();
  const pending = ask(controller.signal);
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
});
