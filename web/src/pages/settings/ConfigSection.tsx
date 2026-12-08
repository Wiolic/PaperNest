import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { DiffView, PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useToast } from "../../components/Toasts";
import { SETTINGS_TEXT as T } from "../../text";
import { errText, QueryBoundary, SettingsCard } from "./shared";

const CFG_QUERY = [...qk.settings, "config"] as const;
const READONLY_KEYS = new Set(["library.format_version"]);

type Plain = string | number | boolean;
const isPlain = (v: unknown): v is Plain =>
  typeof v === "string" || typeof v === "number" || typeof v === "boolean";
const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const isPlainArray = (v: unknown): v is Plain[] => Array.isArray(v) && v.every(isPlain);

interface Change {
  key: string;
  old_value: unknown;
  new_value: unknown;
  changed: boolean;
  diff: string;
}

export function ConfigSection() {
  const qc = useQueryClient();
  const toast = useToast();
  const cfg = useQuery({
    queryKey: CFG_QUERY,
    queryFn: () => unwrap(client.GET("/api/v1/config/library")),
  });
  const [plan, setPlan] = useState<Change | null>(null);

  const patch = (key: string, value: unknown, apply: boolean) =>
    unwrap(client.PATCH("/api/v1/config/library", { body: { key, value, apply } }));

  return (
    <>
      <QueryBoundary query={cfg}>
        {(data) => {
          const config = data.config as Record<string, unknown>;
          const sections = Object.entries(config).filter(([, v]) => isRecord(v)) as [string, Record<string, unknown>][];
          const loose = Object.entries(config).filter(([, v]) => !isRecord(v));
          return (
            <>
              <span className="muted">
                <code>{data.path}</code>
              </span>
              {sections.map(([section, fields]) => (
                <SettingsCard key={section} title={`[${section}]`}>
                  {Object.entries(fields).map(([k, v]) => (
                    <Field
                      key={k}
                      path={`${section}.${k}`}
                      label={k}
                      value={v}
                      onPlan={async (key, value) => setPlan(await patch(key, value, false))}
                    />
                  ))}
                </SettingsCard>
              ))}
              {loose.length > 0 && (
                <SettingsCard title={T.cfgSectionOther}>
                  {loose.map(([k, v]) => (
                    <Field
                      key={k}
                      path={k}
                      label={k}
                      value={v}
                      onPlan={async (key, value) => setPlan(await patch(key, value, false))}
                    />
                  ))}
                </SettingsCard>
              )}
            </>
          );
        }}
      </QueryBoundary>
      {plan && (
        <PlanApplyDialog
          title={T.cfgTitle(plan.key)}
          plan={async () => plan}
          apply={() => patch(plan.key, plan.new_value, true)}
          renderPlan={(p) => (
            <>
              <div>
                {T.cfgOld}：<code>{JSON.stringify(p.old_value)}</code>
              </div>
              <div>
                {T.cfgNew}：<code>{JSON.stringify(p.new_value)}</code>
              </div>
              {!p.changed ? <p className="muted">{T.cfgNoChange}</p> : <DiffView diff={p.diff} />}
            </>
          )}
          onClose={() => setPlan(null)}
          onDone={() => {
            void qc.invalidateQueries({ queryKey: [...CFG_QUERY] });
            void qc.invalidateQueries({ queryKey: ["library", "info"] });
            void qc.invalidateQueries({ queryKey: [...qk.acquire] });
            toast({ text: T.cfgDone(plan.key), kind: "ok" });
          }}
        />
      )}
    </>
  );
}

function Field({
  path,
  label,
  value,
  onPlan,
}: {
  path: string;
  label: string;
  value: unknown;
  onPlan: (key: string, value: unknown) => Promise<void>;
}) {
  const [draft, setDraft] = useState<string | boolean | null>(null);
  const [error, setError] = useState<string | null>(null);

  const readonly = READONLY_KEYS.has(path) || !(isPlain(value) || isPlainArray(value));
  const original: string | boolean = typeof value === "boolean" ? value : isPlain(value) ? String(value) : JSON.stringify(value);
  const current = draft ?? original;
  const dirty = draft !== null && draft !== original;

  const submit = async () => {
    setError(null);
    let out: unknown = current;
    if (typeof value === "number") {
      const n = Number(current);
      if (String(current).trim() === "" || Number.isNaN(n)) {
        setError(T.cfgNeedNumber);
        return;
      }
      out = n;
    } else if (Array.isArray(value)) {
      try {
        out = JSON.parse(String(current));
      } catch {
        setError(T.cfgNeedJson);
        return;
      }
      if (!Array.isArray(out)) {
        setError(T.cfgNeedJson);
        return;
      }
    }
    try {
      await onPlan(path, out);
    } catch (e) {
      setError(errText(e));
    }
  };

  let control;
  if (readonly) {
    control = (
      <>
        <code>{isPlain(value) ? String(value) : JSON.stringify(value)}</code>
        <span className="muted">（{T.cfgReadonly}）</span>
      </>
    );
  } else if (typeof value === "boolean") {
    control = (
      <input
        id={`cfg-${path}`}
        type="checkbox"
        role="switch"
        checked={current === true}
        onChange={(e) => setDraft(e.target.checked)}
      />
    );
  } else if (typeof value === "number") {
    control = (
      <input
        id={`cfg-${path}`}
        type="number"
        step="any"
        value={String(current)}
        onChange={(e) => setDraft(e.target.value)}
      />
    );
  } else {
    control = (
      <input
        id={`cfg-${path}`}
        type="text"
        size={Array.isArray(value) ? 40 : 30}
        value={String(current)}
        onChange={(e) => setDraft(e.target.value)}
      />
    );
  }

  return (
    <div className="cfg-field">
      <label htmlFor={`cfg-${path}`}>{label}</label>
      {control}
      {dirty && (
        <button type="button" onClick={() => void submit()}>
          {T.cfgApply}
        </button>
      )}
      {error && <span className="error-text">{error}</span>}
    </div>
  );
}
