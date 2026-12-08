import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, renderWithProviders } from "../test/fakeApi";
import { ExtensionCard } from "./ExtensionCard";

const TOKEN = "pn-secret-TOKEN-1234567890abcdef";

const status = (over: Record<string, unknown> = {}) => ({
  browser_attached: false,
  browser_available: false,
  contact_email_set: true,
  batch_limit: 10,
  daily_limit: 30,
  min_interval_seconds: 60,
  extension_dir: "D:/app/extension",
  extension_paired: false,
  extension_port: 47615,
  hints: [],
  institutional_enabled: false,
  last_institutional_at: null,
  today_institutional: 0,
  today_oa: 0,
  wanted_counts: {},
  ...over,
});

/** 令牌不得出现在：页面文字、两种 storage、地址栏、Query 的查询与变更缓存。 */
function expectNoTokenAnywhere(queryClient: { getQueryCache(): { getAll(): unknown[] }; getMutationCache(): { getAll(): unknown[] } }) {
  expect(document.body.textContent).not.toContain(TOKEN);
  expect(document.body.innerHTML).not.toContain(TOKEN);
  for (const store of [window.sessionStorage, window.localStorage]) {
    for (let i = 0; i < store.length; i++) {
      const key = store.key(i)!;
      expect(key).not.toContain(TOKEN);
      expect(store.getItem(key) ?? "").not.toContain(TOKEN);
    }
  }
  expect(window.location.href).not.toContain(TOKEN);
  expect(JSON.stringify(queryClient.getQueryCache().getAll().map((q) => (q as { state: unknown }).state))).not.toContain(TOKEN);
  expect(JSON.stringify(queryClient.getMutationCache().getAll())).not.toContain(TOKEN);
}

