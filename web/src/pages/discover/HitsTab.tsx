import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { AsyncButton } from "../../components/AsyncButton";
import { CitekeyLink } from "../../components/CitekeyLink";
import { EmptyState } from "../../components/EmptyState";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useToast } from "../../components/Toasts";
import { downloadFromUrl } from "../../lib/download";
import { errorText } from "../../lib/errorText";
import { formatDateTime } from "../../lib/format";
import { COMMON_TEXT, DISCOVER_TEXT } from "../../text";

/** 不能再加入待下载的状态（已在库、已想要）。 */
const NOT_SELECTABLE = new Set(["in_library", "wanted"]);

export default function HitsTab() {
  const qc = useQueryClient();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const run = params.get("run");
  const [category, setCategory] = useState("");
  const [statuses, setStatuses] = useState<string[]>([]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);

  const runs = useQuery({
    queryKey: [...qk.discovery, "runs"],
    queryFn: () => unwrap(client.GET("/api/v1/discovery/runs", { params: { query: { limit: 50 } } })),
    enabled: !run,
  });
  const hits = useQuery({
    queryKey: [...qk.discovery, "hits", run],
    queryFn: () =>
      unwrap(client.GET("/api/v1/discovery/runs/{run_id}/hits", { params: { path: { run_id: run! }, query: {} } })),
    enabled: !!run,
  });

  const pickRun = (id: string) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.set("run", id);
        return p;
      },
      { replace: true },
    );

  if (!run) {
    const rows = [...(runs.data ?? [])].sort((a, b) => b.started_at.localeCompare(a.started_at));
    return (
      <div className="page-stack">
        <p>{DISCOVER_TEXT.hitsNoRun}</p>
        {runs.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
        {runs.isError && <ErrorBanner>{errorText(runs.error)}</ErrorBanner>}
        {runs.isSuccess && rows.length === 0 && <EmptyState text={DISCOVER_TEXT.runsEmpty} />}
        {rows.length > 0 && (
          <label>
            {DISCOVER_TEXT.pickRun}
            <select defaultValue="" onChange={(e) => e.target.value && pickRun(e.target.value)}>
              <option value="" disabled>
                —
              </option>
              {rows.map((r) => (
                <option key={r.id} value={r.id}>
                  {formatDateTime(r.started_at)} · {r.field}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
    );
  }

  const all = hits.data ?? [];
  const categories = [...new Set(all.map((h) => h.category).filter((c): c is string => !!c))];
  const statusKeys = [...new Set(all.map((h) => h.status ?? "new"))];
  const shown = all.filter(
    (h) =>
      (!category || h.category === category) && (statuses.length === 0 || statuses.includes(h.status ?? "new")),
  );
  const selectable = shown.filter((h) => !NOT_SELECTABLE.has(h.status ?? "new"));
  const chosen = [...picked].filter((k) => all.some((h) => h.key === k));

  const toggle = (key: string) =>
    setPicked((s) => {
      const n = new Set(s);
      if (n.has(key)) n.delete(key);
      else n.add(key);
      return n;
    });

  const addWanted = async () => {
    setError(null);
    try {
      const r = await unwrap(
        client.POST("/api/v1/wanted", { body: { from: "hits", run_id: run, keys: chosen } }),
      );
      toast({
        text: DISCOVER_TEXT.addedWanted((r.added ?? []).length, (r.skipped ?? []).length),
        kind: "ok",
      });
      setPicked(new Set());
      void qc.invalidateQueries({ queryKey: [...qk.wanted] });
      void qc.invalidateQueries({ queryKey: [...qk.discovery] });
    } catch (e) {
      setError(errorText(e));
    }
  };

  const exportXlsx = async () => {
    setError(null);
    try {
      const r = await unwrap(
        client.POST("/api/v1/discovery/runs/{run_id}/export", { params: { path: { run_id: run } } }),
      );
      await downloadFromUrl(r.xlsx_url, `discovery-${run}.xlsx`);
      toast({ text: DISCOVER_TEXT.exported, kind: "ok", timeoutMs: 3000 });
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <div className="page-stack">
      <div className="row-between">
        <div className="row-gap">
          <label>
            {DISCOVER_TEXT.filterCategory}
            <select value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">{DISCOVER_TEXT.all}</option>
              {categories.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          <div className="filter-chips" role="group" aria-label={DISCOVER_TEXT.filterStatus}>
            {statusKeys.map((s) => (
              <button
                key={s}
                type="button"
                aria-pressed={statuses.includes(s)}
                onClick={() => setStatuses((xs) => (xs.includes(s) ? xs.filter((x) => x !== s) : [...xs, s]))}
              >
                {DISCOVER_TEXT.hitStatus[s] ?? s}
              </button>
            ))}
          </div>
        </div>
        <div className="row-gap">
          <span className="muted">{DISCOVER_TEXT.selected(chosen.length)}</span>
          <AsyncButton className="primary" disabled={chosen.length === 0} onClick={addWanted}>
            {DISCOVER_TEXT.addWanted}
          </AsyncButton>
          <AsyncButton onClick={exportXlsx}>{DISCOVER_TEXT.exportXlsx}</AsyncButton>
        </div>
      </div>

      {error && <ErrorBanner>{error}</ErrorBanner>}
      {hits.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {hits.isError && <ErrorBanner>{errorText(hits.error)}</ErrorBanner>}
      {hits.isSuccess && all.length === 0 && <EmptyState text={DISCOVER_TEXT.hitsEmpty} />}
      {shown.length > 0 && (
        <table className="jobs-table">
          <thead>
            <tr>
              <th>
                <input
                  type="checkbox"
                  aria-label="全选"
                  checked={selectable.length > 0 && selectable.every((h) => picked.has(h.key))}
                  onChange={(e) =>
                    setPicked((s) => {
                      const n = new Set(s);
                      for (const h of selectable) {
                        if (e.target.checked) n.add(h.key);
                        else n.delete(h.key);
                      }
                      return n;
                    })
                  }
                />
              </th>
              <th>{DISCOVER_TEXT.colTitle}</th>
              <th>{DISCOVER_TEXT.colJournal}</th>
              <th>{DISCOVER_TEXT.colYear}</th>
              <th>{DISCOVER_TEXT.colCategory}</th>
              <th>{DISCOVER_TEXT.colStatus}</th>
              <th>{DISCOVER_TEXT.colOa}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((h) => {
              const st = h.status ?? "new";
              return (
                <tr key={h.key}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`选择 ${h.title ?? h.key}`}
                      disabled={NOT_SELECTABLE.has(st)}
                      checked={picked.has(h.key)}
                      onChange={() => toggle(h.key)}
                    />
                  </td>
                  <td>
                    {h.title ?? h.doi ?? h.key}
                    {st === "in_library" && h.matched_citekey && (
                      <>
                        {" "}
                        <CitekeyLink citekey={h.matched_citekey} />
                      </>
                    )}
                  </td>
                  <td>{h.journal ?? "—"}</td>
                  <td>{h.year ?? "—"}</td>
                  <td>{h.category ?? "—"}</td>
                  <td>{DISCOVER_TEXT.hitStatus[st] ?? st}</td>
                  <td>{h.is_oa ? DISCOVER_TEXT.oa : ""}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
