import type { ReactNode } from "react";
import { Navigate, NavLink, useParams } from "react-router-dom";
import { SETTINGS_TEXT } from "../text";
import { ConfigSection } from "./settings/ConfigSection";
import { ExtensionSection } from "./settings/ExtensionSection";
import { KeySection } from "./settings/KeySection";
import { LibrarySection } from "./settings/LibrarySection";
import { MaintenanceSection } from "./settings/MaintenanceSection";
import { ProfileSection } from "./settings/ProfileSection";
import { UsageSection } from "./settings/UsageSection";
import { VocabSection } from "./settings/VocabSection";

const SECTIONS: Record<string, () => ReactNode> = {
  library: () => <LibrarySection />,
  key: () => <KeySection />,
  profile: () => <ProfileSection />,
  vocab: () => <VocabSection />,
  config: () => <ConfigSection />,
  extension: () => <ExtensionSection />,
  maintenance: () => <MaintenanceSection />,
  usage: () => <UsageSection />,
};

/** 设置页：左侧小目录，右侧按路由里的 section 分发到各节。 */
export default function Settings() {
  const { section = "" } = useParams();
  const render = SECTIONS[section];
  if (!render) return <Navigate to="/settings/library" replace />;
  return (
    <div className="settings-layout">
      <nav className="settings-toc" aria-label={SETTINGS_TEXT.title}>
        {Object.keys(SECTIONS).map((key) => (
          <NavLink
            key={key}
            to={`/settings/${key}`}
            className={({ isActive }) => (isActive ? "active" : "")}
          >
            {SETTINGS_TEXT.sections[key]}
          </NavLink>
        ))}
      </nav>
      <div className="settings-body">
        <h2>{SETTINGS_TEXT.sections[section]}</h2>
        {render()}
      </div>
    </div>
  );
}
