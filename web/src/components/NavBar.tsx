import { useQuery } from "@tanstack/react-query";
import { NavLink, useLocation } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { pollEvery, qk } from "../api/queries";
import { NAV_ITEMS, UI_TEXT } from "../text";

const ITEMS: { key: keyof typeof NAV_ITEMS; to: string }[] = [
  { key: "overview", to: "/" },
  { key: "library", to: "/library" },
  { key: "ingest", to: "/ingest" },
  { key: "cite", to: "/cite" },
  { key: "topics", to: "/topics" },
  { key: "discover", to: "/discover" },
  { key: "word", to: "/word" },
  { key: "jobs", to: "/jobs" },
  { key: "settings", to: "/settings/library" },
];

const poll = pollEvery(30_000);

/** 左侧导航：待审核数红点、底部库名。窄窗口由 CSS 收为图标列。 */
export function NavBar() {
  const { data } = useQuery({
    queryKey: [...qk.overview],
    queryFn: () => unwrap(client.GET("/api/v1/overview")),
    refetchInterval: poll,
  });
  const reviews = data?.reviews_open ?? 0;
  const { pathname } = useLocation();
  return (
    <nav className="nav" aria-label="主导航">
      <div className="nav-brand">{UI_TEXT.appName}</div>
      <div className="nav-list">
        {ITEMS.map(({ key, to }) => {
          const label = NAV_ITEMS[key];
          return (
            <NavLink
              key={key}
              to={to}
              end={to === "/"}
              title={label}
              className={({ isActive }) =>
                `nav-link ${isActive || (key === "settings" && pathname.startsWith("/settings")) ? "active" : ""}`
              }
            >
              <span className="nav-icon" aria-hidden="true">
                {label.charAt(0)}
              </span>
              <span className="nav-label">{label}</span>
              {key === "ingest" && reviews > 0 && (
                <span className="nav-badge" aria-label={UI_TEXT.reviewsOpen(reviews)}>
                  {reviews}
                </span>
              )}
            </NavLink>
          );
        })}
      </div>
      <div className="nav-library" title={data?.library.root}>
        {data?.library.name ?? UI_TEXT.noLibrary}
      </div>
    </nav>
  );
}
