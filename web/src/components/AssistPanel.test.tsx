import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "../test/fakeApi";
import { AssistPanel, extensionLight, isAssistLive, type AssistLive } from "./AssistPanel";

const NOW = Date.parse("2026-01-01T10:00:00Z");
const at = (secondsFromNow: number) => new Date(NOW + secondsFromNow * 1000).toISOString();

function live(over: Partial<AssistLive> = {}, ext: Partial<AssistLive["extension"]> = {}): AssistLive {
  return {
    kind: "acquire_assist",
    items: [
      { wanted_id: "w1", doi: "10.1/a", title: "已接住的一篇", state: "caught", via: "extension", outcome: "ok", citekey: "smith2020" },
      { wanted_id: "w2", doi: "10.1/b", title: "正在取的一篇", state: "claimed", via: "extension", outcome: null, citekey: null },
      { wanted_id: "w3", doi: "10.1/c", title: "没取到的一篇", state: "failed", via: null, outcome: "not_pdf", citekey: null },
      { wanted_id: "w4", doi: "10.1/d", title: "还没开始的一篇", state: "waiting", via: null, outcome: null, citekey: null },
    ],
    extension: { status: "listening", port: 47615, last_seen_at: at(-10), next_claim_at: at(75), ...ext },
    paused: null,
    watch_dir: "C:/Users/x/Downloads",
    deadline_at: at(1500),
    today_used: 5,
    daily_limit: 30,
    ...over,
  };
}

const lightOf = () => screen.getByTestId("assist-light");

describe("扩展状态灯（60 秒规则）", () => {
  it("listening 且 60 秒内见过 → 绿", () => {
    renderWithProviders(<AssistPanel live={live()} now={NOW} />);
    expect(lightOf().getAttribute("data-tone")).toBe("ok");
    expect(lightOf().textContent).toContain("扩展已连接");
  });

  it("恰好 60 秒仍算连着，超过 60 秒变黄", () => {
    expect(extensionLight({ status: "listening", last_seen_at: at(-60) }, NOW).tone).toBe("ok");
    expect(extensionLight({ status: "listening", last_seen_at: at(-61) }, NOW).tone).toBe("warn");
  });

  it("listening 但超过 60 秒或从未见过 → 黄，提示检查 Edge 与扩展", () => {
    const { unmount } = renderWithProviders(<AssistPanel live={live({}, { last_seen_at: at(-90) })} now={NOW} />);
    expect(lightOf().getAttribute("data-tone")).toBe("warn");
    expect(lightOf().textContent).toContain("等待扩展连接（Edge 是否已打开？扩展是否已启用？）");
    unmount();
    renderWithProviders(<AssistPanel live={live({}, { last_seen_at: null })} now={NOW} />);
    expect(lightOf().getAttribute("data-tone")).toBe("warn");
  });

  it("unpaired / disabled → 灰，提示手动点下载", () => {
    for (const status of ["unpaired", "disabled"] as const) {
      const { unmount } = renderWithProviders(<AssistPanel live={live({}, { status })} now={NOW} />);
      expect(lightOf().getAttribute("data-tone")).toBe("idle");
      expect(lightOf().textContent).toContain("未使用扩展：请在打开的页面上手动点下载");
      unmount();
    }
  });

  it("port_busy → 黄；stopped → 灰「已结束」", () => {
    const { unmount } = renderWithProviders(<AssistPanel live={live({}, { status: "port_busy" })} now={NOW} />);
    expect(lightOf().getAttribute("data-tone")).toBe("warn");
    expect(lightOf().textContent).toContain("端口被占用");
    unmount();
    renderWithProviders(<AssistPanel live={live({}, { status: "stopped" })} now={NOW} />);
    expect(lightOf().getAttribute("data-tone")).toBe("idle");
    expect(lightOf().textContent).toContain("已结束");
  });
});

