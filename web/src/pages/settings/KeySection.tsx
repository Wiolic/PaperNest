import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { AsyncButton } from "../../components/AsyncButton";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useToast } from "../../components/Toasts";
import { SETTINGS_TEXT as T } from "../../text";
import { errText, QueryBoundary, SettingsCard } from "./shared";

const KEY_QUERY = [...qk.settings, "key"] as const;

/**
 * 密钥只存在于这个输入框的 state 里：不走 useMutation（它会把 variables 留在缓存里），
 * 不写任何 storage，保存成功后立即清空。
 */
export function KeySection() {
  const qc = useQueryClient();
  const toast = useToast();
  const status = useQuery({
    queryKey: KEY_QUERY,
    queryFn: () => unwrap(client.GET("/api/v1/config/key")),
  });
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const save = async () => {
    setError(null);
    if (!value.trim()) {
      setError(T.keyEmpty);
      return;
    }
    try {
      const result = await unwrap(client.PUT("/api/v1/config/key", { body: { key: value } }));
      setValue("");
      qc.setQueryData(KEY_QUERY, result);
      void qc.invalidateQueries({ queryKey: [...qk.overview] });
      toast({ text: T.keySaved, kind: "ok" });
    } catch (e) {
      setError(errText(e));
    }
  };

  const remove = async () => {
    try {
      const result = await unwrap(client.DELETE("/api/v1/config/key"));
      qc.setQueryData(KEY_QUERY, result);
      void qc.invalidateQueries({ queryKey: [...qk.overview] });
      setConfirmDelete(false);
      toast({ text: T.keyDeleted, kind: "ok" });
    } catch (e) {
      setConfirmDelete(false);
      setError(errText(e));
    }
  };

  return (
    <SettingsCard>
      <QueryBoundary query={status}>
        {(s) => (
          <>
            <div>
              {T.keyState}：<strong>{s.source === "none" ? T.keyUnset : T.keySet}</strong>
              {s.source !== "none" && <span className="muted">（{T.keySource[s.source]}）</span>}
            </div>
            <form
              className="settings-row"
              onSubmit={(e) => {
                e.preventDefault();
              }}
            >
              <input
                className="password-input"
                type="password"
                autoComplete="new-password"
                aria-label={T.keyInput}
                placeholder={T.keyInput}
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
              <AsyncButton className="primary" onClick={save}>
                {T.keySave}
              </AsyncButton>
              <button
                type="button"
                className="danger"
                disabled={s.source === "none"}
                onClick={() => setConfirmDelete(true)}
              >
                {T.keyDelete}
              </button>
            </form>
            <span className="muted">{T.keyNote}</span>
            {s.source === "env" && <span className="muted">{T.keyEnvNote}</span>}
          </>
        )}
      </QueryBoundary>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {confirmDelete && (
        <ConfirmDialog
          title={T.keyDeleteTitle}
          body={T.keyDeleteBody}
          danger
          onConfirm={remove}
          onClose={() => setConfirmDelete(false)}
        />
      )}
    </SettingsCard>
  );
}
