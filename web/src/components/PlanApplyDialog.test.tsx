import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/errors";
import { renderWithProviders } from "../test/fakeApi";
import { PlanApplyDialog } from "./PlanApplyDialog";

const textChange = { name: "profile", path: "p.md", changed: true, applied: false, diff: "@@ -1 +1 @@\n-旧\n+新" };

describe("PlanApplyDialog", () => {
  it("先 plan 渲染 diff，点确认才 apply(false)，成功后 onDone 并关闭", async () => {
    const plan = vi.fn().mockResolvedValue(textChange);
    const apply = vi.fn().mockResolvedValue({ ok: 1 });
    const onDone = vi.fn();
    const onClose = vi.fn();
    renderWithProviders(
      <PlanApplyDialog title="保存课题说明" plan={plan} apply={apply} onDone={onDone} onClose={onClose} />,
    );
    await screen.findByText("+新");
    expect(screen.getByText("-旧").className).toBe("del");
    expect(apply).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "确认执行" }));
    expect(apply).toHaveBeenCalledWith(false);
    expect(onDone).toHaveBeenCalledWith({ ok: 1 });
    expect(onClose).toHaveBeenCalled();
  });

  it("通用预览里的列表键显示中文名，未知键回退原键名", async () => {
    renderWithProviders(
      <PlanApplyDialog
        title="改名"
        plan={async () => ({ citekeys: ["a2020"], related_edits: ["b2021"], weird_key: ["x"] })}
        apply={async () => ({})}
        onClose={() => undefined}
      />,
    );
    await screen.findByText("涉及文献（1）");
    expect(screen.getByText("相关文献的改动（1）")).toBeTruthy();
    expect(screen.getByText("weird_key（1）")).toBeTruthy();
  });

  it("apply 返回 job_id → toast 带查看链接并回调 onJob", async () => {
    const onJob = vi.fn();
    renderWithProviders(
      <PlanApplyDialog
        title="重生成笔记"
        jobLabel="重新生成笔记"
        plan={async () => ({ summary: "将重生成 1 篇", warnings: ["会消耗 LLM 额度"] })}
        apply={async () => ({ job_id: "j9" })}
        onJob={onJob}
        onClose={() => undefined}
      />,
    );
    await screen.findByText("将重生成 1 篇");
    expect(screen.getByText("会消耗 LLM 额度")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "确认执行" }));
    await screen.findByText("已开始：重新生成笔记");
    expect(screen.getByRole("link", { name: "查看" }).getAttribute("href")).toBe("/jobs/j9");
    expect(onJob).toHaveBeenCalledWith("j9");
  });

  it("confirmation_required → ConfirmDialog 展示 details，确认后 apply(true)", async () => {
    const apply = vi
      .fn()
      .mockRejectedValueOnce(new ApiError(409, "confirmation_required", "需要确认", { 预计调用次数: 12 }))
      .mockResolvedValueOnce({ job_id: "j1" });
    renderWithProviders(
      <PlanApplyDialog title="开始入库" plan={async () => ({ summary: "x" })} apply={apply} onClose={() => undefined} />,
    );
    await screen.findByText("x");
    await userEvent.click(screen.getByRole("button", { name: "确认执行" }));
    await screen.findByText("预计调用次数：12");
    expect(apply).toHaveBeenCalledTimes(1);
    const dialogs = screen.getAllByRole("dialog");
    const confirm = dialogs[dialogs.length - 1]!;
    await userEvent.click(confirm.querySelector<HTMLButtonElement>("button.primary")!);
    expect(apply).toHaveBeenNthCalledWith(2, true);
    await screen.findByText("已开始：开始入库");
  });

  it("422 在对话框里显示服务端 message，且可再次点击", async () => {
    const apply = vi.fn().mockRejectedValue(new ApiError(422, "validation", "新 citekey 不合法"));
    renderWithProviders(
      <PlanApplyDialog title="改名" plan={async () => ({ summary: "s" })} apply={apply} onClose={() => undefined} />,
    );
    await screen.findByText("s");
    await userEvent.click(screen.getByRole("button", { name: "确认执行" }));
    await screen.findByText("新 citekey 不合法");
    expect((screen.getByRole("button", { name: "确认执行" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("locked 显示占用文案与查看任务链接", async () => {
    renderWithProviders(
      <PlanApplyDialog
        title="t"
        plan={async () => ({ summary: "s" })}
        apply={async () => {
          throw new ApiError(423, "locked", "x");
        }}
        onClose={() => undefined}
      />,
    );
    await screen.findByText("s");
    await userEvent.click(screen.getByRole("button", { name: "确认执行" }));
    await screen.findByText("库正被其他任务占用，稍后再试");
    expect(screen.getByRole("link", { name: "查看任务" }).getAttribute("href")).toBe("/jobs");
  });

  it("plan 失败时显示错误且不能执行", async () => {
    renderWithProviders(
      <PlanApplyDialog
        title="t"
        plan={async () => {
          throw new ApiError(404, "not_found", "找不到这篇");
        }}
        apply={async () => ({})}
        onClose={() => undefined}
      />,
    );
    await screen.findByText("找不到这篇");
    expect((screen.getByRole("button", { name: "确认执行" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("自定义 renderPlan 优先", async () => {
    renderWithProviders(
      <PlanApplyDialog
        title="t"
        plan={async () => 3}
        renderPlan={(n) => <p>共 {n} 项</p>}
        apply={async () => ({})}
        onClose={() => undefined}
      />,
    );
    await screen.findByText("共 3 项");
  });
});
