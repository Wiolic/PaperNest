import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import { useOpenFile } from "../lib/openFile";
import { OPEN_PARAM, useClosePaper, useOpenPaper } from "../lib/openPaper";
import { isWebUrl, openOriginal, useOpenSnapshot } from "../lib/openWeb";
import {
  COMMON_TEXT,
  ERROR_TEXT,
  entryTypeLabel,
  isPlainPaper,
  LIBRARY_TEXT,
  PANE_TEXT,
  PAPER_TYPE_LABELS,
  WEB_TEXT,
} from "../text";
import { ErrorBanner } from "./ErrorBanner";
import { JobProgress } from "./JobProgress";
import { MarkdownView } from "./MarkdownView";
import { PaperActionDialog, type PaperAction } from "./PaperActionDialogs";
import { useToast } from "./Toasts";

const AUTHOR_FOLD = 8;

const MENU: { action: PaperAction; label: string }[] = [
  { action: "regenerate", label: PANE_TEXT.regenerate },
  { action: "performance", label: PANE_TEXT.performance },
  { action: "rename", label: PANE_TEXT.rename },
  { action: "merge", label: PANE_TEXT.merge },
  { action: "delete", label: PANE_TEXT.delete },
  { action: "enrich", label: PANE_TEXT.enrich },
];

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="pane-field">
      <span className="muted">{label}：</span>
      {children}
    </div>
  );
}

