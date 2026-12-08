import { describe, expect, it, vi } from "vitest";
import { getToken } from "./token";

function addMeta(content: string) {
  const m = document.createElement("meta");
  m.name = "papernest-token";
  m.content = content;
  document.head.appendChild(m);
}

describe("token", () => {
  it("生产：从 meta 读取", () => {
    addMeta("tok-meta");
    expect(getToken()).toBe("tok-meta");
  });

  it("没有令牌返回 null", () => {
    expect(getToken()).toBeNull();
  });

  it("开发：从 hash 读取，hash 被清除，只进 sessionStorage", () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    window.history.replaceState(null, "", "/library?q=a#token=tok-hash");
    expect(getToken()).toBe("tok-hash");
    expect(window.location.hash).toBe("");
    expect(window.location.pathname + window.location.search).toBe("/library?q=a");
    // 之后仍可取到（来自 sessionStorage），且 localStorage 里没有
    expect(getToken()).toBe("tok-hash");
    expect(window.sessionStorage.length).toBe(1);
    expect(window.localStorage.length).toBe(0);
    expect(setItem.mock.contexts.every((c) => c === window.sessionStorage)).toBe(true);
    setItem.mockRestore();
  });

  it("hash 里的其他参数保留", () => {
    window.history.replaceState(null, "", "/#token=abc&x=1");
    getToken();
    expect(window.location.hash).toBe("#x=1");
  });

  it("不向控制台输出令牌", () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((k) =>
      vi.spyOn(console, k).mockImplementation(() => {}),
    );
    window.history.replaceState(null, "", "/#token=secret");
    getToken();
    spies.forEach((s) => {
      expect(s).not.toHaveBeenCalled();
      s.mockRestore();
    });
  });
});
