import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { AsyncButton } from "../../components/AsyncButton";
import { CitekeyLink } from "../../components/CitekeyLink";
import { EmptyState } from "../../components/EmptyState";
import { ErrorBanner } from "../../components/ErrorBanner";
import { PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useToast } from "../../components/Toasts";
import { saveBlob } from "../../lib/download";
import { formatDateTime } from "../../lib/format";
import { SETTINGS_TEXT as T } from "../../text";
import { errText, QueryBoundary, SettingsCard } from "./shared";

export function MaintenanceSection() {
  return (
    <>
      <Doctor />
      <Reindex />
      <Normalize />
      <JournalAbbr />
      <Exports />
      <Trash />
    </>
  );
}

// ---- 体检 ----------------------------------------------------------------------

const SEVERITIES = ["error", "warning", "info"] as const;

function Doctor() {
  const [started, setStarted] = useState(false);
  const [all, setAll] = useState(false);
  const report = useQuery({
    queryKey: ["doctor"],
    queryFn: () => unwrap(client.GET("/api/v1/doctor")),
    enabled: started,
  });
  return (
    <SettingsCard title={T.doctorTitle}>
      <div className="settings-row">
        <AsyncButton
          onClick={async () => {
            if (!started) setStarted(true);
            else await report.refetch();
          }}
        >
          {started ? T.doctorRerun : T.doctorRun}
        </AsyncButton>
        <label>
          <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />{" "}
          {T.doctorAll}
        </label>
      </div>
      {started && (
        <QueryBoundary query={report}>
          {(r) => {
            const shown = r.issues.filter((i) => all || i.severity !== "info");
            return (
              <>
                <div className="muted">
                  {SEVERITIES.map((s) => `${T.doctorSeverity[s]} ${r.summary[s] ?? 0}`).join("　")}
                </div>
                {shown.length === 0 && <p>{T.doctorOk}</p>}
                {SEVERITIES.map((sev) => {
                  const items = shown.filter((i) => i.severity === sev);
                  if (items.length === 0) return null;
                  return (
                    <div key={sev} data-severity={sev}>
                      <strong className={`severity-${sev}`}>
                        {T.doctorSeverity[sev]}（{items.length}）
                      </strong>
                      <ul>
                        {items.map((i, idx) => (
                          <li key={idx}>
                            {i.message} <code className="muted">{i.code}</code>
                            {(i.citekeys ?? []).length > 0 && (
                              <>
                                {" "}
                                {(i.citekeys ?? []).slice(0, 5).map((c) => (
                                  <CitekeyLink key={c} citekey={c} />
                                ))}
                                {(i.citekeys ?? []).length > 5 && (
                                  <span className="muted"> …等 {(i.citekeys ?? []).length} 篇</span>
                                )}
                              </>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  );
                })}
              </>
            );
          }}
        </QueryBoundary>
      )}
    </SettingsCard>
  );
}

// ---- 重建索引 ------------------------------------------------------------------

function Reindex() {
  const qc = useQueryClient();
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  return (
    <SettingsCard title={T.indexTitle}>
      <div className="settings-row">
        <AsyncButton
          onClick={async () => {
            setError(null);
            try {
              const r = await unwrap(client.POST("/api/v1/index/rebuild"));
              const errs = r.errors?.length ?? 0;
              setResult(
                T.indexResult(r.added?.length ?? 0, r.updated?.length ?? 0, r.removed?.length ?? 0, r.unchanged ?? 0) +
                  (errs ? `；${T.indexErrors(errs)}` : ""),
              );
              void qc.invalidateQueries({ queryKey: [...qk.papers] });
              void qc.invalidateQueries({ queryKey: [...qk.overview] });
            } catch (e) {
              setError(errText(e));
            }
          }}
        >
          {T.indexRun}
        </AsyncButton>
        {result && <span role="status">{result}</span>}
      </div>
      {error && <ErrorBanner>{error}</ErrorBanner>}
    </SettingsCard>
  );
}

// ---- 规范化表征方法 ------------------------------------------------------------

function Normalize() {
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  return (
    <SettingsCard title={T.normTitle}>
      <div className="settings-row">
        <button type="button" onClick={() => setOpen(true)}>
          {T.normRun}
        </button>
      </div>
      {open && (
        <PlanApplyDialog
          title={T.normTitle}
          plan={() => unwrap(client.POST("/api/v1/maintenance/normalize-characterization/plan", { body: {} }))}
          apply={() => unwrap(client.POST("/api/v1/maintenance/normalize-characterization/apply", { body: {} }))}
          renderPlan={(p) => (
            <>
              {p.edits.length === 0 && <p>{T.normNone}</p>}
              <ul>
                {p.edits.map((e) => (
                  <li key={e.citekey}>
                    <CitekeyLink citekey={e.citekey} />：{e.mapped.join("；")}
                  </li>
                ))}
              </ul>
              {Object.keys(p.unmapped).length > 0 && (
                <p className="warn-text">
                  {T.normUnmapped}：{JSON.stringify(p.unmapped)}
                </p>
              )}
              {p.new_candidates.length > 0 && (
                <p>
                  {T.normCandidates}：{p.new_candidates.join("、")}
                </p>
              )}
              {(p.warnings ?? []).map((w, i) => (
                <p key={i} className="warn-text">
                  {w}
                </p>
              ))}
            </>
          )}
          onClose={() => setOpen(false)}
          onDone={(r) => {
            void qc.invalidateQueries({ queryKey: [...qk.papers] });
            toast({ text: T.normDone(r.changed.length), kind: "ok" });
          }}
        />
      )}
    </SettingsCard>
  );
}

// ---- 改期刊缩写 ----------------------------------------------------------------

function JournalAbbr() {
  const qc = useQueryClient();
  const toast = useToast();
  const [oldAbbr, setOld] = useState("");
  const [newAbbr, setNew] = useState("");
  const [open, setOpen] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const body = { old_abbr: oldAbbr.trim(), new_abbr: newAbbr.trim() };
  return (
    <SettingsCard title={T.abbrTitle}>
      <div className="settings-row">
        <input aria-label={T.abbrOld} placeholder={T.abbrOld} value={oldAbbr} onChange={(e) => setOld(e.target.value)} />
        <span aria-hidden="true">→</span>
        <input aria-label={T.abbrNew} placeholder={T.abbrNew} value={newAbbr} onChange={(e) => setNew(e.target.value)} />
        <button
          type="button"
          onClick={() => {
            if (!body.old_abbr || !body.new_abbr) setFormError(T.abbrRequired);
            else {
              setFormError(null);
              setOpen(true);
            }
          }}
        >
          {T.abbrRun}
        </button>
      </div>
      {formError && <ErrorBanner>{formError}</ErrorBanner>}
      {open && (
        <PlanApplyDialog
          title={T.abbrTitle}
          plan={() => unwrap(client.POST("/api/v1/maintenance/rename-journal-abbr/plan", { body }))}
          apply={() => unwrap(client.POST("/api/v1/maintenance/rename-journal-abbr/apply", { body }))}
          renderPlan={(p) => (
            <>
              <strong>
                {T.abbrRenames}（{p.renames.length}）
              </strong>
              <ul>
                {p.renames.map((r) => (
                  <li key={r.old}>
                    {r.old} → {r.new}
                  </li>
                ))}
              </ul>
              <div className="muted">
                {T.abbrNoteEdits}：{p.note_edits.length}；{T.abbrTopicEdits}：{p.topic_edits.length}
              </div>
              {(p.warnings ?? []).map((w, i) => (
                <p key={i} className="warn-text">
                  {w}
                </p>
              ))}
            </>
          )}
          onClose={() => setOpen(false)}
          onDone={(r) => {
            setOld("");
            setNew("");
            void qc.invalidateQueries({ queryKey: [...qk.papers] });
            void qc.invalidateQueries({ queryKey: [...qk.vocab] });
            toast({ text: T.abbrDone(r.renamed.length), kind: "ok" });
          }}
        />
      )}
    </SettingsCard>
  );
}

// ---- 批量导出 ------------------------------------------------------------------

/** 不加任何条件 = 全部文献（服务端的默认选择条件）。 */
const ALL_PAPERS = { top_journals: false };

type ExportKind = "bib" | "ris" | "xlsx" | "folder";
const EXPORT_KINDS: ExportKind[] = ["bib", "ris", "xlsx", "folder"];

/** 库内导出物的路径形如 `exports/x.bib`；下载接口要的是相对 exports/ 的部分。库外（绝对路径）返回 null。 */
function exportDownloadPath(p: string): string | null {
  return p.startsWith("exports/") ? p.slice("exports/".length) : null;
}

function Exports() {
  const toast = useToast();
  const [kind, setKind] = useState<ExportKind>("bib");
  const [name, setName] = useState("");
  const [dest, setDest] = useState("");
  const [result, setResult] = useState<{ kind: ExportKind; paths: string[]; dest?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [folderOpen, setFolderOpen] = useState(false);

  const isFolder = kind === "folder";
  const folderReq = (apply: boolean) => ({ selection: ALL_PAPERS, dest: dest.trim(), apply });

  const run = async () => {
    setError(null);
    setResult(null);
    if (isFolder) {
      if (!dest.trim()) {
        setError(T.exportDestRequired);
        return;
      }
      setFolderOpen(true);
      return;
    }
    try {
      const r = await unwrap(
        client.POST("/api/v1/exports/{kind}", {
          params: { path: { kind } },
          body: { selection: ALL_PAPERS, name: name.trim() || undefined, apply: false },
        }),
      );
      setResult({ kind, paths: r.paths ?? [] });
      toast({ text: T.exportDone, kind: "ok" });
    } catch (e) {
      setError(errText(e));
    }
  };

  const download = async (rel: string) => {
    try {
      const blob = await unwrap(
        client.GET("/api/v1/exports/{path}", { params: { path: { path: rel } }, parseAs: "blob" }),
      );
      saveBlob(blob as Blob, rel.split("/").pop() ?? rel);
    } catch (e) {
      setError(errText(e));
    }
  };

  return (
    <SettingsCard title={T.exportTitle}>
      <div className="settings-row">
        <label>
          {T.exportKind}{" "}
          <select value={kind} onChange={(e) => setKind(e.target.value as ExportKind)}>
            {EXPORT_KINDS.map((k) => (
              <option key={k} value={k}>
                {T.exportKinds[k]}
              </option>
            ))}
          </select>
        </label>
        {isFolder ? (
          <input
            aria-label={T.exportDest}
            placeholder={T.exportDest}
            size={44}
            value={dest}
            onChange={(e) => setDest(e.target.value)}
          />
        ) : (
          <input aria-label={T.exportName} placeholder={T.exportName} value={name} onChange={(e) => setName(e.target.value)} />
        )}
        <AsyncButton className="primary" onClick={run}>
          {T.exportRun}
        </AsyncButton>
      </div>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {result && (
        <ul aria-label={T.exportDone}>
          {result.dest && <li>{T.exportFolderDone(result.dest)}</li>}
          {!result.dest &&
            result.paths.map((p) => {
              const rel = exportDownloadPath(p);
              return (
                <li key={p}>
                  <code>{p}</code>{" "}
                  {rel ? (
                    <button type="button" onClick={() => void download(rel)}>
                      {T.exportDownload}
                    </button>
                  ) : (
                    <span className="muted">{T.exportNoDownload}</span>
                  )}
                </li>
              );
            })}
        </ul>
      )}
      {folderOpen && (
        <PlanApplyDialog
          title={T.exportFolderTitle}
          plan={() => unwrap(client.POST("/api/v1/exports/{kind}", { params: { path: { kind: "folder" } }, body: folderReq(false) }))}
          apply={() => unwrap(client.POST("/api/v1/exports/{kind}", { params: { path: { kind: "folder" } }, body: folderReq(true) }))}
          renderPlan={(r) => (
            <>
              <div>
                {T.exportDest}：<code>{r.folder_plan?.dest ?? dest}</code>
              </div>
              <div>{T.exportItems(r.folder_plan?.items?.length ?? 0)}</div>
              {(r.folder_plan?.warnings ?? []).map((w, i) => (
                <p key={i} className="warn-text">
                  {w}
                </p>
              ))}
            </>
          )}
          onClose={() => setFolderOpen(false)}
          onDone={(r) => {
            setResult({ kind: "folder", paths: r.paths ?? [], dest: r.folder_plan?.dest ?? dest });
            toast({ text: T.exportDone, kind: "ok" });
          }}
        />
      )}
    </SettingsCard>
  );
}

// ---- 回收区 --------------------------------------------------------------------

const TRASH_QUERY = ["maintenance", "trash"] as const;

function Trash() {
  const qc = useQueryClient();
  const toast = useToast();
  const trash = useQuery({
    queryKey: TRASH_QUERY,
    queryFn: () => unwrap(client.GET("/api/v1/maintenance/trash")),
  });
  const [restoring, setRestoring] = useState<string | null>(null);
  return (
    <SettingsCard title={T.trashTitle}>
      <QueryBoundary query={trash}>
        {(items) =>
          items.length === 0 ? (
            <EmptyState text={T.trashEmpty} />
          ) : (
            <table className="settings-table">
              <thead>
                <tr>
                  <th>{T.trashColTime}</th>
                  <th>{T.trashColFiles}</th>
                  <th>{T.trashColOp}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {items.map((t) => (
                  <tr key={t.trash_id}>
                    <td>{formatDateTime(t.created)}</td>
                    <td>
                      {t.files.slice(0, 3).map((f) => (
                        <div key={f}>
                          <code>{f}</code>
                        </div>
                      ))}
                      {t.files.length > 3 && <span className="muted">…等 {t.files.length} 个文件</span>}
                    </td>
                    <td>{t.operation}</td>
                    <td>
                      <button type="button" onClick={() => setRestoring(t.trash_id)}>
                        {T.trashRestore}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        }
      </QueryBoundary>
      {restoring && (
        <PlanApplyDialog
          title={T.trashRestoreTitle}
          plan={() => unwrap(client.POST("/api/v1/maintenance/restore/plan", { body: { trash_id: restoring } }))}
          apply={() => unwrap(client.POST("/api/v1/maintenance/restore/apply", { body: { trash_id: restoring } }))}
          renderPlan={(p) => (
            <>
              <ul>
                {p.files.map((f) => (
                  <li key={f}>
                    <code>{f}</code>
                  </li>
                ))}
              </ul>
              {p.conflicts.length > 0 && (
                <div className="warn-text">
                  {T.trashConflicts}
                  <ul>
                    {p.conflicts.map((f) => (
                      <li key={f}>
                        <code>{f}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {p.performance_rows > 0 && <p>{T.trashPerf(p.performance_rows)}</p>}
            </>
          )}
          onClose={() => setRestoring(null)}
          onDone={(r) => {
            void qc.invalidateQueries({ queryKey: [...TRASH_QUERY] });
            void qc.invalidateQueries({ queryKey: [...qk.papers] });
            void qc.invalidateQueries({ queryKey: [...qk.overview] });
            toast({ text: T.trashRestored(r.restored.length), kind: "ok" });
          }}
        />
      )}
    </SettingsCard>
  );
}
