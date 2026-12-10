import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { useOpenPaper } from "../lib/openPaper";
import {
  COMMON_TEXT,
  ERROR_TEXT,
  INGEST_TEXT,
  REVIEW_ACTION_LABELS,
  REVIEW_KIND_LABELS,
  UI_TEXT,
  WEB_TEXT,
  type ResolveBody,
} from "../text";
import { AsyncButton } from "./AsyncButton";
import { CitekeyLink } from "./CitekeyLink";
import { ConfirmDialog } from "./ConfirmDialog";
import { ErrorBanner } from "./ErrorBanner";
import { useToast } from "./Toasts";

type ResolveResult = components["schemas"]["ResolveResult"];
type Payload = Record<string, unknown>;
type FieldName = "title" | "year" | "journal" | "journal_abbr" | "condensed_title" | "doi" | "citekey";

/**
 * 各裁决需要的输入框。键取自生成的判别联合：后端新增 action 时这里会编译报错，提醒补充。
 * `ingest` 的字段只在"元数据缺失"一类里显示（其余种类的入库不需要参数）。
 */
const ACTION_FIELDS: Record<ResolveBody["action"], readonly FieldName[]> = {
  skip: [],
  exclude: [],
  keep: [],
  ingest: ["title", "year", "journal", "journal_abbr", "condensed_title"],
  use_doi: ["doi"],
  no_doi: [],
  bind: ["citekey"],
  ingest_as_paper: [],
  retry: [],
};
const REQUIRED: Partial<Record<ResolveBody["action"], FieldName>> = { use_doi: "doi", bind: "citekey" };
const FIELD_LABEL: Record<FieldName, string> = {
  title: WEB_TEXT.webTitle,
  year: INGEST_TEXT.year,
  journal: INGEST_TEXT.journal,
  journal_abbr: INGEST_TEXT.journalAbbr,
  condensed_title: INGEST_TEXT.condensedTitle,
  doi: INGEST_TEXT.doi,
  citekey: INGEST_TEXT.citekey,
};

/** 网页快照的审核条目（标题缺失时可在这里补标题，只对网页条目生效）。 */
const isWebItem = (payload: Payload): boolean => rec(rec(payload.source).web).kind === "webpage";

const isAction = (a: string): a is ResolveBody["action"] => a in ACTION_FIELDS;
const rec = (v: unknown): Payload => (v && typeof v === "object" && !Array.isArray(v) ? (v as Payload) : {});
const str = (v: unknown): string => (typeof v === "string" ? v : typeof v === "number" ? String(v) : "");

function initialFields(kind: string, payload: Payload): Record<FieldName, string> {
  const f: Record<FieldName, string> = { title: "", year: "", journal: "", journal_abbr: "", condensed_title: "", doi: "", citekey: "" };
  const cur = rec(payload.current);
  if (kind === "metadata_missing") {
    if (isWebItem(payload)) f.title = str(cur.title);
    f.year = str(cur.year);
    f.journal = str(cur.journal);
    f.journal_abbr = str(cur.journal_abbr);
  }
  if (kind === "doi_unverified") f.doi = str(payload.found_doi) || str(payload.extracted_doi);
  if (kind === "si_pairing") {
    const first = Array.isArray(payload.candidates) ? payload.candidates[0] : undefined;
    if (Array.isArray(first)) f.citekey = str(first[0]);
  }
  return f;
}

function buildBody(
  action: ResolveBody["action"],
  kind: string,
  f: Record<FieldName, string>,
  web: boolean,
): ResolveBody {
  switch (action) {
    case "ingest": {
      const body: components["schemas"]["IngestMeta"] = { action };
      if (kind === "metadata_missing") {
        const year = Number(f.year);
        if (web && f.title.trim()) body.title = f.title.trim();
        if (f.year.trim() !== "" && Number.isInteger(year)) body.year = year;
        if (f.journal.trim()) body.journal = f.journal.trim();
        if (f.journal_abbr.trim()) body.journal_abbr = f.journal_abbr.trim();
        if (f.condensed_title.trim()) body.condensed_title = f.condensed_title.trim();
      }
      return body;
    }
    case "use_doi":
      return { action, doi: f.doi.trim() };
    case "bind":
      return { action, citekey: f.citekey.trim() };
    default:
      return { action };
  }
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="pane-field">
      <span className="muted">{label}：</span>
      {children}
    </div>
  );
}

