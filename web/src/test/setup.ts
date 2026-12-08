import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";
import { resetSession } from "../api/sessionState";

// 没开 vitest globals，所以 Testing Library 的自动清理不会注册，这里手动做
afterEach(() => {
  cleanup();
  resetSession();
  window.sessionStorage.clear();
  window.localStorage.clear();
  document.head.querySelectorAll('meta[name="papernest-token"]').forEach((m) => m.remove());
  window.history.replaceState(null, "", "/");
});
