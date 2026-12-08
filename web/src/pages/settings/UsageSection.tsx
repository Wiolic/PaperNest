import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { EmptyState } from "../../components/EmptyState";
import { SETTINGS_TEXT as T } from "../../text";
import { QueryBoundary, SettingsCard } from "./shared";

export function UsageSection() {
  const [since, setSince] = useState("");
  const usage = useQuery({
    queryKey: ["usage", since],
    queryFn: () =>
      unwrap(client.GET("/api/v1/usage", { params: { query: { since: since || undefined } } })),
  });
  return (
    <SettingsCard>
      <label className="settings-row">
        {T.usageSince}
        <input type="date" value={since} onChange={(e) => setSince(e.target.value)} />
      </label>
      <QueryBoundary query={usage}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState text={T.usageEmpty} />
          ) : (
            <table className="settings-table">
              <thead>
                <tr>
                  <th>{T.colTier}</th>
                  <th>{T.colModel}</th>
                  <th>{T.colCalls}</th>
                  <th>{T.colPrompt}</th>
                  <th>{T.colCompletion}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={`${r.tier}/${r.model}`}>
                    <td>{r.tier}</td>
                    <td>{r.model}</td>
                    <td>{r.calls}</td>
                    <td>{r.prompt_tokens}</td>
                    <td>{r.completion_tokens}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        }
      </QueryBoundary>
    </SettingsCard>
  );
}
