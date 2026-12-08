import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi } from "../../test/fakeApi";
import { renderSection } from "./testUtil";

const SECRET = "sk-test-secret-123";

describe("设置 · LLM 密钥", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("未设置时显示“未设置”，删除按钮禁用", async () => {
    api.on("GET", "/api/v1/config/key", { json: { source: "none" } });
    renderSection("key");
    await screen.findByText("未设置");
    expect((screen.getByRole("button", { name: "删除密钥" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("保存后输入框清空，密钥不在 storage、查询缓存与 mutation 缓存里", async () => {
    api.on("GET", "/api/v1/config/key", { json: { source: "none" } });
    api.on("PUT", "/api/v1/config/key", { json: { source: "keyring" } });
    const { queryClient } = renderSection("key");
    const input = (await screen.findByLabelText("新的 LLM 密钥")) as HTMLInputElement;
    expect(input.type).toBe("password");
    await userEvent.type(input, SECRET);
    await userEvent.click(screen.getByRole("button", { name: "保存到系统凭据库" }));
    await waitFor(() => expect(input.value).toBe(""));
    expect(api.calls("PUT", "/api/v1/config/key")[0]!.body).toEqual({ key: SECRET });
    await screen.findByText("已设置");
    const dump = JSON.stringify([
      ...queryClient.getQueryCache().getAll().map((q) => q.state.data),
      ...queryClient.getMutationCache().getAll().map((m) => [m.state.variables, m.state.data]),
    ]);
    expect(dump).not.toContain(SECRET);
    expect(JSON.stringify({ ...window.sessionStorage })).not.toContain(SECRET);
    expect(JSON.stringify({ ...window.localStorage })).not.toContain(SECRET);
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("保存失败时显示服务端信息", async () => {
    api.on("GET", "/api/v1/config/key", { json: { source: "none" } });
    api.on("PUT", "/api/v1/config/key", errorResponse(422, "invalid_argument", "密钥不能为空"));
    renderSection("key");
    await userEvent.type(await screen.findByLabelText("新的 LLM 密钥"), " x ");
    await userEvent.click(screen.getByRole("button", { name: "保存到系统凭据库" }));
    expect((await screen.findByRole("alert")).textContent).toContain("密钥不能为空");
  });

  it("删除要先确认", async () => {
    api.on("GET", "/api/v1/config/key", { json: { source: "keyring" } });
    api.on("DELETE", "/api/v1/config/key", { json: { source: "none" } });
    renderSection("key");
    await screen.findByText("已设置");
    await userEvent.click(screen.getByRole("button", { name: "删除密钥" }));
    const dialog = await screen.findByRole("dialog");
    expect(api.calls("DELETE", "/api/v1/config/key")).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "确认" }));
    await waitFor(() => expect(api.calls("DELETE", "/api/v1/config/key")).toHaveLength(1));
    await screen.findByText("未设置");
  });
});

describe("设置 · 课题说明", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("编辑 → 预览 → diff 预览 → 确认调用 apply=true", async () => {
    api.on("GET", "/api/v1/config/profile", { json: { name: "profile.md", path: "p", exists: true, text: "# 旧课题" } });
    api.on("PUT", "/api/v1/config/profile", (call) => ({
      json: {
        name: "profile.md",
        path: "p",
        changed: true,
        diff: "-# 旧课题\n+新课题 **加粗**",
        applied: (call.body as { apply: boolean }).apply,
      },
    }));
    renderSection("profile");
    const area = (await screen.findByLabelText("编辑（Markdown）")) as HTMLTextAreaElement;
    expect(screen.getByText("保存后下次入库生效；留空则笔记里写“未配置课题背景”。")).toBeTruthy();
    expect((screen.getByRole("button", { name: "保存" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.clear(area);
    await userEvent.type(area, "新课题 **加粗**");
    // Markdown 预览
    expect(within(screen.getByLabelText("预览")).getByText("加粗").tagName).toBe("STRONG");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("+新课题 **加粗**");
    expect(api.calls("PUT", "/api/v1/config/profile").map((c) => (c.body as { apply: boolean }).apply)).toEqual([false]);
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() =>
      expect(api.calls("PUT", "/api/v1/config/profile").map((c) => (c.body as { apply: boolean }).apply)).toEqual([false, true]),
    );
    expect(api.calls("PUT", "/api/v1/config/profile")[1]!.body).toEqual({ text: "新课题 **加粗**", apply: true });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("加载失败显示错误", async () => {
    api.on("GET", "/api/v1/config/profile", errorResponse(409, "locked", "被占用"));
    renderSection("profile");
    expect((await screen.findByRole("alert")).textContent).toContain("被占用");
  });
});