function PaperBox({ heading, title, journal, year, doi, extra }: {
  heading: string;
  title: string;
  journal: string;
  year: string;
  doi: string;
  extra?: ReactNode;
}) {
  return (
    <div className="card review-box">
      <strong>{heading}</strong>
      <Row label={INGEST_TEXT.titleLabel}>{title || "—"}</Row>
      <Row label={INGEST_TEXT.journalLabel}>{journal || "—"}</Row>
      <Row label={INGEST_TEXT.yearLabel}>{year || "—"}</Row>
      <Row label={INGEST_TEXT.doiLabel}>{doi || "—"}</Row>
      {extra}
    </div>
  );
}

/** 疑似重复：并排显示新文件与库内已有那篇（后者可点开阅读窗格）。 */
function DuplicateView({ payload }: { payload: Payload }) {
  const match = str(payload.match);
  const resolved = rec(payload.resolved);
  const existing = useQuery({
    queryKey: [...qk.paper(match)],
    queryFn: () => unwrap(client.GET("/api/v1/papers/{ck}", { params: { path: { ck: match } } })),
    enabled: match !== "",
  });
  const p = existing.data?.paper;
  const sim = typeof payload.similarity === "number" ? payload.similarity : null;
  return (
    <div className="review-compare">
      <PaperBox
        heading={INGEST_TEXT.newFile}
        title={str(resolved.title)}
        journal={str(resolved.journal)}
        year={str(resolved.year)}
        doi={str(payload.new_doi) || str(resolved.doi)}
      />
      <PaperBox
        heading={INGEST_TEXT.existing}
        title={p?.title ?? ""}
        journal={p?.journal ?? ""}
        year={p?.year != null ? String(p.year) : ""}
        doi={str(payload.match_doi) || (p?.doi ?? "")}
        extra={
          <>
            {match && (
              <Row label={INGEST_TEXT.citekey}>
                <CitekeyLink citekey={match} />
              </Row>
            )}
            {sim !== null && <Row label={INGEST_TEXT.similarity}>{sim.toFixed(2)}</Row>}
          </>
        }
      />
    </div>
  );
}

function PayloadView({ kind, payload, onPickCitekey, onPickDoi }: {
  kind: string;
  payload: Payload;
  onPickCitekey: (ck: string) => void;
  onPickDoi: (doi: string) => void;
}) {
  switch (kind) {
    case "duplicate":
      return <DuplicateView payload={payload} />;
    case "doi_unverified": {
      const ex = str(payload.extracted_doi);
      const found = str(payload.found_doi);
      return (
        <div className="review-compare">
          <div className="card review-box">
            <strong>{INGEST_TEXT.extractedDoi}</strong>
            <div>{ex || "—"}</div>
            <div className="muted">{str(payload.extracted_crossref_title)}</div>
            {ex && (
              <button type="button" onClick={() => onPickDoi(ex)}>
                {ex}
              </button>
            )}
          </div>
          <div className="card review-box">
            <strong>{INGEST_TEXT.foundDoi}</strong>
            <div>{found || "—"}</div>
            <div className="muted">{str(payload.found_crossref_title)}</div>
            {found && (
              <button type="button" onClick={() => onPickDoi(found)}>
                {found}
              </button>
            )}
          </div>
        </div>
      );
    }
    case "si_pairing": {
      const cands = (Array.isArray(payload.candidates) ? payload.candidates : []).filter(Array.isArray) as unknown[][];
      return (
        <div>
          <Row label={INGEST_TEXT.candidates}>{cands.length === 0 ? "—" : ""}</Row>
          <ul className="file-list">
            {cands.map(([ck, score]) => (
              <li key={str(ck)}>
                <CitekeyLink citekey={str(ck)} /> <span className="muted">{typeof score === "number" ? score.toFixed(2) : ""}</span>{" "}
                <button type="button" onClick={() => onPickCitekey(str(ck))}>
                  {INGEST_TEXT.citekey}
                </button>
              </li>
            ))}
          </ul>
        </div>
      );
    }
    case "metadata_missing":
      return <div className="muted">{INGEST_TEXT.fillable}</div>;
    case "non_journal":
      return (
        <>
          <Row label={INGEST_TEXT.titleLabel}>{str(payload.title) || "—"}</Row>
          <Row label={INGEST_TEXT.journalLabel}>{str(payload.journal) || "—"}</Row>
        </>
      );
    case "needs_ocr":
      return (
        <>
          <Row label={INGEST_TEXT.pages}>{str(payload.pages) || "—"}</Row>
          <Row label={INGEST_TEXT.chars}>{str(payload.chars) || "—"}</Row>
        </>
      );
    default:
      return null;
  }
}

