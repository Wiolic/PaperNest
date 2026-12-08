import { useEffect, useState } from "react";
import type { components } from "../api/schema";
import { formatCountdown } from "../lib/countdown";
import { ASSIST_TEXT, outcomeLabel } from "../text";
import { AsyncButton } from "./AsyncButton";
import { CitekeyLink } from "./CitekeyLink";
import { ErrorBanner } from "./ErrorBanner";

export type AssistLive = components["schemas"]["AssistLive"];
type AssistItem = components["schemas"]["AssistLiveItem"];

/** 扩展最近一次连上超过这么久算"断了"（规格 8.3：60 秒规则）。 */
export const EXTENSION_FRESH_MS = 60_000;

export type LightTone = "ok" | "warn" | "idle";

/** 扩展状态灯：listening 且 60 秒内见过 → 绿；listening 但没见过/太久 → 黄；其余按状态。 */
export function extensionLight(ext: AssistLive["extension"], now: number): { tone: LightTone; text: string } {
  switch (ext.status) {
    case "listening": {
      const seen = ext.last_seen_at ? Date.parse(ext.last_seen_at) : Number.NaN;
      const fresh = !Number.isNaN(seen) && now - seen <= EXTENSION_FRESH_MS;
      return fresh
        ? { tone: "ok", text: ASSIST_TEXT.lightOk }
        : { tone: "warn", text: ASSIST_TEXT.lightWait };
    }
    case "port_busy":
      return { tone: "warn", text: ASSIST_TEXT.lightPortBusy };
    case "stopped":
      return { tone: "idle", text: ASSIST_TEXT.lightStopped };
    default:
      return { tone: "idle", text: ASSIST_TEXT.lightOff };
  }
}

/** 一秒一跳的当前时刻（毫秒）；`active=false` 时停表。 */
function useNow(active: boolean, fixed?: number): number {
  const [now, setNow] = useState(() => fixed ?? Date.now());
  useEffect(() => {
    if (fixed !== undefined || !active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active, fixed]);
  return fixed ?? now;
}

function ItemRow({ item }: { item: AssistItem }) {
  const via = item.via === "extension" ? ASSIST_TEXT.viaExtension : item.via === "watch" ? ASSIST_TEXT.viaManual : null;
  const outcome = outcomeLabel(item.outcome);
  return (
    <li className="assist-item" data-state={item.state}>
      <span className="assist-title">{item.title}</span>
      <span className={`assist-badge ${item.state}`}>{ASSIST_TEXT.states[item.state] ?? item.state}</span>
      {via && <span className="muted">{via}</span>}
      {outcome && <span className="muted">{outcome}</span>}
      {item.citekey && <CitekeyLink citekey={item.citekey} />}
    </li>
  );
}

export interface AssistPanelProps {
  live: AssistLive;
  /** 任务状态；终态（或快照里扩展已 stopped）后面板进入"摘要"模式，保留到点"关闭" */
  status?: string;
  /** "结束本次"（取消任务）；不给则不显示该按钮（任务详情页自带取消） */
  onEnd?: () => Promise<unknown> | void;
  /** "关闭"摘要；不给则不显示 */
  onClose?: () => void;
  /** 固定当前时刻（毫秒），测试用 */
  now?: number;
}

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

/** 协助下载运行面板（规格 8.3）：只展示 `live` 快照，节奏全由服务端决定，不提供跳过闸门。 */
export function AssistPanel({ live, status, onEnd, onClose, now: fixedNow }: AssistPanelProps) {
  const ended = (status !== undefined && TERMINAL.has(status)) || live.extension.status === "stopped";
  const now = useNow(!ended, fixedNow);
  const light = extensionLight(live.extension, now);
  const total = live.items.length;
  const caught = live.items.filter((i) => i.state === "caught").length;

  const next = live.extension.next_claim_at ? Date.parse(live.extension.next_claim_at) : Number.NaN;
  const deadline = Date.parse(live.deadline_at);
  const showNext = !ended && !Number.isNaN(next) && next > now;
  const showRemaining = !ended && !Number.isNaN(deadline);

  return (
    <section className="card assist-panel" aria-label={ASSIST_TEXT.title}>
      <div className="row-between">
        <h4>{ASSIST_TEXT.title}</h4>
        <span className={`assist-light ${light.tone}`} data-testid="assist-light" data-tone={light.tone}>
          <span className="assist-dot" aria-hidden="true" />
          {light.text}
        </span>
      </div>

      {live.paused && !ended && (
        <div className="assist-paused">
          <ErrorBanner tone="warn">
            <span>{live.paused.hint}</span>
            {onEnd && (
              <AsyncButton onClick={onEnd}>{ASSIST_TEXT.endRun}</AsyncButton>
            )}
          </ErrorBanner>
        </div>
      )}

      {ended && <p className="muted">{ASSIST_TEXT.ended}</p>}

      {total === 0 ? (
        <p className="muted">{ASSIST_TEXT.noItems}</p>
      ) : (
        <ul className="plain-list assist-items">
          {live.items.map((item) => (
            <ItemRow key={item.wanted_id} item={item} />
          ))}
        </ul>
      )}

      <div className="assist-footer">
        <span>{ASSIST_TEXT.caughtOf(caught, total)}</span>
        {showNext && (
          <span className="muted">{ASSIST_TEXT.nextClaim(formatCountdown(next - now))}</span>
        )}
        {showRemaining && (
          <span className="muted">{ASSIST_TEXT.remaining(formatCountdown(deadline - now))}</span>
        )}
        <span className="muted">{ASSIST_TEXT.todayUsed(live.today_used, live.daily_limit)}</span>
        {!ended && onEnd && !live.paused && <AsyncButton onClick={onEnd}>{ASSIST_TEXT.endRun}</AsyncButton>}
        {ended && onClose && (
          <button type="button" onClick={onClose}>
            {ASSIST_TEXT.closePanel}
          </button>
        )}
      </div>
    </section>
  );
}

/** 判断任务快照是不是协助下载的 `live`（有 items 与 extension）。 */
export function isAssistLive(x: unknown): x is AssistLive {
  if (typeof x !== "object" || x === null) return false;
  const o = x as Record<string, unknown>;
  return (
    (o.kind === undefined || o.kind === "acquire_assist") &&
    Array.isArray(o.items) &&
    typeof o.extension === "object" &&
    o.extension !== null &&
    typeof o.deadline_at === "string"
  );
}
