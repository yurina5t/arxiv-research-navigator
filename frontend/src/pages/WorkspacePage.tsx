import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { BookOpen, Columns3, Home, MessageSquareText, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { AnswerPanel } from "../components/AnswerPanel";
import { ComparisonTable } from "../components/ComparisonTable";
import { Logo } from "../components/Logo";
import { PaperCard } from "../components/PaperCard";
import { PaperDrawer } from "../components/PaperDrawer";
import { ResizableWorkspace } from "../components/ResizableWorkspace";
import { SearchForm } from "../components/SearchForm";
import { EmptyPapers, SearchFailure, SearchProgress, VerificationNotice } from "../components/SearchStatus";
import { queryBackend, type WorkspaceResult } from "../lib/api";
import { sourceNote } from "../lib/corpus";
import { networkError, SearchError } from "../lib/errors";
import type { Citation, Paper, SearchFilters } from "../types";

interface WorkspacePageProps {
  filters: SearchFilters;
  onChange: (next: SearchFilters) => void;
}

type Tab = "answer" | "papers" | "compare";
const TABS = [
  { id: "answer", label: "AI-ответ", icon: MessageSquareText },
  { id: "papers", label: "Статьи", icon: BookOpen },
  { id: "compare", label: "Сравнение", icon: Columns3 },
] as const;

export function WorkspacePage({ filters, onChange }: WorkspacePageProps) {
  const navigate = useNavigate();
  const [tab, setTab] = useState<Tab>("answer");
  const [loading, setLoading] = useState(true);
  const [submittedFilters, setSubmittedFilters] = useState(filters);
  const [result, setResult] = useState<WorkspaceResult | null>(null);
  const [progress, setProgress] = useState("");
  const [requestError, setRequestError] = useState<SearchError | null>(null);
  const [selected, setSelected] = useState<Paper | null>(null);
  const [citationId, setCitationId] = useState<string | undefined>();
  const [navigationOpen, setNavigationOpen] = useState(true);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const papers = result?.papers ?? [];
  const citations = result?.citations ?? [];

  useEffect(() => {
    if (!filters.query.trim()) navigate("/");
  }, [filters.query, navigate]);

  useEffect(() => {
    if (!submittedFilters.query.trim()) {
      setLoading(false);
      return;
    }

    const controller = new AbortController();
    let cancelled = false;
    setLoading(true);
    setRequestError(null);
    setResult(null); // ответ на прошлый вопрос не должен стоять под новым
    setProgress("");
    // промежуточные состояния потока: найденные статьи видны до готового ответа
    const onUpdate = (update: WorkspaceResult) => { if (!cancelled) setResult(update); };
    const onProgress = (text: string) => { if (!cancelled) setProgress(text); };
    void queryBackend(submittedFilters, controller.signal, onUpdate, onProgress)
      .then((response) => {
        if (cancelled) return;
        setResult(response);
        setSelected(null);
        setSourcesOpen(false);
      })
      .catch((error: unknown) => {
        if (cancelled || (error instanceof DOMException && error.name === "AbortError")) return;
        setRequestError(error instanceof SearchError ? error : networkError(error));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [submittedFilters]);

  // пока раздел пуст, вместо пустой карточки показываем заглушку загрузки
  const hasPartial = !!result && (
    tab === "answer" ? !!result.answer.text?.trim() || result.answer.summary.length > 0
      : tab === "papers" ? result.papers.length > 0
        : result.compareRows.length > 0
  );

  function openPaper(paper: Paper) {
    setSelected(paper);
    setCitationId(undefined);
    setSourcesOpen(true);
  }

  function openPaperById(paperId: string) {
    const paper = papers.find((item) => item.id === paperId);
    if (paper) openPaper(paper);
  }

  function openCitation(citation: Citation) {
    const paper = papers.find((item) => item.id === citation.paperId);
    if (!paper) return;
    setSelected(paper);
    setCitationId(citation.id);
    setSourcesOpen(true);
  }

  return (
    <div className="workspace-shell">
      <header className="shrink-0 border-b border-line bg-card px-4 py-3 md:px-6">
        <SearchForm
          filters={filters}
          onChange={onChange}
          onSubmit={() => setSubmittedFilters({ ...filters })}
          compact
          loading={loading}
        />
      </header>

      <div className="workspace-body">
        <aside className={`workspace-navigation ${navigationOpen ? "" : "is-collapsed"}`} aria-label="Навигация">
          <div className="navigation-heading">
            <Link to="/" className="brand-link" aria-label="NaviGators — на главную">
              <Logo compact={!navigationOpen} />
            </Link>
            <button
              type="button"
              onClick={() => setNavigationOpen(!navigationOpen)}
              className="panel-toggle"
              aria-label={navigationOpen ? "Свернуть навигацию" : "Развернуть навигацию"}
              aria-expanded={navigationOpen}
              aria-controls="workspace-navigation-links"
              title={navigationOpen ? "Свернуть навигацию" : "Развернуть навигацию"}
            >
              {navigationOpen ? <PanelLeftClose size={18} /> : <PanelLeftOpen size={18} />}
            </button>
          </div>
          <nav id="workspace-navigation-links" className="navigation-links">
            <Link to="/" className="navigation-link" title="Новый поиск">
              <Home size={18} aria-hidden="true" />
              <span className={navigationOpen ? "" : "sr-only"}>Новый поиск</span>
            </Link>
            {TABS.map(({ id, label, icon: Icon }) => (
              <button key={id} type="button" onClick={() => setTab(id)} className={`navigation-link ${tab === id ? "is-active" : ""}`} aria-current={tab === id ? "page" : undefined} title={label}>
                <Icon size={18} aria-hidden="true" />
                <span className={navigationOpen ? "" : "sr-only"}>{label}</span>
              </button>
            ))}
          </nav>
          {navigationOpen && <p className="navigation-note text-xs leading-relaxed text-muted">{sourceNote(submittedFilters.mode)}</p>}
        </aside>

        <ResizableWorkspace
          sourcesOpen={sourcesOpen}
          sourceTitle={selected?.title}
          onToggleSources={() => setSourcesOpen(!sourcesOpen)}
          sourceContent={selected ? (
            <PaperDrawer paper={selected} citations={citations} activeCitationId={citationId} onClose={() => setSourcesOpen(false)} />
          ) : (
            <div className="p-5 text-sm leading-relaxed text-muted"><BookOpen className="mb-4 h-6 w-6 text-forest-2" /><p>Выберите статью, ссылку в AI-ответе или ячейку сравнения, чтобы изучить источник и цитаты.</p></div>
          )}
        >
          <main className="workspace-main" aria-label="Рабочая область">
            <div className="mb-6 flex flex-wrap gap-1 border-b border-line pb-3" aria-label="Разделы исследования">
              {TABS.map(({ id, label, icon: Icon }) => (
                <button key={id} type="button" onClick={() => setTab(id)} aria-pressed={tab === id} aria-controls="workspace-content" className={`inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium transition sm:px-4 ${tab === id ? "bg-forest text-white" : "text-muted hover:bg-sidebar hover:text-ink"}`}>
                  <Icon className="h-4 w-4" aria-hidden="true" />{label}
                </button>
              ))}
            </div>
            <div id="workspace-content" aria-busy={loading}>
              {loading ? (
                <div className="space-y-4">
                  {/* счётчик и пояснение видны всё время ожидания, а не только до первого события потока */}
                  <SearchProgress mode={submittedFilters.mode} progress={progress} skeleton={!hasPartial} />
                  {hasPartial && result && (
                    tab === "answer" ? (
                      <AnswerPanel answer={result.answer} citations={citations} papers={papers} onOpenPaper={openPaperById} onOpenCitation={openCitation} mode={submittedFilters.mode} />
                    ) : tab === "papers" ? (
                      <section className="mx-auto max-w-[1000px]">
                        <h1 className="text-2xl font-semibold">Статьи</h1>
                        <p className="mt-2 text-sm text-muted">Найдено статей: {papers.length}</p>
                        <div className="mt-5 space-y-3">
                          {papers.map((paper) => <PaperCard key={paper.id} paper={paper} selected={selected?.id === paper.id} onOpen={openPaper} />)}
                        </div>
                      </section>
                    ) : (
                      <ComparisonTable rows={result.compareRows} papers={papers} citations={citations} onOpenPaper={openPaperById} onOpenCitation={openCitation} />
                    )
                  )}
                </div>
              ) : requestError ? (
                <SearchFailure error={requestError} onRetry={() => setSubmittedFilters({ ...submittedFilters })} />
              ) : !result ? (
                <p className="text-sm text-muted">Введите вопрос и запустите поиск.</p>
              ) : tab === "answer" ? (
                <div className="space-y-5">
                  <VerificationNotice flags={result.unverifiedFlags} degraded={result.degraded} errorCode={result.errorCode} />
                  <AnswerPanel answer={result.answer} citations={citations} papers={papers} onOpenPaper={openPaperById} onOpenCitation={openCitation} mode={submittedFilters.mode} />
                </div>
              ) : tab === "papers" ? (
                <section className="mx-auto max-w-[1000px]">
                  <h1 className="text-2xl font-semibold">Статьи</h1>
                  <p className="mt-2 text-sm text-muted">Найдено статей: {papers.length}</p>
                  <div className="mt-5 space-y-3">
                    {papers.map((paper) => <PaperCard key={paper.id} paper={paper} selected={selected?.id === paper.id} onOpen={openPaper} />)}
                    {papers.length === 0 && <EmptyPapers mode={submittedFilters.mode} />}
                  </div>
                </section>
              ) : (
                <div className="space-y-5">
                  {/* причина неполной таблицы видна здесь же, а не только на вкладке ответа */}
                  {result.degraded && <VerificationNotice flags={result.unverifiedFlags} degraded errorCode={result.errorCode} />}
                  <ComparisonTable rows={result.compareRows} papers={papers} citations={citations} onOpenPaper={openPaperById} onOpenCitation={openCitation} />
                </div>
              )}
            </div>
          </main>

        </ResizableWorkspace>
      </div>
    </div>
  );
}
