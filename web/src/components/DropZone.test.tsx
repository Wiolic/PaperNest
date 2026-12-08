import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FakeApi, renderWithProviders } from "../test/fakeApi";
import { GlobalDropOverlay } from "./DropZone";

describe("全局拖放", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  const drop = (files: File[]) =>
    fireEvent.drop(window, { dataTransfer: { files, types: ["Files"] } });

  it("drop 触发一次 multipart 上传，非法扩展名在 toast 里列出", async () => {
    api.on("POST", "/api/v1/inbox", {
      status: 201,
      json: { files: [{ name: "a.pdf", path: "x", size: 1 }, { name: "b.docx", path: "y", size: 1 }] },
    });
    renderWithProviders(<GlobalDropOverlay />);
    drop([
      new File(["1"], "a.pdf"),
      new File(["2"], "b.docx"),
      new File(["3"], "c.txt"),
      new File(["4"], "d.png"),
    ]);
    await screen.findByText("只接受 .pdf .docx .doc，已拒绝：c.txt、d.png");
    await screen.findByText("已放入 inbox 2 个文件");
    expect(screen.getByRole("link", { name: "去入库" }).getAttribute("href")).toBe("/ingest");
    const calls = api.calls("POST", "/api/v1/inbox");
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers["content-type"]).toContain("multipart/form-data");
    const body = String(calls[0]!.body);
    // jsdom 的 File 与 undici 的 FormData 不兼容，文件名会变成 blob，只数字段个数：2 个合法文件，非法的没发
    expect(body.match(/name="files"/g)).toHaveLength(2);
  });

  it("全是非法文件时不发请求", async () => {
    renderWithProviders(<GlobalDropOverlay />);
    drop([new File(["x"], "n.txt")]);
    await screen.findByText(/已拒绝：n\.txt/);
    await waitFor(() => expect(api.calls("POST", "/api/v1/inbox")).toHaveLength(0));
  });

  it("拖入文件显示遮罩，离开后消失", () => {
    renderWithProviders(<GlobalDropOverlay />);
    const dt = { types: ["Files"], files: [] };
    fireEvent.dragEnter(window, { dataTransfer: dt });
    expect(screen.getByText("松开以放入 inbox")).toBeTruthy();
    fireEvent.dragLeave(window, { dataTransfer: dt });
    expect(screen.queryByText("松开以放入 inbox")).toBeNull();
  });
});
