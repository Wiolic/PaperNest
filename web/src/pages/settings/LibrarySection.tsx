import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { isLocked } from "../../api/errors";
import { qk } from "../../api/queries";
import { AsyncButton } from "../../components/AsyncButton";
import { EmptyState } from "../../components/EmptyState";
import { ErrorBanner } from "../../components/ErrorBanner";
import { PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useToast } from "../../components/Toasts";
import { reloadPage } from "../../lib/reload";
import { SETTINGS_TEXT as T } from "../../text";
import { errText, QueryBoundary, SettingsCard } from "./shared";

/** 与服务端 InitBody.name 的默认值一致；生成的类型把有默认值的字段标成必填。 */
const DEFAULT_NAME = "我的文献库";
const INFO_KEY =["library", "info"] as const;

export function LibrarySection() {
  const info = useQuery({
    queryKey: INFO_KEY,
    queryFn: () => unwrap(client.GET("/api/v1/library")),
  });
  return (
    <>
      <SettingsCard title={T.libCurrent}>
        <QueryBoundary query={info}>
          {(d) => (
            <div>
              <div>
                {T.libName}：<strong>{d.name}</strong>
              </div>
              <div>
                {T.libPath}：<code>{d.root}</code>
              </div>
              <div>
                {T.libFormat}：{d.format_version}
              </div>
              <div>
                {T.libPapers}：{d.papers}
              </div>
            </div>
          )}
        </QueryBoundary>
      </SettingsCard>
      <RecentLibraries currentRoot={info.data?.root} />
      <CreateLibrary />
    </>
  );
}

/** 切换库：成功后整页刷新，避免旧库数据残留。 */
async function openLibrary(path: string, force: boolean): Promise<void> {
  await unwrap(client.POST("/api/v1/library/open", { body: { path, force } }));
  reloadPage();
}

function RecentLibraries({ currentRoot }: { currentRoot: string | undefined }) {
  const recent = useQuery({
    queryKey: qk.recent,
    queryFn: () => unwrap(client.GET("/api/v1/library/recent")),
  });
  const [force, setForce] = useState(false);
  // 哪一项因任务在运行被拒（423），在该行下方给出强制切换选项
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const switchTo = async (path: string, forced: boolean) => {
    setError(null);
    try {
      await openLibrary(path, forced);
    } catch (e) {
      if (isLocked(e)) setBusyPath(path);
      else setError(errText(e));
    }
  };

  return (
    <SettingsCard title={T.libRecent}>
      <QueryBoundary query={recent}>
        {(items) =>
          items.length === 0 ? (
            <EmptyState text={T.libRecentNone} />
          ) : (
            <table className="settings-table">
              <tbody>
                {items.map((r) => {
                  const isCurrent = currentRoot !== undefined && samePath(currentRoot, r.path);
                  return (
                    <tr key={r.path} className={r.exists ? "" : "missing"}>
                      <td>
                        <code>{r.path}</code>
                        {!r.exists && <span> {T.libMissing}</span>}
                        {isCurrent && <span className="muted"> · {T.libCurrentTag}</span>}
                        {busyPath === r.path && (
                          <div className="warn-text">
                            <p>{T.libBusy}</p>
                            <label>
                              <input
                                type="checkbox"
                                checked={force}
                                onChange={(e) => setForce(e.target.checked)}
                              />{" "}
                              {T.libForce}
                            </label>{" "}
                            <AsyncButton
                              className="danger"
                              disabled={!force}
                              onClick={() => switchTo(r.path, true)}
                            >
                              {T.libForceGo}
                            </AsyncButton>
                          </div>
                        )}
                      </td>
                      <td>
                        <AsyncButton
                          disabled={!r.exists || isCurrent}
                          onClick={() => switchTo(r.path, false)}
                        >
                          {T.libSwitch}
                        </AsyncButton>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )
        }
      </QueryBoundary>
      {error && <ErrorBanner>{error}</ErrorBanner>}
    </SettingsCard>
  );
}

const norm = (p: string) => p.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
const samePath = (a: string, b: string) => norm(a) === norm(b);

function CreateLibrary() {
  const toast = useToast();
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [open, setOpen] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const start = () => {
    if (!path.trim()) {
      setFormError(T.libPathRequired);
      return;
    }
    setFormError(null);
    setOpen(true);
  };
  const libName = name.trim() || undefined;

  return (
    <SettingsCard title={T.libCreate}>
      <div className="settings-row">
        <input
          aria-label={T.libCreatePath}
          placeholder={T.libCreatePath}
          size={48}
          value={path}
          onChange={(e) => setPath(e.target.value)}
        />
        <input
          aria-label={T.libCreateName}
          placeholder={T.libCreateName}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <button type="button" onClick={start}>
          {T.libCreatePreview}
        </button>
      </div>
      <span className="muted">{T.libCreateHint}</span>
      {formError && <ErrorBanner>{formError}</ErrorBanner>}
      {open && (
        <PlanApplyDialog
          title={T.libCreateTitle}
          plan={() =>
            unwrap(client.POST("/api/v1/library/init/plan", { body: { path: path.trim(), name: libName ?? DEFAULT_NAME } }))
          }
          renderPlan={(p) => (
            <div className="page-stack">
              <div>{T.libCreateWill(p.path, p.name)}</div>
              <div>{T.libCreateWillList}</div>
              <ul className="plain-list">
                {p.will_create.map((x) => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            </div>
          )}
          apply={() =>
            unwrap(client.POST("/api/v1/library/init", { body: { path: path.trim(), name: libName ?? DEFAULT_NAME } }))
          }
          onClose={() => setOpen(false)}
          onDone={(created) => {
            setPath("");
            setName("");
            toast({
              text: T.libCreated(created.root),
              kind: "ok",
              timeoutMs: 0,
              action: {
                label: T.libSwitchToNew,
                onClick: () =>
                  void openLibrary(created.root, false).catch((e: unknown) =>
                    toast({ text: errText(e), kind: "error" }),
                  ),
              },
            });
          }}
        />
      )}
    </SettingsCard>
  );
}
