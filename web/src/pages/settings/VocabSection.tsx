import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { ApiError } from "../../api/errors";
import { qk } from "../../api/queries";
import { DiffView, PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useToast } from "../../components/Toasts";
import { extractErrorLines, YamlEditor } from "../../components/YamlEditor";
import { SETTINGS_TEXT as T } from "../../text";
import { errText, QueryBoundary, SettingsCard } from "./shared";

const NAMES = ["tags", "journals", "characterization", "discovery"] as const;
type VocabName = (typeof NAMES)[number];

export function VocabSection() {
  const [name, setName] = useState<VocabName>("tags");
  return (
    <>
      <div className="tab-row" role="group" aria-label={T.sections.vocab}>
        {NAMES.map((n) => (
          <button key={n} type="button" aria-pressed={name === n} onClick={() => setName(n)}>
            {T.vocabTabs[n]}
          </button>
        ))}
      </div>
      {/* 换标签即重置编辑状态 */}
      <VocabEditor key={name} name={name} />
    </>
  );
}

interface JournalRow {
  name: string;
  abbr: string;
  top: boolean;
}

const unquote = (s: string) => s.trim().replace(/^(["'])(.*)\1$/, "$2");

/**
 * 只读表格用的尽力解析：不引入 YAML 库，按词表文件的固定写法（列表里每项一个映射）逐行取 name/abbr/top。
 * 读不出来就不显示表格，编辑器不受影响。
 */
export function parseJournals(text: string): JournalRow[] {
  const rows: JournalRow[] = [];
  let base: number | null = null;
  let cur: JournalRow | null = null;
  for (const line of text.split("\n")) {
    const m = /^(\s*)-\s+([A-Za-z_]\w*):\s*(.*)$/.exec(line);
    let indent = -1;
    let key = "";
    let val = "";
    if (m) {
      const dash = m[1]!.length;
      if (base === null) base = dash;
      if (dash === base) {
        cur = { name: "", abbr: "", top: false };
        rows.push(cur);
        indent = dash;
        key = m[2]!;
        val = m[3]!;
      }
    } else if (cur && base !== null) {
      const f = /^(\s+)([A-Za-z_]\w*):\s*(.*)$/.exec(line);
      if (f && f[1]!.length === base + 2) {
        key = f[2]!;
        val = f[3]!;
        indent = f[1]!.length;
      }
    }
    if (cur && indent >= 0) {
      if (key === "name") cur.name = unquote(val);
      else if (key === "abbr") cur.abbr = unquote(val);
      else if (key === "top") cur.top = /^(true|yes)$/i.test(val.trim());
    }
  }
  return rows.filter((r) => r.name || r.abbr);
}

function VocabEditor({ name }: { name: VocabName }) {
  const qc = useQueryClient();
  const toast = useToast();
  const key = [...qk.vocab, name] as const;
  const file = useQuery({
    queryKey: key,
    queryFn: () => unwrap(client.GET("/api/v1/vocab/{name}", { params: { path: { name } } })),
  });
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | string | null>(null);
  const [plan, setPlan] = useState<{ diff: string } | null>(null);

  return (
    <SettingsCard>
      <QueryBoundary query={file}>
        {(f) => {
          const text = draft ?? f.text;
          const put = (apply: boolean) =>
            unwrap(client.PUT("/api/v1/vocab/{name}", { params: { path: { name } }, body: { text, apply } }));
          // 先在这里请求预览：校验失败（422）要把行号显示在编辑器下方，而不是关在对话框里
          const preview = async () => {
            setError(null);
            try {
              setPlan(await put(false));
            } catch (e) {
              setError(e instanceof ApiError ? e : errText(e));
            }
          };
          const lines = error instanceof ApiError ? extractErrorLines(error) : [];
          const journals = name === "journals" ? parseJournals(text) : [];
          return (
            <>
              {name === "journals" && journals.length > 0 && (
                <>
                  <strong>{T.vocabJournals}</strong>
                  <table className="settings-table" aria-label={T.vocabJournals}>
                    <thead>
                      <tr>
                        <th>{T.colJournalName}</th>
                        <th>{T.colJournalAbbr}</th>
                        <th>{T.colJournalTop}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {journals.map((j, i) => (
                        <tr key={i}>
                          <td>{j.name}</td>
                          <td>{j.abbr}</td>
                          <td>{j.top ? T.yes : ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )}
              <YamlEditor value={text} onChange={setDraft} highlightLines={lines} />
              {error && (
                <div className="error-text" role="alert">
                  <div>{typeof error === "string" ? error : error.message}</div>
                  {lines.length > 0 && <div>{T.vocabErrorLines(lines)}</div>}
                  {error instanceof ApiError && Object.keys(error.details).length > 0 && (
                    <details>
                      <summary>details</summary>
                      <pre>{JSON.stringify(error.details, null, 2)}</pre>
                    </details>
                  )}
                </div>
              )}
              <div className="settings-row">
                <button
                  type="button"
                  className="primary"
                  disabled={draft === null || draft === f.text}
                  onClick={() => void preview()}
                >
                  {T.save}
                </button>
              </div>
              {plan && (
                <PlanApplyDialog
                  title={T.vocabSaveTitle(`${name}.yaml`)}
                  plan={async () => plan}
                  apply={() => put(true)}
                  renderPlan={(p) => <DiffView diff={p.diff} />}
                  onClose={() => setPlan(null)}
                  onDone={() => {
                    qc.setQueryData(key, { ...f, text, exists: true });
                    setDraft(null);
                    setError(null);
                    void qc.invalidateQueries({ queryKey: [...qk.vocab] });
                    void qc.invalidateQueries({ queryKey: ["library", "info"] });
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
