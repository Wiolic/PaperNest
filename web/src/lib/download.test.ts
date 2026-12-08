import { afterEach, describe, expect, it, vi } from "vitest";
import { downloadFromUrl } from "./download";

describe("downloadFromUrl", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("取到 Blob 后保存，并延迟 10 秒释放 object URL", async () => {
    vi.useFakeTimers();
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("x", { status: 200 }));
    const create = vi.fn(() => "blob:x");
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await downloadFromUrl("/api/v1/exports/a.bib", "a.bib");
    expect(click).toHaveBeenCalledTimes(1);
    expect(revoke).not.toHaveBeenCalled();
    vi.advanceTimersByTime(10_000);
    expect(revoke).toHaveBeenCalledWith("blob:x");
  });

  it("失败时抛出服务端错误信息", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ error: { code: "source_missing", message: "没有这个文件", details: {} } }), {
        status: 404,
      }),
    );
    await expect(downloadFromUrl("/api/v1/exports/n.bib", "n.bib")).rejects.toThrow("没有这个文件");
  });
});
