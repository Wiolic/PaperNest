import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { MarkdownView } from "../../components/MarkdownView";
import { DiffView, PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useToast } from "../../components/Toasts";
import { SETTINGS_TEXT as T } from "../../text";
import { QueryBoundary, SettingsCard } from "./shared";

const PROFILE_QUERY = [...qk.settings, "profile"] as const;

export function ProfileSection() {
  const qc = useQueryClient();
  const toast = useToast();
  const file = useQuery({
    queryKey: PROFILE_QUERY,
    queryFn: () => unwrap(client.GET("/api/v1/config/profile")),
  });
  // null = 还没改过，显示服务端内容
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  return (
    <SettingsCard>
      <QueryBoundary query={file}>
        {(f) => {
          const text = draft ?? f.text;
          const put = (apply: boolean) =>
            unwrap(client.PUT("/api/v1/config/profile", { body: { text, apply } }));
          return (
            <>
              <span className="muted">{T.profileHint}</span>
              <div className="profile-split">
                <label>
                  {T.profileEdit}
                  <textarea
                    aria-label={T.profileEdit}
                    value={text}
                    onChange={(e) => setDraft(e.target.value)}
                  />
                </label>
                <div>
                  <div>{T.profilePreview}</div>
                  <div className="profile-preview" aria-label={T.profilePreview}>
                    <MarkdownView text={text} />
                  </div>
                </div>
              </div>
              <div className="settings-row">
                <button
                  type="button"
                  className="primary"
                  disabled={draft === null || draft === f.text}
                  onClick={() => setSaving(true)}
                >
                  {T.save}
                </button>
              </div>
              {saving && (
                <PlanApplyDialog
                  title={T.profileSaveTitle}
                  plan={() => put(false)}
                  apply={() => put(true)}
                  renderPlan={(p) => <DiffView diff={p.diff} />}
                  onClose={() => setSaving(false)}
                  onDone={() => {
                    // 先把缓存改成刚保存的内容，避免重新拉取前闪回旧文本
                    qc.setQueryData(PROFILE_QUERY, { ...f, text, exists: true });
                    setDraft(null);
                    void qc.invalidateQueries({ queryKey: [...PROFILE_QUERY] });
                    toast({ text: T.saved, kind: "ok" });
                  }}
                />
              )}
            </>
          );
        }}
      </QueryBoundary>
    </SettingsCard>
  );
}
