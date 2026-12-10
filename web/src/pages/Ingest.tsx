import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { DropZone } from "../components/DropZone";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { useIngestFlow } from "../components/IngestFlow";
import { PlanApplyDialog } from "../components/PlanApplyDialog";
import { ReviewDetail } from "../components/ReviewDetail";
import { UrlIngest } from "../components/UrlIngest";
import { useToast } from "../components/Toasts";
import { formatDateTime } from "../lib/format";
import { COMMON_TEXT, ERROR_TEXT, INGEST_TEXT, REVIEW_KIND_LABELS } from "../text";

type ReviewKind = components["schemas"]["ReviewItem"]["kind"];
const KINDS = Object.keys(REVIEW_KIND_LABELS) as ReviewKind[];

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function errText(e: unknown): string {
  return e instanceof ApiError ? e.message : ERROR_TEXT.unknown;
}

function InboxPanel({ onPreview }: { onPreview: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [clearing, setClearing] = useState(false);
  const inbox = useQuery({
    queryKey: [...qk.inbox],
    queryFn: () => unwrap(client.GET("/api/v1/inbox")),
  });
  const files = inbox.data ?? [];
  const refresh = () =>
    Promise.all([qk.inbox, qk.overview].map((k) => qc.invalidateQueries({ queryKey: [...k] })));

  return (
    <section className="page-stack" aria-label="inbox">
      <h3>inbox</h3>
      <DropZone />
      <div className="filter-row">
        <button type="button" className="primary" disabled={files.length === 0} onClick={onPreview}>
          {INGEST_TEXT.previewIngest}
        </button>
        <button type="button" disabled={files.length === 0} onClick={() => setClearing(true)}>
          {INGEST_TEXT.clearInbox}
        </button>
      </div>
      {inbox.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {inbox.isError && <ErrorBanner>{errText(inbox.error)}</ErrorBanner>}
      {inbox.isSuccess && files.length === 0 && <EmptyState text={INGEST_TEXT.inboxEmpty} />}
      {files.length > 0 && (
        <table className="jobs-table">
          <thead>
            <tr>
              <th>{INGEST_TEXT.colName}</th>
              <th>{INGEST_TEXT.colSize}</th>
              <th>{INGEST_TEXT.colTime}</th>
            </tr>
          </thead>
          <tbody>
            {files.map((f) => (
              <tr key={f.path}>
                <td>{f.path}</td>
                <td>{formatSize(f.size)}</td>
                <td>{formatDateTime(f.modified)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {clearing && (
        <PlanApplyDialog
          title={INGEST_TEXT.clearInbox}
          danger
          plan={() => unwrap(client.POST("/api/v1/maintenance/clear-inbox/plan", { body: { confirm: false } }))}
          apply={(confirmed) =>
            unwrap(client.POST("/api/v1/maintenance/clear-inbox/apply", { body: { confirm: confirmed } }))
          }
          renderPlan={(p) => (
            <>
              <p>{INGEST_TEXT.clearBody(p.files.length)}</p>
              <ul className="file-list">
                {p.files.map((f) => (
                  <li key={f}>{f}</li>
                ))}
              </ul>
            </>
          )}
          onDone={(r) => {
            toast({ text: INGEST_TEXT.clearDone(r.moved.length), kind: "ok" });
            void refresh();
          }}
          onClose={() => setClearing(false)}
        />
      )}
    </section>
  );
}

function ReviewPanel({ activeId }: { activeId: string | undefined }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const [kind, setKind] = useState<ReviewKind | null>(null);
  const list = useQuery({
    queryKey: [...qk.reviews, "list", kind],
    queryFn: () =>
      unwrap(client.GET("/api/v1/reviews", { params: { query: { status: "open", kind: kind ?? undefined } } })),
  });
  const items = list.data ?? [];

  const afterResolve = (resolvedId: string) => {
    // 先按当前队列顺序挑出下一条未决项，再刷新数据
    const others = items.filter((i) => i.id !== resolvedId);
    const idx = items.findIndex((i) => i.id === resolvedId);
    const next = others.find((_, i) => i >= idx) ?? others[0];
    for (const k of [qk.reviews, qk.overview, qk.papers, qk.inbox, qk.recent]) {
      void qc.invalidateQueries({ queryKey: [...k] });
    }
    if (next) navigate(`/ingest/review/${next.id}`);
    else {
      navigate("/ingest");
      toast({ text: INGEST_TEXT.noMoreReviews, kind: "info" });
    }
  };

  return (
    <section className="page-stack" aria-label={INGEST_TEXT.reviews}>
      <h3>{INGEST_TEXT.reviews}</h3>
      {activeId && (
        <ReviewDetail id={activeId} onResolved={(r) => afterResolve(r.item.id)} onClose={() => navigate("/ingest")} />
      )}
      <div className="filter-chips" role="group" aria-label={INGEST_TEXT.kindFilter}>
        <button type="button" aria-pressed={kind === null} onClick={() => setKind(null)}>
          {INGEST_TEXT.allKinds}
        </button>
        {KINDS.map((k) => (
          <button key={k} type="button" aria-pressed={kind === k} onClick={() => setKind(k)}>
            {REVIEW_KIND_LABELS[k]}
          </button>
        ))}
      </div>
      {list.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {list.isError && <ErrorBanner>{errText(list.error)}</ErrorBanner>}
      {list.isSuccess && items.length === 0 && <EmptyState text={INGEST_TEXT.reviewsEmpty} />}
      {items.map((it) => {
        const payload = it.payload as { message?: unknown; source?: { original_name?: unknown } };
        const name = typeof payload.source?.original_name === "string" ? payload.source.original_name : "";
        const msg = typeof payload.message === "string" ? payload.message : "";
        return (
          <Link
            key={it.id}
            to={`/ingest/review/${it.id}`}
            className={it.id === activeId ? "review-row active" : "review-row"}
          >
            <span className="status-tag">{REVIEW_KIND_LABELS[it.kind]}</span>
            <span className="review-row-main">
              <span>{name}</span>
              <span className="muted">{msg}</span>
            </span>
            <span className="muted">{formatDateTime(it.created_at)}</span>
          </Link>
        );
      })}
    </section>
  );
}

/** 入库与审核：左 inbox，右审核队列；`/ingest/review/:id` 时在右栏展开该条（规格 09 第 6.4 节）。 */
export default function Ingest() {
  const { id } = useParams();
  const flow = useIngestFlow();
  return (
    <div className="page-stack">
      {flow.node}
      <div className="two-col">
        <div className="page-stack">
          <InboxPanel onPreview={flow.openPreview} />
          <UrlIngest />
        </div>
        <ReviewPanel activeId={id} />
      </div>
    </div>
  );
}