describe("AssistPanel 内容", () => {
  it("逐篇徽标：状态、方式、outcome 中文、入库后的 citekey 链接", async () => {
    function Probe() {
      return <div data-testid="search">{useLocation().search}</div>;
    }
    renderWithProviders(
      <>
        <AssistPanel live={live()} now={NOW} />
        <Probe />
      </>,
    );
    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    const [caught, claimed, failed, waiting] = rows as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(within(caught).getByText("已接住")).toBeTruthy();
    expect(within(caught).getByText("扩展")).toBeTruthy();
    expect(within(caught).getByText("已取到")).toBeTruthy();
    expect(within(claimed).getByText("正在取")).toBeTruthy();
    expect(within(failed).getByText("未取到")).toBeTruthy();
    expect(within(failed).getByText("取到的不是 PDF")).toBeTruthy();
    expect(within(waiting).getByText("排队中")).toBeTruthy();

    await userEvent.click(within(caught).getByRole("button", { name: "smith2020" }));
    expect(screen.getByTestId("search").textContent).toBe("?open=smith2020");
  });

  it("各状态与 outcome 的中文映射齐全，未知 outcome 原样显示", () => {
    const states = ["waiting", "opened", "claimed", "handoff", "caught", "failed", "left"] as const;
    const labels = ["排队中", "已打开", "正在取", "浏览器已下载", "已接住", "未取到", "未接住"];
    const outcomes = ["challenge", "login_required", "no_access", "no_pdf_link", "timeout", "network", "mismatch", "weird_new"];
    const zh = ["需要人机验证", "需要登录", "无权访问", "页面上没有 PDF 链接", "超时", "网络错误", "文件与条目不符", "weird_new"];
    const items = states.map((state, i) => ({
      wanted_id: `s${i}`,
      doi: "10.1/x",
      title: `状态${state}`,
      state,
      via: "watch" as const,
      outcome: outcomes[i] ?? null,
      citekey: null,
    }));
    const more = outcomes.slice(7).map((o, i) => ({
      wanted_id: `o${i}`,
      doi: "10.1/y",
      title: `结果${o}`,
      state: "failed" as const,
      via: null,
      outcome: o,
      citekey: null,
    }));
    renderWithProviders(<AssistPanel live={live({ items: [...items, ...more] })} now={NOW} />);
    states.forEach((s, i) => {
      const row = screen.getByText(`状态${s}`).closest("li")!;
      expect(within(row).getByText(labels[i]!)).toBeTruthy();
      expect(within(row).getByText("手动")).toBeTruthy();
      expect(within(row).getByText(zh[i]!)).toBeTruthy();
    });
    expect(within(screen.getByText("结果weird_new").closest("li")!).getByText("weird_new")).toBeTruthy();
  });

  it("底部：已接住进度、下一篇倒计时、剩余时间、今日额度、结束本次", async () => {
    const onEnd = vi.fn();
    renderWithProviders(<AssistPanel live={live()} now={NOW} onEnd={onEnd} />);
    expect(screen.getByText("已接住 1 / 4")).toBeTruthy();
    expect(screen.getByText("下一篇预计 01:15 后放行")).toBeTruthy();
    expect(screen.getByText("剩余时间 25:00")).toBeTruthy();
    expect(screen.getByText("今日 5/30")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "结束本次" }));
    expect(onEnd).toHaveBeenCalledOnce();
    // 没有"跳过闸门"一类的按钮
    expect(screen.queryByRole("button", { name: /跳过|立即|下一篇/ })).toBeNull();
  });

  it("倒计时随时间走：next_claim_at 已过就不显示", () => {
    renderWithProviders(<AssistPanel live={live({}, { next_claim_at: at(-5) })} now={NOW} />);
    expect(screen.queryByText(/下一篇预计/)).toBeNull();
  });

  it("暂停横幅：整行显示服务端 hint，并只有一个「结束本次」", async () => {
    const onEnd = vi.fn();
    renderWithProviders(
      <AssistPanel
        live={live({
          paused: { reason: "challenge", at_wanted_id: "w2", hint: "出版商要求人机验证/登录，请在 Edge 里处理后重新运行协助下载" },
        })}
        now={NOW}
        onEnd={onEnd}
      />,
    );
    const banner = screen.getByRole("alert");
    expect(within(banner).getByText(/出版商要求人机验证/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "结束本次" })).toHaveLength(1);
    await userEvent.click(within(banner).getByRole("button", { name: "结束本次" }));
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it("没有暂停时没有横幅", () => {
    renderWithProviders(<AssistPanel live={live()} now={NOW} onEnd={() => {}} />);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("结束后保留摘要，只剩「关闭」；点关闭回调", async () => {
    const onClose = vi.fn();
    renderWithProviders(<AssistPanel live={live()} status="succeeded" now={NOW} onEnd={() => {}} onClose={onClose} />);
    expect(screen.getByText("本次协助下载已结束")).toBeTruthy();
    expect(screen.getByText("已接住 1 / 4")).toBeTruthy();
    expect(screen.getByText("已接住的一篇")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "结束本次" })).toBeNull();
    expect(screen.queryByText(/下一篇预计/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("快照里扩展已 stopped 也视为结束（任务页没有 status 时）", () => {
    renderWithProviders(<AssistPanel live={live({}, { status: "stopped" })} now={NOW} />);
    expect(screen.getByText("本次协助下载已结束")).toBeTruthy();
  });

  it("没有条目时给出说明；paused 在结束后不再显示横幅", () => {
    renderWithProviders(
      <AssistPanel
        live={live({ items: [], paused: { reason: "login_required", at_wanted_id: "w", hint: "请登录" } })}
        status="cancelled"
        now={NOW}
      />,
    );
    expect(screen.getByText("（没有条目）")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("isAssistLive", () => {
  it("只认协助下载的快照形状", () => {
    expect(isAssistLive(live())).toBe(true);
    expect(isAssistLive({ kind: "other", items: [] })).toBe(false);
    expect(isAssistLive(null)).toBe(false);
    expect(isAssistLive({ items: [], extension: {}, deadline_at: "x" })).toBe(true);
  });
});