function PaneBody({ citekey }: { citekey: string }) {
  const toast = useToast();
  const close = useClosePaper();
  const openPaper = useOpenPaper();
  const openFile = useOpenFile();
  const openSnapshot = useOpenSnapshot();
  const [menuOpen, setMenuOpen] = useState(false);
  const [dialog, setDialog] = useState<PaperAction | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [allAuthors, setAllAuthors] = useState(false);

  const q = useQuery({
    queryKey: [...qk.paper(citekey)],
    queryFn: () => unwrap(client.GET("/api/v1/papers/{ck}", { params: { path: { ck: citekey } } })),
  });

  if (q.isPending) return <div className="muted pane-pad">{COMMON_TEXT.loading}</div>;
  if (q.isError) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return (
      <div className="pane-pad">
        {notFound ? (
          <p role="status">{PANE_TEXT.notFound}</p>
        ) : (
          <ErrorBanner>{q.error instanceof ApiError ? q.error.message : ERROR_TEXT.unknown}</ErrorBanner>
        )}
      </div>
    );
  }

  const d = q.data;
  const p = d.paper;
  const isWeb = p.entry_type === "webpage";
  const hasSnapshot = !!d.main_file && d.main_file.toLowerCase().endsWith(".html");
  const hasPdf = !!d.main_file && d.main_file.toLowerCase().endsWith(".pdf");
  const siCount = (d.si_files ?? p.si_files ?? []).length;
  const authors = allAuthors ? p.authors : p.authors.slice(0, AUTHOR_FOLD);
  const vol = p.volume ? `${p.volume}${p.issue ? `(${p.issue})` : ""}` : "";
  const ref = [p.journal || LIBRARY_TEXT.journalUnknown, p.year ?? LIBRARY_TEXT.yearUnknown, [vol, p.pages].filter(Boolean).join(", ")]
    .filter((x) => x !== "")
    .join(" · ");
  const hasDoi = !!p.doi && p.doi.trim().toUpperCase() !== "N/A";
  const sections = (d.sections ?? []).filter((s) => s.heading || s.content.trim());

  const copyKey = () => {
    void navigator.clipboard?.writeText(p.citekey).then(
      () => toast({ text: PANE_TEXT.copied, kind: "ok", timeoutMs: 2000 }),
      () => undefined,
    );
  };

  return (
    <div className="pane-pad">
      <h2 className="pane-title">{p.title}</h2>
      <div className="muted">{ref}</div>
      {p.authors.length > 0 && (
        <div className="pane-field">
          {authors.join("，")}
          {p.authors.length > AUTHOR_FOLD && (
            <>
              {!allAuthors && "… "}
              <button type="button" className="link-button" onClick={() => setAllAuthors((v) => !v)}>
                {allAuthors ? PANE_TEXT.authorsLess : PANE_TEXT.authorsMore(p.authors.length - AUTHOR_FOLD)}
              </button>
            </>
          )}
        </div>
      )}
      {hasDoi && (
        <div className="pane-field">
          <a href={`https://doi.org/${p.doi}`} target="_blank" rel="noopener noreferrer">
            https://doi.org/{p.doi}
          </a>
        </div>
      )}
      {p.tags.length > 0 && (
        <div className="tag-chips" aria-label={PANE_TEXT.tags}>
          {p.tags.map((t) => (
            <span key={t} className="tag-chip">
              {t}
            </span>
          ))}
        </div>
      )}
      {!isPlainPaper(p.entry_type) && (
        <Field label={WEB_TEXT.entryType}>
          <span className="status-tag">{entryTypeLabel(p.entry_type)}</span>
        </Field>
      )}
      {isWeb && isWebUrl(p.url) && (
        <div className="pane-field pane-url">
          <a href={p.url} target="_blank" rel="noopener noreferrer">
            {p.url}
          </a>
          {p.accessed && <span className="muted">（访问于 {p.accessed}）</span>}
        </div>
      )}
      {p.type && <Field label={PANE_TEXT.type}>{PAPER_TYPE_LABELS[p.type]}</Field>}
      {p.methods && <Field label={PANE_TEXT.methods}>{p.methods}</Field>}
      {p.characterization.length > 0 && (
        <Field label={PANE_TEXT.characterization}>{p.characterization.join("、")}</Field>
      )}
      {p.system && <Field label={PANE_TEXT.system}>{p.system}</Field>}

      <div className="pane-actions">
        {isWeb ? (
          <>
            <button type="button" disabled={!isWebUrl(p.url)} onClick={() => p.url && openOriginal(p.url)}>
              {WEB_TEXT.openWeb}
            </button>
            <button type="button" disabled={!hasSnapshot} onClick={() => void openSnapshot(p.citekey)}>
              {WEB_TEXT.snapshot}
            </button>
          </>
        ) : hasPdf ? (
          <button type="button" onClick={() => void openFile(p.citekey, "pdf")}>
            {PANE_TEXT.openPdf}
          </button>
        ) : (
          <button type="button" disabled>
            {PANE_TEXT.noPdf}
          </button>
        )}
        {Array.from({ length: siCount }, (_, i) => (
          <button key={i} type="button" onClick={() => void openFile(p.citekey, "si", i + 1)}>
            {PANE_TEXT.openSi(i + 1)}
          </button>
        ))}
        <button type="button" onClick={() => void openFile(p.citekey, "note")}>
          {PANE_TEXT.openNote}
        </button>
        <button type="button" onClick={copyKey}>
          {PANE_TEXT.copyKey}
        </button>
        <span className="menu-wrap">
          <button type="button" aria-haspopup="menu" aria-expanded={menuOpen} onClick={() => setMenuOpen((v) => !v)}>
            {PANE_TEXT.more}
          </button>
          {menuOpen && (
            <ul className="menu" role="menu">
              {MENU.map((m) => (
                <li key={m.action} role="none">
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      setDialog(m.action);
                    }}
                  >
                    {m.label}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </span>
      </div>

      {jobId && <JobProgress jobId={jobId} onFinished={() => setJobId(null)} />}

      <div className="pane-body">
        {sections.length > 0 ? (
          sections.map((s, i) => (
            <section key={`${s.id ?? "x"}-${i}`}>
              {s.heading && <h3>{s.heading}</h3>}
              <MarkdownView text={s.content} />
            </section>
          ))
        ) : d.body.trim() ? (
          <MarkdownView text={d.body} />
        ) : (
          <p className="muted">{PANE_TEXT.noBody}</p>
        )}
      </div>

      {dialog && (
        <PaperActionDialog
          action={dialog}
          citekey={p.citekey}
          onClose={() => setDialog(null)}
          onJob={setJobId}
          onRenamed={(next) => openPaper(next)}
          onGone={close}
        />
      )}
    </div>
  );
}

/**
 * 全局阅读窗格（规格 09 第 6.3 节）：由 URL 的 `open` 参数驱动，挂在 Layout 里，任意页面都能打开。
 * 外壳在换篇时保持挂载（不重播滑入动画），内容按 citekey 重建。
 */
export function ReadingPane() {
  const [params] = useSearchParams();
  const citekey = params.get(OPEN_PARAM);
  const close = useClosePaper();
  const ref = useRef<HTMLElement>(null);
  const open = !!citekey;

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      // 有对话框开着时，Esc 只关对话框
      if (document.querySelector(".modal-backdrop")) return;
      close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);

  useEffect(() => {
    if (open) ref.current?.focus();
  }, [open]);

  if (!citekey) return null;
  return (
    <div className="pane-layer">
      <div className="pane-mask" data-testid="pane-mask" onClick={close} />
      <aside className="pane" role="complementary" aria-label={PANE_TEXT.label} tabIndex={-1} ref={ref}>
        <button type="button" className="pane-close" aria-label={PANE_TEXT.close} onClick={close}>
          ×
        </button>
        <PaneBody key={citekey} citekey={citekey} />
      </aside>
    </div>
  );
}
