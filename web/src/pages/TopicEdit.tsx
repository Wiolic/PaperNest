import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useContext, useEffect, useRef, useState } from "react";
import { Link, UNSAFE_DataRouterContext, useBlocker, useParams } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { AsyncButton } from "../components/AsyncButton";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorBanner } from "../components/ErrorBanner";
import { MarkdownView } from "../components/MarkdownView";
import { DiffView, PlanApplyDialog } from "../components/PlanApplyDialog";
import { useToast } from "../components/Toasts";
import { downloadFromUrl } from "../lib/download";
import { errorText } from "../lib/errorText";
import { COMMON_TEXT, TOPICS_TEXT } from "../text";

type TopicCheck = components["schemas"]["TopicCheck"];
type SaveOutcome = components["schemas"]["TopicSaveOutcome"];

const CHECK_DEBOUNCE_MS = 500;

/** 有未保存修改时拦截站内跳转（只在数据路由下可用；测试里的 MemoryRouter 不挂它）。 */
function LeaveGuard({ dirty }: { dirty: boolean }) {
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname,
  );
  if (blocker.state !== "blocked") return null;
  return (
    <ConfirmDialog
      title={TOPICS_TEXT.leaveTitle}
      body={TOPICS_TEXT.leaveBody}
      confirmText={TOPICS_TEXT.leaveConfirm}
      danger
      onClose={() => blocker.reset()}
      onConfirm={() => blocker.proceed()}
    />
  );
}

function MaybeLeaveGuard({ dirty }: { dirty: boolean }) {
  const dataRouter = useContext(UNSAFE_DataRouterContext);
  return dataRouter ? <LeaveGuard dirty={dirty} /> : null;
}

const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

function SavePlanView({ outcome }: { outcome: SaveOutcome }) {
  const p = outcome.plan;
  const diff = (p.diff ?? []).map((l) => l.replace(/\n$/, "")).join("\n");
  return (
    <div className="page-stack">
      <p className="muted">{TOPICS_TEXT.diffAdded(p.added_lines ?? 0, p.removed_lines ?? 0)}</p>
      <DiffView diff={diff} />
      {!p.check.ok && (
        <div className="warn-text">
          {TOPICS_TEXT.checkMissing(p.check.missing.length)}
          {p.check.missing.join("、")}
        </div>
      )}
      {(p.warnings ?? []).map((w, i) => (
        <div key={i} className="warn-text">
          {w}
        </div>
      ))}
    </div>
  );
}

