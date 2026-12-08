import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { ConfirmDialog } from "./ConfirmDialog";

function Host({ onConfirm = () => undefined }: { onConfirm?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>打开</button>
      {open && (
        <ConfirmDialog
          title="确认删除"
          body="真的吗"
          details={{ 数量: 3 }}
          danger
          onConfirm={onConfirm}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

describe("ConfirmDialog", () => {
  it("显示标题、正文与 details", async () => {
    render(<Host />);
    await userEvent.click(screen.getByRole("button", { name: "打开" }));
    expect(screen.getByRole("dialog", { name: "确认删除" })).toBeTruthy();
    expect(screen.getByText("数量：3")).toBeTruthy();
  });

  it("Esc 关闭，焦点回到触发按钮", async () => {
    render(<Host />);
    const trigger = screen.getByRole("button", { name: "打开" });
    await userEvent.click(trigger);
    expect(document.activeElement).not.toBe(trigger);
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it("Tab 焦点锁在对话框内", async () => {
    render(<Host />);
    await userEvent.click(screen.getByRole("button", { name: "打开" }));
    const dialog = screen.getByRole("dialog");
    for (let i = 0; i < 5; i++) {
      await userEvent.tab();
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
  });

  it("点确认调用 onConfirm", async () => {
    const onConfirm = vi.fn();
    render(<Host onConfirm={onConfirm} />);
    await userEvent.click(screen.getByRole("button", { name: "打开" }));
    await userEvent.click(screen.getByRole("button", { name: "确认" }));
    expect(onConfirm).toHaveBeenCalledOnce();
  });
});