/** 审核详情（/ingest/review/:id 右栏）：按 kind 渲染 payload，决定按钮取自服务端给的 actions。 */
export function ReviewDetail({
  id,
  onResolved,
  onClose,
}: {
  id: string;
  onResolved: (result: ResolveResult) => void;
  onClose: () => void;
}) {
  const q = useQuery({
    queryKey: [...qk.reviews, "detail", id],
    queryFn: () => unwrap(client.GET("/api/v1/reviews/{item_id}", { params: { path: { item_id: id } } })),
  });
  if (q.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (q.isError) {
    const gone = q.error instanceof ApiError && q.error.status === 404;
    return <ErrorBanner>{gone ? INGEST_TEXT.notFound : q.error instanceof ApiError ? q.error.message : ERROR_TEXT.unknown}</ErrorBanner>;
  }
  // 换条目时整块重建，表单预填值随之更新
  return <DetailBody key={q.data.id} detail={q.data} onResolved={onResolved} onClose={onClose} />;
}

function DetailBody({
  detail,
  onResolved,
  onClose,
}: {
  detail: components["schemas"]["ReviewDetail"];
  onResolved: (result: ResolveResult) => void;
  onClose: () => void;
}) {
  const toast = useToast();
  const openPaper = useOpenPaper();
  const payload = detail.payload as Payload;
  const [fields, setFields] = useState(() => initialFields(detail.kind, payload));
  const [error, setError] = useState<string | null>(null);
  const [confirmExclude, setConfirmExclude] = useState(false);
  const set = (k: FieldName, v: string) => setFields((f) => ({ ...f, [k]: v }));

  const source = rec(payload.source);
  const isOpen = detail.status === "open";
  const actions = detail.actions.filter(isAction);

  const resolve = async (action: ResolveBody["action"]) => {
    setError(null);
    try {
      const r = await unwrap(
        client.POST("/api/v1/reviews/{item_id}/resolve", {
          params: { path: { item_id: detail.id } },
          body: buildBody(action, detail.kind, fields, isWebItem(payload)),
        }),
      );
      const ck = r.citekey ?? null;
      toast({
        text: ck ? `${INGEST_TEXT.resolved(ck)}${ck}` : INGEST_TEXT.resolved(null),
        kind: "ok",
        action: ck ? { label: ck, onClick: () => openPaper(ck) } : undefined,
      });
      onResolved(r);
    } catch (e) {
      // source_missing 等：显示服务端消息，条目保持打开
      setError(e instanceof ApiError ? e.message : ERROR_TEXT.unknown);
    }
  };

  return (
    <section className="card review-detail" aria-label={REVIEW_KIND_LABELS[detail.kind]}>
      <div className="review-head">
        <strong>{REVIEW_KIND_LABELS[detail.kind]}</strong>
        <button type="button" onClick={onClose}>
          {INGEST_TEXT.closeDetail}
        </button>
      </div>
      <Row label={INGEST_TEXT.source}>{str(source.original_name) || "—"}</Row>
      {str(payload.message) && <p>{str(payload.message)}</p>}
      <PayloadView
        kind={detail.kind}
        payload={payload}
        onPickCitekey={(ck) => set("citekey", ck)}
        onPickDoi={(d) => set("doi", d)}
      />
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {isOpen ? (
        <div className="review-actions">
          {actions.map((action) => {
            const names = ACTION_FIELDS[action].filter(
              (n) => action !== "ingest" || (detail.kind === "metadata_missing" && (n !== "title" || isWebItem(payload))),
            );
            const required = REQUIRED[action];
            const missing = required !== undefined && fields[required].trim() === "";
            const run = () => (action === "exclude" ? setConfirmExclude(true) : resolve(action));
            return (
              <div key={action} className="review-action-row">
                {names.map((n) => (
                  <label key={n}>
                    {FIELD_LABEL[n]}{" "}
                    <input
                      type={n === "year" ? "number" : "text"}
                      value={fields[n]}
                      onChange={(e) => set(n, e.target.value)}
                    />
                  </label>
                ))}
                <AsyncButton className={action === "exclude" ? "danger" : "primary"} disabled={missing} onClick={run}>
                  {REVIEW_ACTION_LABELS[action]}
                </AsyncButton>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="muted">{detail.status === "resolved" ? "已处理" : "已关闭"}</p>
      )}
      {confirmExclude && (
        <ConfirmDialog
          title={INGEST_TEXT.excludeTitle}
          body={INGEST_TEXT.excludeBody}
          danger
          confirmText={UI_TEXT.confirm}
          onClose={() => setConfirmExclude(false)}
          onConfirm={async () => {
            setConfirmExclude(false);
            await resolve("exclude");
          }}
        />
      )}
    </section>
  );
}
