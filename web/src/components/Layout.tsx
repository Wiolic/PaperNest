import { useEffect, useState, type FormEvent } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { client } from "../api/client";
import { useSessionStatus } from "../api/sessionState";
import { ERROR_TEXT, pageTitle, UI_TEXT } from "../text";
import { GlobalDropOverlay } from "./DropZone";
import { ErrorBanner } from "./ErrorBanner";
import { JobIndicator } from "./JobIndicator";
import { NavBar } from "./NavBar";
import { ReadingPane } from "./ReadingPane";
import { ScrollKeeper } from "./ScrollKeeper";

/** 断线后每 5 秒探一次 /health：服务恢复后状态回到 ok，横幅自动消失。 */
function useOfflineProbe(offline: boolean) {
  useEffect(() => {
    if (!offline) return;
    const t = setInterval(() => {
      void client.GET("/api/v1/health").catch(() => undefined);
    }, 5000);
    return () => clearInterval(t);
  }, [offline]);
}

export function Layout() {
  const session = useSessionStatus();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [q, setQ] = useState("");
  useOfflineProbe(session === "offline");

  const onSearch = (e: FormEvent) => {
    e.preventDefault();
    const text = q.trim();
    navigate(text ? `/library?${new URLSearchParams({ q: text }).toString()}` : "/library");
  };

  if (session === "expired" || session === "bad_host") {
    const expired = session === "expired";
    return (
      <div className="session-overlay" role="alertdialog" aria-modal="true">
        <div className="card">
          <h1>{expired ? ERROR_TEXT.sessionExpiredTitle : ERROR_TEXT.badHostTitle}</h1>
          <p>{expired ? ERROR_TEXT.sessionExpired : ERROR_TEXT.badHost}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="layout">
      <NavBar />
      <div className="main-col">
        {session === "offline" && <ErrorBanner>{ERROR_TEXT.offline}</ErrorBanner>}
        <header className="topbar">
          <h1>{pageTitle(pathname)}</h1>
          <form role="search" onSubmit={onSearch}>
            <input
              type="search"
              aria-label="全局搜索"
              placeholder={UI_TEXT.searchPlaceholder}
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </form>
          <JobIndicator />
        </header>
        <main className="main">
          <Outlet />
        </main>
      </div>
      <GlobalDropOverlay />
      <ReadingPane />
      <ScrollKeeper />
    </div>
  );
}
