import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { client, unwrap } from "../api/client";
import { qk } from "../api/queries";
import { PANE_TEXT, UI_TEXT } from "../text";
import { GenericPlan, PlanApplyDialog } from "./PlanApplyDialog";
import { Modal } from "./Modal";

export type PaperAction = "regenerate" | "performance" | "rename" | "merge" | "delete" | "enrich";




interface Props {
  action: PaperAction;
  citekey: string;
  onClose: () => void;
  /** 重生成 / 抽取性能数据返回 202 时 */
  onJob: (jobId: string) => void;
  /** 改名成功：换成新 citekey 打开 */
  onRenamed: (newCitekey: string) => void;
  /** 合并、删除成功：关闭窗格 */
  onGone: () => void;
}

const REGEN_SKIP: Record<string, string> = {
  read: "已标为已读（默认不重生成）",
  no_text: "没有可用的文本",
  up_to_date: "笔记已是最新",
  changed: "笔记被手动改动过",
};
const PERF_SKIP: Record<string, string> = {
  no_text: "没有可用的文本",
  up_to_date: "已抽取过且输入没变",
  has_rows: "已有性能数据",
};

function SkipList({ items, labels }: { items: { citekey: string; detail?: string; reason: string }[]; labels: Record<string, string> }) {
  if (items.length === 0) return null;
  return (
    <div className="warn-text">
      <strong>{PANE_TEXT.skipped}</strong>
      <ul>
        {items.map((s) => (
          <li key={s.citekey}>
            {s.citekey}：{labels[s.reason] ?? s.reason}
            {s.detail ? `（${s.detail}）` : ""}
          </li>
        ))}
      </ul>
    </div>
  );
}

function renderTaskPlan(
  lead: (calls: number) => string,
  preview: { estimated_calls: number; notice?: string | null },
  targets: number,
  skipped: { citekey: string; detail?: string; reason: string }[],
  labels: Record<string, string>,
): ReactNode {
  return (
    <>
      {targets > 0 ? <p>{lead(preview.estimated_calls)}</p> : <p className="warn-text">{PANE_TEXT.noTargets}</p>}
      {preview.notice && <p className="warn-text">{preview.notice}</p>}
      <SkipList items={skipped} labels={labels} />
    </>
  );
}

