import { Route, Routes } from "react-router-dom";
import { renderWithProviders } from "../../test/fakeApi";
import Settings from "../Settings";

/** 渲染设置页的某一节（路由与真实一致：/settings/:section）。 */
export function renderSection(section: string) {
  return renderWithProviders(
    <Routes>
      <Route path="/settings/:section" element={<Settings />} />
    </Routes>,
    { route: `/settings/${section}` },
  );
}
