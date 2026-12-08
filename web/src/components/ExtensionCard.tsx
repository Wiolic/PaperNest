import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { isConfirmationRequired, isLocked } from "../api/errors";
import { qk } from "../api/queries";
import { copyText } from "../lib/clipboard";
import { errorText } from "../lib/errorText";
import { COMMON_TEXT, EXT_TEXT } from "../text";
import { AsyncButton } from "./AsyncButton";
import { ConfirmDialog } from "./ConfirmDialog";
import { ErrorBanner } from "./ErrorBanner";
import { TokenDialog } from "./TokenDialog";
import { useToast } from "./Toasts";

/** 下载状态的共享查询键：设置页的扩展卡片与待下载页的状态条用同一份缓存。 */
export const acquireStatusKey = [...qk.acquire, "status"] as const;

export function useAcquireStatus(refetchMs?: number) {
  return useQuery({
    queryKey: [...acquireStatusKey],
    queryFn: () => unwrap(client.GET("/api/v1/acquire/status")),
    refetchInterval: refetchMs,
  });
}

/**
 * 浏览器扩展卡片（规格 7.2）。自己取数据；`full` 给设置页，`compact` 给待下载页。
 * 令牌只在本组件的 state 里（传给 TokenDialog），不进 Query 缓存、不写 storage、不进 URL。
 */
export function ExtensionCard({ variant }: { variant: "full" | "compact" }) {
  const status = useAcquireStatus();
  if (variant === "compact") return <CompactCard status={status} />;
  return <FullCard status={status} />;
}

type StatusQuery = ReturnType<typeof useAcquireStatus>;

function CompactCard({ status }: { status: StatusQuery }) {
  if (status.isPending) return <span className="muted">{COMMON_TEXT.loading}</span>;
  if (status.isError) return <span className="error-text">{EXT_TEXT.statusError}</span>;
  const s = status.data;
  const paired = s.extension_paired === true;
  return (
    <span className="ext-compact">
      {paired ? EXT_TEXT.compactPaired(s.extension_port ?? 0) : EXT_TEXT.compactUnpaired}
      {!paired && (
        <>
          {" "}
          <Link to="/settings/extension">{EXT_TEXT.goPair}</Link>
        </>
      )}
    </span>
  );
}

function FullCard({ status }: { status: StatusQuery }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [token, setToken] = useState<{ token: string; port: number } | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pair = async (reset: boolean): Promise<void> => {
    setError(null);
    try {
      // 直接 unwrap，不经 useMutation：令牌不进任何缓存
      const r = await unwrap(client.POST("/api/v1/acquire/extension/pair/apply", { body: { reset } }));
      setConfirmReset(false);
      setToken({ token: r.token, port: r.port });
      void qc.invalidateQueries({ queryKey: [...qk.acquire] });
    } catch (e) {
      setConfirmReset(false);
      if (isConfirmationRequired(e)) {
        // 状态缓存说没配对、服务端说已配对：转成重新配对的确认
        setConfirmReset(true);
      } else if (isLocked(e)) {
        setError(e.message || EXT_TEXT.lockedAssist);
      } else {
        setError(errorText(e));
      }
    }
  };

  const reveal = async () => {
    setError(null);
    try {
      await unwrap(client.POST("/api/v1/acquire/extension/reveal"));
      toast({ text: EXT_TEXT.revealed, kind: "ok", timeoutMs: 3000 });
    } catch (e) {
      setError(errorText(e));
    }
  };

  const copyEdge = async () => {
    const ok = await copyText(EXT_TEXT.edgeUrl);
    if (ok) toast({ text: EXT_TEXT.copied, kind: "ok", timeoutMs: 2000 });
  };

  if (status.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (status.isError) return <ErrorBanner>{errorText(status.error)}</ErrorBanner>;
  const s = status.data;
  const paired = s.extension_paired === true;

  return (
    <section className="card form-stack" aria-label={EXT_TEXT.title}>
      <h4>{EXT_TEXT.title}</h4>
      <div className="row-gap">
        <span className={`status-tag ${paired ? "succeeded" : "queued"}`}>
          {paired ? EXT_TEXT.paired : EXT_TEXT.unpaired}
        </span>
        <span>{EXT_TEXT.port(s.extension_port ?? 0)}</span>
        <span className="muted">
          {EXT_TEXT.dir}：{s.extension_dir ?? EXT_TEXT.noDir}
        </span>
      </div>

      <details open={!paired}>
        <summary>{EXT_TEXT.stepsTitle}</summary>
        <ol className="ext-steps">
          <li>
            <AsyncButton onClick={reveal}>{EXT_TEXT.reveal}</AsyncButton>
          </li>
          <li>
            {EXT_TEXT.step2}
            <code>{EXT_TEXT.edgeUrl}</code>{" "}
            <button type="button" onClick={() => void copyEdge()}>
              {EXT_TEXT.copy}
            </button>
          </li>
          <li>{EXT_TEXT.step3}</li>
          <li>{EXT_TEXT.step4}</li>
        </ol>
      </details>

      {error && <ErrorBanner>{error}</ErrorBanner>}

      <div>
        {paired ? (
          <button type="button" onClick={() => setConfirmReset(true)}>
            {EXT_TEXT.rePair}
          </button>
        ) : (
          <AsyncButton className="primary" onClick={() => pair(false)}>
            {EXT_TEXT.genToken}
          </AsyncButton>
        )}
      </div>

      {confirmReset && (
        <ConfirmDialog
          title={EXT_TEXT.rePairTitle}
          body={EXT_TEXT.rePairBody}
          danger
          onClose={() => setConfirmReset(false)}
          onConfirm={() => pair(true)}
        />
      )}
      {token && <TokenDialog token={token.token} port={token.port} onClose={() => setToken(null)} />}
    </section>
  );
}