describe("ExtensionCard full", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    api.on("GET", "/api/v1/acquire/status", { json: status() });
  });
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("未配对：状态行与展开的安装步骤；打开扩展文件夹发 reveal；复制 edge://extensions", async () => {
    api.on("POST", "/api/v1/acquire/extension/reveal", { json: { opened: true } });
    const user = userEvent.setup();
    renderWithProviders(<ExtensionCard variant="full" />);
    await screen.findByText("未配对");
    expect(screen.getByText("端口 47615")).toBeTruthy();
    expect(screen.getByText(/D:\/app\/extension/)).toBeTruthy();
    expect(screen.getByText("安装步骤").closest("details")!.open).toBe(true);
    expect(screen.getByText("edge://extensions")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "打开扩展文件夹" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/acquire/extension/reveal")).toHaveLength(1));

    await user.click(screen.getByRole("button", { name: "复制" }));
    expect(await navigator.clipboard.readText()).toBe("edge://extensions");
  });

  it("已配对：安装步骤折叠，按钮是「重新配对」", async () => {
    api.on("GET", "/api/v1/acquire/status", { json: status({ extension_paired: true }) });
    renderWithProviders(<ExtensionCard variant="full" />);
    await screen.findByText("已配对");
    expect(screen.getByText("安装步骤").closest("details")!.open).toBe(false);
    expect(screen.getByRole("button", { name: "重新配对" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "生成配对令牌" })).toBeNull();
  });

  it("生成配对令牌：对话框默认遮蔽，可显示与复制；关闭后令牌在组件树、storage、缓存、地址栏里都找不到", async () => {
    api.on("POST", "/api/v1/acquire/extension/pair/apply", { json: { paired: true, port: 47615, token: TOKEN } });
    const user = userEvent.setup();
    const { queryClient } = renderWithProviders(<ExtensionCard variant="full" />);
    await user.click(await screen.findByRole("button", { name: "生成配对令牌" }));

    const dialog = await screen.findByRole("dialog");
    expect(api.calls("POST", "/api/v1/acquire/extension/pair/apply")[0]!.body).toEqual({ reset: false });
    const input = within(dialog).getByLabelText("配对令牌") as HTMLInputElement;
    expect(input.type).toBe("password");
    expect(input.readOnly).toBe(true);
    expect(input.value).toBe(TOKEN);
    expect(within(dialog).getByText("接收端口：47615")).toBeTruthy();
    expect(within(dialog).getByText(/这个令牌只显示这一次/)).toBeTruthy();

    await user.click(within(dialog).getByRole("button", { name: "显示" }));
    expect(input.type).toBe("text");
    await user.click(within(dialog).getByRole("button", { name: "隐藏" }));
    expect(input.type).toBe("password");
    await user.click(within(dialog).getByRole("button", { name: "复制" }));
    expect(await navigator.clipboard.readText()).toBe(TOKEN);

    // 对话框开着时，令牌除了输入框的 value 之外不在页面文字、storage、缓存里
    expect(document.body.textContent).not.toContain(TOKEN);
    expect(JSON.stringify(queryClient.getQueryCache().getAll().map((q) => q.state))).not.toContain(TOKEN);

    await user.click(within(dialog).getByRole("button", { name: "关闭" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expectNoTokenAnywhere(queryClient);
    expect(screen.queryByLabelText("配对令牌")).toBeNull();
  });

  it("按 Esc 关闭令牌对话框同样丢弃令牌", async () => {
    api.on("POST", "/api/v1/acquire/extension/pair/apply", { json: { paired: true, port: 47615, token: TOKEN } });
    const user = userEvent.setup();
    const { queryClient } = renderWithProviders(<ExtensionCard variant="full" />);
    await user.click(await screen.findByRole("button", { name: "生成配对令牌" }));
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expectNoTokenAnywhere(queryClient);
  });

  it("重新配对：先确认「旧令牌立即失效」，确认后带 reset=true，再弹出令牌；取消不发请求", async () => {
    api.on("GET", "/api/v1/acquire/status", { json: status({ extension_paired: true }) });
    api.on("POST", "/api/v1/acquire/extension/pair/apply", { json: { paired: true, port: 47615, token: TOKEN } });
    const user = userEvent.setup();
    const { queryClient } = renderWithProviders(<ExtensionCard variant="full" />);
    await user.click(await screen.findByRole("button", { name: "重新配对" }));
    let dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("旧令牌立即失效，需要在扩展里重新粘贴。")).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(api.calls("POST", "/api/v1/acquire/extension/pair/apply")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "重新配对" }));
    dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "确认" }));
    const tokenDialog = await screen.findByRole("dialog", { name: "配对令牌" });
    expect(api.calls("POST", "/api/v1/acquire/extension/pair/apply")[0]!.body).toEqual({ reset: true });
    await user.click(within(tokenDialog).getByRole("button", { name: "关闭" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expectNoTokenAnywhere(queryClient);
  });

  it("409 confirmation_required（状态缓存说未配对、服务端说已配对）：转成重新配对确认", async () => {
    let n = 0;
    api.on("POST", "/api/v1/acquire/extension/pair/apply", () => {
      n += 1;
      return n === 1
        ? errorResponse(409, "confirmation_required", "已配对，重新配对会让旧令牌失效", { paired: true })
        : { json: { paired: true, port: 47615, token: TOKEN } };
    });
    const user = userEvent.setup();
    renderWithProviders(<ExtensionCard variant="full" />);
    await user.click(await screen.findByRole("button", { name: "生成配对令牌" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/旧令牌立即失效/)).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "确认" }));
    await screen.findByRole("dialog", { name: "配对令牌" });
    expect(api.calls("POST", "/api/v1/acquire/extension/pair/apply")[1]!.body).toEqual({ reset: true });
  });

  it("423 locked：显示服务端 message，不弹令牌对话框", async () => {
    api.on(
      "POST",
      "/api/v1/acquire/extension/pair/apply",
      errorResponse(423, "locked", "有协助下载正在运行，结束后再配对", {}),
    );
    const user = userEvent.setup();
    renderWithProviders(<ExtensionCard variant="full" />);
    await user.click(await screen.findByRole("button", { name: "生成配对令牌" }));
    expect(await screen.findByText("有协助下载正在运行，结束后再配对")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("reveal 失败（404 not_found）显示服务端 message", async () => {
    api.on("POST", "/api/v1/acquire/extension/reveal", errorResponse(404, "not_found", "扩展目录不存在", {}));
    const user = userEvent.setup();
    renderWithProviders(<ExtensionCard variant="full" />);
    await user.click(await screen.findByRole("button", { name: "打开扩展文件夹" }));
    expect(await screen.findByText("扩展目录不存在")).toBeTruthy();
  });

  it("读取状态失败（422）与断网", async () => {
    api.on("GET", "/api/v1/acquire/status", errorResponse(422, "invalid_input", "库未打开", {}));
    renderWithProviders(<ExtensionCard variant="full" />);
    expect(await screen.findByText("库未打开")).toBeTruthy();
  });
});

describe("ExtensionCard compact", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("未配对：一行状态 + 去配对链接指向 /settings/extension", async () => {
    api.on("GET", "/api/v1/acquire/status", { json: status() });
    renderWithProviders(<ExtensionCard variant="compact" />);
    expect(await screen.findByText(/浏览器扩展：未配对/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "去配对" }).getAttribute("href")).toBe("/settings/extension");
  });

  it("已配对：显示端口，没有链接", async () => {
    api.on("GET", "/api/v1/acquire/status", { json: status({ extension_paired: true, extension_port: 50000 }) });
    renderWithProviders(<ExtensionCard variant="compact" />);
    expect(await screen.findByText("浏览器扩展：已配对（端口 50000）")).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("读取失败时显示简短错误", async () => {
    api.networkDown = true;
    renderWithProviders(<ExtensionCard variant="compact" />);
    expect(await screen.findByText("读取扩展状态失败")).toBeTruthy();
  });
});
