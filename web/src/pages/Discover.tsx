import { useSearchParams } from "react-router-dom";
import { DISCOVER_TEXT } from "../text";
import HitsTab from "./discover/HitsTab";
import RunsTab from "./discover/RunsTab";
import WantedTab from "./discover/WantedTab";

const TABS = ["runs", "hits", "wanted"] as const;
type Tab = (typeof TABS)[number];

/** 查新与下载：三个标签，状态都在 URL 里（`?tab=runs|hits|wanted`，候选标签另带 `run`）。 */
export default function Discover() {
  const [params, setParams] = useSearchParams();
  const raw = params.get("tab");
  const tab: Tab = (TABS as readonly string[]).includes(raw ?? "") ? (raw as Tab) : "runs";

  const go = (next: Tab) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.set("tab", next);
        return p;
      },
      { replace: true },
    );

  return (
    <div className="page-stack">
      <div className="tabs" role="tablist" aria-label={DISCOVER_TEXT.tabList}>
        {TABS.map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            id={`tab-${t}`}
            aria-selected={tab === t}
            aria-controls={`panel-${t}`}
            className={tab === t ? "tab active" : "tab"}
            onClick={() => go(t)}
          >
            {DISCOVER_TEXT.tabs[t]}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="page-stack">
        {tab === "runs" && <RunsTab />}
        {tab === "hits" && <HitsTab />}
        {tab === "wanted" && <WantedTab />}
      </div>
    </div>
  );
}