/** 先输入一个 citekey，再进入预览对话框（改名、合并用）。 */
function PromptThenPlan({
  title,
  label,
  hint,
  suggest,
  onClose,
  children,
}: {
  title: string;
  label: string;
  hint?: string;
  suggest?: boolean;
  onClose: () => void;
  children: (value: string) => ReactNode;
}) {
  const [text, setText] = useState("");
  const [value, setValue] = useState<string | null>(null);
  const [hits, setHits] = useState<{ citekey: string; title: string }[]>([]);

  useEffect(() => {
    const q = text.trim();
    if (!suggest || q.length < 2) {
      setHits([]);
      return;
    }
    let cancelled = false;
    const t = setTimeout(() => {
      unwrap(client.GET("/api/v1/search", { params: { query: { q, limit: 8 } } })).then(
        (r) => {
          if (!cancelled) setHits(r.items.map((p) => ({ citekey: p.citekey, title: p.title })));
        },
        () => undefined,
      );
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [text, suggest]);

  if (value !== null) return <>{children(value)}</>;
  const go = () => {
    const v = text.trim();
    if (v) setValue(v);
  };
  return (
    <Modal
      title={title}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            {UI_TEXT.cancel}
          </button>
          <button type="button" className="primary" disabled={text.trim() === ""} onClick={go}>
            {PANE_TEXT.preview}
          </button>
        </>
      }
    >
      {hint && <p className="muted">{hint}</p>}
      <label>
        {label}
        <input
          type="text"
          value={text}
          autoComplete="off"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") go();
          }}
        />
      </label>
      {hits.length > 0 && (
        <ul className="suggest-list">
          {hits.map((h) => (
            <li key={h.citekey}>
              <button type="button" className="link-button" onClick={() => setValue(h.citekey)}>
                {h.citekey}
              </button>{" "}
              <span className="muted">{h.title}</span>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

/** 阅读窗格"更多"菜单里各项操作的对话框：全部先预览、再确认执行（规格 09 第 3.3、6.3 节）。 */
export function PaperActionDialog({ action, citekey, onClose, onJob, onRenamed, onGone }: Props) {
  const qc = useQueryClient();
  const refresh = () =>
    Promise.all(
      [qk.papers, qk.overview, qk.recent, qk.topics].map((k) => qc.invalidateQueries({ queryKey: [...k] })),
    );
  const enrichBody = { citekeys: [citekey], all: false, find_doi: false, overwrite: false };
  const selection = { citekeys: [citekey], top_journals: false };

  switch (action) {
    case "regenerate": {
      // 用户明确点了这一篇，所以 force；已读的仍按默认跳过（预览里会列出原因）
      const body = { selection, force: true, include_read: false, limit: 20, with_si: true };
      return (
        <PlanApplyDialog
          title={PANE_TEXT.regenerate}
          plan={() => unwrap(client.POST("/api/v1/regenerate/plan", { body }))}
          apply={() => unwrap(client.POST("/api/v1/regenerate", { body }))}
          renderPlan={(p) =>
            renderTaskPlan(PANE_TEXT.regenLead, p, p.plan.targets.length, p.plan.skipped, REGEN_SKIP)
          }
          onJob={onJob}
          onClose={onClose}
        />
      );
    }
    case "performance": {
      const body = { selection, force: false, limit: 20 };
      return (
        <PlanApplyDialog
          title={PANE_TEXT.performance}
          plan={() => unwrap(client.POST("/api/v1/performance/plan", { body }))}
          apply={() => unwrap(client.POST("/api/v1/performance", { body }))}
          renderPlan={(p) =>
            renderTaskPlan(PANE_TEXT.perfLead, p, p.plan.targets.length, p.plan.skipped, PERF_SKIP)
          }
          onJob={onJob}
          onClose={onClose}
        />
      );
    }
    case "rename":
      return (
        <PromptThenPlan title={PANE_TEXT.rename} label={PANE_TEXT.newCitekey} onClose={onClose}>
          {(next) => {
            const body = { old: citekey, new: next };
            return (
              <PlanApplyDialog
                title={PANE_TEXT.rename}
                plan={() => unwrap(client.POST("/api/v1/maintenance/rename/plan", { body }))}
                apply={() => unwrap(client.POST("/api/v1/maintenance/rename/apply", { body }))}
                renderPlan={(p) => (
                  <>
                    <p>
                      {citekey} → {next}
                    </p>
                    <GenericPlan plan={p} />
                  </>
                )}
                onDone={() => {
                  onRenamed(next);
                  void refresh();
                }}
                onClose={onClose}
              />
            );
          }}
        </PromptThenPlan>
      );
    case "merge":
      return (
        <PromptThenPlan
          title={PANE_TEXT.merge}
          label={PANE_TEXT.targetCitekey}
          hint={PANE_TEXT.mergeHint}
          suggest
          onClose={onClose}
        >
          {(target) => {
            const body = { winner: target, loser: citekey };
            return (
              <PlanApplyDialog
                title={PANE_TEXT.merge}
                danger
                plan={() => unwrap(client.POST("/api/v1/maintenance/merge/plan", { body }))}
                apply={() => unwrap(client.POST("/api/v1/maintenance/merge/apply", { body }))}
                renderPlan={(p) => (
                  <>
                    <p>
                      {citekey} → {target}
                    </p>
                    <GenericPlan plan={p} />
                  </>
                )}
                onDone={() => {
                  onGone();
                  void refresh();
                }}
                onClose={onClose}
              />
            );
          }}
        </PromptThenPlan>
      );
    case "delete":
      return (
        <PlanApplyDialog
          title={PANE_TEXT.delete}
          danger
          confirmText={PANE_TEXT.delete}
          plan={() =>
            unwrap(client.POST("/api/v1/maintenance/delete/plan", { body: { citekeys: [citekey], confirm: false } }))
          }
          apply={(confirmed) =>
            unwrap(
              client.POST("/api/v1/maintenance/delete/apply", { body: { citekeys: [citekey], confirm: confirmed } }),
            )
          }
          renderPlan={(p) => (
            <>
              <p>{PANE_TEXT.deleteBody}</p>
              <GenericPlan plan={p} />
            </>
          )}
          onDone={() => {
            onGone();
            void refresh();
          }}
          onClose={onClose}
        />
      );
    case "enrich":
      return (
        <PlanApplyDialog
          title={PANE_TEXT.enrich}
          plan={() => unwrap(client.POST("/api/v1/papers/enrich/plan", { body: enrichBody }))}
          apply={() => unwrap(client.POST("/api/v1/papers/enrich/apply", { body: enrichBody }))}
          renderPlan={(p) => <GenericPlan plan={p} />}
          onDone={() => void refresh()}
          onClose={onClose}
        />
      );
  }
}