function Editor({ name }: { name: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const area = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState<string | null>(null);
  const [saved, setSaved] = useState("");
  const [isNew, setIsNew] = useState(false);
  const [check, setCheck] = useState<TopicCheck | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const q = useQuery({
    queryKey: [...qk.topics, "detail", name],
    queryFn: () => unwrap(client.GET("/api/v1/topics/{name}", { params: { path: { name } } })),
    // 编辑中不让后台刷新覆盖用户输入；正文只在首次取到时灌入编辑器
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    gcTime: 0,
  });

  useEffect(() => {
    if (text !== null) return;
    if (q.data) {
      setText(q.data.markdown);
      setSaved(q.data.markdown);
    } else if (q.error instanceof ApiError && q.error.status === 404) {
      setText("");
      setSaved("");
      setIsNew(true);
    }
  }, [q.data, q.error, text]);

  // 输入停顿 500ms 后校验 [[citekey]]；seq 防止慢响应盖掉新响应
  const seq = useRef(0);
  useEffect(() => {
    if (text === null) return;
    const mine = ++seq.current;
    const timer = setTimeout(() => {
      unwrap(client.POST("/api/v1/topics/check", { body: { markdown: text } })).then(
        (r) => {
          if (seq.current !== mine) return;
          setCheck(r);
          setCheckError(null);
        },
        (e: unknown) => {
          if (seq.current !== mine) return;
          setCheckError(errorText(e));
        },
      );
    }, CHECK_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  const dirty = text !== null && text !== saved;
  useEffect(() => {
    if (!dirty) return;
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);

  const locate = (citekey: string) => {
    const el = area.current;
    if (!el || text === null) return;
    const m = new RegExp(`\\[\\[\\s*${escapeRegex(citekey)}\\s*\\]\\]`).exec(text);
    if (!m) return;
    el.focus();
    el.setSelectionRange(m.index, m.index + m[0].length);
    const line = text.slice(0, m.index).split("\n").length - 1;
    const lineHeight = Number.parseFloat(getComputedStyle(el).lineHeight) || 20;
    el.scrollTop = Math.max(0, line * lineHeight - el.clientHeight / 2);
  };

  const exportDocx = async () => {
    setActionError(null);
    try {
      const r = await unwrap(
        client.POST("/api/v1/topics/{name}/docx", { params: { path: { name } } }),
      );
      await downloadFromUrl(r.download_url, `${name}.docx`);
      toast({ text: TOPICS_TEXT.exported(`${name}.docx`), kind: "ok" });
      if ((r.missing_citekeys?.length ?? 0) > 0) {
        toast({ text: TOPICS_TEXT.exportMissing(r.missing_citekeys!), kind: "warn", timeoutMs: 0 });
      }
    } catch (e) {
      setActionError(errorText(e));
    }
  };

  if (q.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (q.isError && !isNew && !(q.error instanceof ApiError && q.error.status === 404)) {
    return (
      <div className="page-stack">
        <ErrorBanner>{errorText(q.error)}</ErrorBanner>
        <Link to="/topics">{TOPICS_TEXT.back}</Link>
      </div>
    );
  }
  if (text === null) return <div className="muted">{COMMON_TEXT.loading}</div>;

  return (
    <div className="page-stack">
      <MaybeLeaveGuard dirty={dirty} />
      <div>
        <Link to="/topics">{TOPICS_TEXT.back}</Link>
      </div>
      <div className="row-between">
        <h3>
          {name} {dirty && <span className="status-tag interrupted">{TOPICS_TEXT.dirty}</span>}
        </h3>
        <div className="row-gap">
          <button type="button" className="primary" disabled={!dirty && !isNew} onClick={() => setSaving(text)}>
            {TOPICS_TEXT.save}
          </button>
          <AsyncButton disabled={dirty || isNew} title={dirty ? TOPICS_TEXT.exportNeedSave : undefined} onClick={exportDocx}>
            {TOPICS_TEXT.exportDocx}
          </AsyncButton>
        </div>
      </div>
      {isNew && <ErrorBanner tone="info">{TOPICS_TEXT.newFile}</ErrorBanner>}
      {actionError && <ErrorBanner>{actionError}</ErrorBanner>}

      <div className="topic-layout">
        <div className="topic-editor">
          <textarea
            ref={area}
            className="mono-area"
            aria-label={TOPICS_TEXT.editor}
            value={text}
            onChange={(e) => setText(e.target.value)}
            spellCheck={false}
          />
          <div className="check-bar" role="status" aria-live="polite">
            {checkError ? (
              <span className="warn-text">{checkError}</span>
            ) : !check ? (
              <span className="muted">{TOPICS_TEXT.checkRunning}</span>
            ) : check.ok && check.missing.length === 0 ? (
              <span className="ok-text">{TOPICS_TEXT.checkAllOk(check.citekeys.length)}</span>
            ) : (
              <span className="warn-text">
                {TOPICS_TEXT.checkMissing(check.missing.length)}
                {check.missing.map((ck) => (
                  <button key={ck} type="button" className="link-button missing-ref" onClick={() => locate(ck)}>
                    {ck}
                  </button>
                ))}
              </span>
            )}
          </div>
        </div>
        <div className="topic-preview card" aria-label={TOPICS_TEXT.previewTitle}>
          <MarkdownView text={text} citekeyLinks />
        </div>
      </div>

      {saving !== null && (
        <PlanApplyDialog<SaveOutcome, SaveOutcome>
          title={TOPICS_TEXT.saveTitle(name)}
          plan={() =>
            unwrap(
              client.PUT("/api/v1/topics/{name}", {
                params: { path: { name } },
                body: { markdown: saving, apply: false },
              }),
            )
          }
          renderPlan={(o) => <SavePlanView outcome={o} />}
          apply={() =>
            unwrap(
              client.PUT("/api/v1/topics/{name}", {
                params: { path: { name } },
                body: { markdown: saving, apply: true },
              }),
            )
          }
          onDone={() => {
            setSaved(saving);
            setIsNew(false);
            void qc.invalidateQueries({ queryKey: [...qk.topics] });
          }}
          onClose={() => setSaving(null)}
        />
      )}
    </div>
  );
}

export default function TopicEdit() {
  const { name } = useParams<{ name: string }>();
  // key：换主题时重置编辑器状态
  return name ? <Editor key={name} name={name} /> : null;
}
