import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { JobProgress } from "../components/JobProgress";
import { PlanApplyDialog } from "../components/PlanApplyDialog";
import { CitekeyLink } from "../components/CitekeyLink";
import { emptySelection, SelectionFields, toSelection, type SelectionDraft } from "../components/SelectionFields";
import { errorText } from "../lib/errorText";
import { formatDateTime } from "../lib/format";
import { COMMON_TEXT, TOPICS_TEXT } from "../text";

type PaperSelection = components["schemas"]["PaperSelection"];

const fetchDigest = (selection: PaperSelection) =>
  unwrap(client.POST("/api/v1/topics/digest", { body: selection }));
type Digest = Awaited<ReturnType<typeof fetchDigest>>;

function DigestView({ digest }: { digest: Digest }) {
  return (
    <div className="page-stack">
      <p>{digest.papers.length > 0 ? TOPICS_TEXT.digestCount(digest.papers.length) : TOPICS_TEXT.digestEmpty}</p>
      {digest.papers.length > 0 && (
        <ul className="plain-list digest-list">
          {digest.papers.map((p) => (
            <li key={p.citekey}>
              <CitekeyLink citekey={p.citekey} /> {p.title}
              <span className="muted">
                {" "}
                · {p.journal ?? "期刊未知"} · {p.year ?? "年份未知"}
              </span>
            </li>
          ))}
        </ul>
      )}
      {(digest.duplicates?.length ?? 0) > 0 && (
        <div className="warn-text">
          <strong>{TOPICS_TEXT.duplicates}</strong>
          <ul>
            {digest.duplicates!.map((d) => (
              <li key={`${d.a}-${d.b}`}>
                {d.a} ≈ {d.b}（{d.similarity.toFixed(2)}）
              </li>
            ))}
          </ul>
        </div>
      )}
      {(digest.warnings?.length ?? 0) > 0 && (
        <div className="warn-text">
          <ul>
            {digest.warnings!.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function NewTopic({ onDrafting }: { onDrafting: (name: string, jobId: string) => void }) {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [selection, setSelection] = useState<SelectionDraft>(emptySelection);
  const [draft, setDraft] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ name: string; draft: boolean; selection: PaperSelection } | null>(null);

  const preview = () => {
    setError(null);
    if (!name.trim()) return setError(TOPICS_TEXT.needName);
    if (!selection.tags.trim() && !selection.keywordRegex.trim()) return setError(TOPICS_TEXT.needSelection);
    setDialog({ name: name.trim(), draft, selection: toSelection(selection) });
  };

  return (
    <section className="card form-stack">
      <h4>{TOPICS_TEXT.newTopic}</h4>
      <label>
        {TOPICS_TEXT.name}
        <input value={name} placeholder={TOPICS_TEXT.namePlaceholder} onChange={(e) => setName(e.target.value)} />
      </label>
      <SelectionFields basic value={selection} onChange={setSelection} />
      <label className="inline-check">
        <input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} />
        {TOPICS_TEXT.draftWithLlm}
      </label>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <div className="row-gap">
        <button type="button" className="primary" onClick={preview}>
          {TOPICS_TEXT.preview}
        </button>
        <button
          type="button"
          onClick={() => {
            if (!name.trim()) return setError(TOPICS_TEXT.needName);
            navigate(`/topics/${encodeURIComponent(name.trim())}`);
          }}
        >
          {TOPICS_TEXT.blank}
        </button>
      </div>
      {dialog && (
        <PlanApplyDialog<Digest, { job_id?: string }>
          title={dialog.draft ? TOPICS_TEXT.startDraft : TOPICS_TEXT.digestTitle}
          jobLabel={TOPICS_TEXT.drafting(dialog.name)}
          confirmText={dialog.draft ? TOPICS_TEXT.startDraft : TOPICS_TEXT.digestClose}
          plan={() => fetchDigest(dialog.selection)}
          renderPlan={(d) => (
            <>
              <DigestView digest={d} />
              {!dialog.draft && <p className="muted">{TOPICS_TEXT.digestOnlyHint}</p>}
            </>
          )}
          apply={async () => {
            if (!dialog.draft) return {};
            return unwrap(
              client.POST("/api/v1/topics/{name}/draft", {
                params: { path: { name: dialog.name } },
                body: { selection: dialog.selection },
              }),
            );
          }}
          onJob={(jobId) => onDrafting(dialog.name, jobId)}
          onClose={() => setDialog(null)}
        />
      )}
    </section>
  );
}

export default function Topics() {
  const [creating, setCreating] = useState(false);
  const [drafting, setDrafting] = useState<{ name: string; jobId: string } | null>(null);
  const [draftDone, setDraftDone] = useState(false);
  const q = useQuery({
    queryKey: [...qk.topics, "list"],
    queryFn: () => unwrap(client.GET("/api/v1/topics")),
  });

  return (
    <div className="page-stack">
      <div className="row-between">
        <span />
        <button type="button" className="primary" onClick={() => setCreating((v) => !v)}>
          {TOPICS_TEXT.newTopic}
        </button>
      </div>

      {creating && (
        <NewTopic
          onDrafting={(name, jobId) => {
            setDrafting({ name, jobId });
            setDraftDone(false);
            setCreating(false);
          }}
        />
      )}

      {drafting && (
        <section className="card">
          <div className="row-between">
            <strong>{TOPICS_TEXT.drafting(drafting.name)}</strong>
            {draftDone && <Link to={`/topics/${encodeURIComponent(drafting.name)}`}>{TOPICS_TEXT.openDraft}</Link>}
          </div>
          <JobProgress key={drafting.jobId} jobId={drafting.jobId} onFinished={() => setDraftDone(true)} />
        </section>
      )}

      {q.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {q.isError && <ErrorBanner>{errorText(q.error)}</ErrorBanner>}
      {q.isSuccess && q.data.length === 0 && !creating && (
        <EmptyState text={TOPICS_TEXT.empty} action={{ label: TOPICS_TEXT.newTopic, onClick: () => setCreating(true) }} />
      )}
      {q.isSuccess && q.data.length > 0 && (
        <table className="jobs-table">
          <thead>
            <tr>
              <th>{TOPICS_TEXT.colName}</th>
              <th>{TOPICS_TEXT.colCitekeys}</th>
              <th>{TOPICS_TEXT.colMissing}</th>
              <th>{TOPICS_TEXT.colModified}</th>
              <th>{TOPICS_TEXT.colFlags}</th>
            </tr>
          </thead>
          <tbody>
            {q.data.map((t) => (
              <tr key={t.slug}>
                <td>
                  <Link to={`/topics/${encodeURIComponent(t.slug)}`}>{t.slug}</Link>
                </td>
                <td>{t.citekeys}</td>
                <td className={t.missing > 0 ? "warn-text" : ""}>{t.missing > 0 ? t.missing : "—"}</td>
                <td>{formatDateTime(t.modified)}</td>
                <td>
                  {t.has_draft && <span className="status-tag queued">{TOPICS_TEXT.hasDraft}</span>}{" "}
                  {t.has_docx && <span className="status-tag succeeded">{TOPICS_TEXT.hasDocx}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
