import { useQueryClient } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import type { components } from "../../api/schema";
import { AsyncButton } from "../../components/AsyncButton";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useToast } from "../../components/Toasts";
import { wordErrorText, type WordDocInfo } from "../../lib/word";
import { WORD_TEXT } from "../../text";

type DocStatus = components["schemas"]["DocStatus"];

export function docWarnings(s: DocStatus): string[] {
  const out: string[] = [];
  if (s.track_revisions) out.push(WORD_TEXT.warnTrack);
  if ((s.unknown ?? []).length > 0) out.push(WORD_TEXT.warnUnknown(s.unknown!.length));
  if ((s.missing ?? []).length > 0) out.push(WORD_TEXT.warnMissing(s.missing!.length));
  if (s.other_story_citations > 0) out.push(WORD_TEXT.warnOtherStory(s.other_story_citations));
  if (s.document.read_only || s.document.protected) out.push(WORD_TEXT.warnReadOnly);
  out.push(...(s.warnings ?? []));
  return out;
}

interface Props {
  /** Word 状态查询的错误（未连接时有值） */
  statusError: unknown;
  statusPending: boolean;
  documents: WordDocInfo[];
  shown: WordDocInfo | undefined;
  doc: string | undefined;
  onSelect: (key: string) => void;
  onRedetect: () => void;
  docStatus: DocStatus | undefined;
  docError: unknown;
  styleName: string | null;
}

/** 卡片 1：文档。未连接时显示原因与"重新检测"；连接后文档下拉、状态行与"更新编号与参考文献"。 */
export function DocCard({
  statusError,
  statusPending,
  documents,
  shown,
  doc,
  onSelect,
  onRedetect,
  docStatus,
  docError,
  styleName,
}: Props) {
  const toast = useToast();
  const qc = useQueryClient();

  const refresh = async () => {
    try {
      const r = await unwrap(
        client.POST("/api/v1/word/refresh", { body: doc ? { doc } : {} }),
      );
      toast({ text: WORD_TEXT.refreshed(r.citations, r.references), kind: "ok" });
      void qc.invalidateQueries({ queryKey: [...qk.word] });
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };

  return (
    <section className="card word-card" aria-label={WORD_TEXT.docTitle}>
      <div className="row-between">
        <h4>{WORD_TEXT.docTitle}</h4>
        <button type="button" onClick={onRedetect}>
          {WORD_TEXT.redetect}
        </button>
      </div>
      {statusPending && <div className="muted">{WORD_TEXT.detecting}</div>}
      {!!statusError && <ErrorBanner tone="warn">{wordErrorText(statusError)}</ErrorBanner>}
      {!statusPending && !statusError && (
        <div className="form-stack">
          <label>
            {WORD_TEXT.docSelect}
            <select
              value={shown?.key ?? ""}
              title={shown?.path ?? undefined}
              onChange={(e) => onSelect(e.target.value)}
            >
              {documents.map((d) => (
                <option key={d.key} value={d.key} title={d.path ?? undefined}>
                  {d.name}
                  {d.active ? WORD_TEXT.docActive : ""}
                  {d.saved ? "" : WORD_TEXT.docUnsaved}
                </option>
              ))}
            </select>
          </label>
          {!!docError && <ErrorBanner tone="warn">{wordErrorText(docError)}</ErrorBanner>}
          {docStatus && (
            <>
              <div className="row-gap">
                <span>{styleName ? WORD_TEXT.styleLine(styleName) : WORD_TEXT.styleNone}</span>
                <span className="muted">{WORD_TEXT.countsLine(docStatus.citations, docStatus.references)}</span>
              </div>
              {docWarnings(docStatus).length > 0 && (
                <ul className="plain-list warn-text" data-testid="word-warnings">
                  {docWarnings(docStatus).map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              )}
            </>
          )}
          <div>
            <AsyncButton onClick={refresh}>{WORD_TEXT.refresh}</AsyncButton>
          </div>
        </div>
      )}
    </section>
  );
}
