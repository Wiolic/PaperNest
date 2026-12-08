import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { subscribeJob } from "./sse";
import { setSessionStatus } from "./sessionState";
import { FakeEventSource } from "../test/fakeApi";

beforeEach(() => {
  vi.useFakeTimers();
  FakeEventSource.install();
  window.history.replaceState(null, "", "/#token=tk");
});
afterEach(() => vi.useRealTimers());

describe("subscribeJob", () => {
  it("URL 带 token，分发各类事件", () => {
    const h = { onProgress: vi.fn(), onLog: vi.fn(), onSnapshot: vi.fn() };
    subscribeJob("j 1", h);
    const es = FakeEventSource.last();
    expect(es.url).toMatch(/^\/api\/v1\/jobs\/j%201\/events\?/);
    expect(es.params.get("token")).toBe("tk");
    expect(es.params.has("after")).toBe(false);
    es.emit("progress", { done: 1, total: 2, message: "m" });
    es.emit("log", { seq: 3, at: "t", text: "x" }, "3");
    es.emit("snapshot", { state: "x" });
    expect(h.onProgress).toHaveBeenCalledWith({ done: 1, total: 2, message: "m" });
    expect(h.onLog).toHaveBeenCalledWith({ seq: 3, at: "t", text: "x" });
    expect(h.onSnapshot).toHaveBeenCalledWith({ state: "x" });
  });

  it("断开 3 秒后重连并带上最后的日志 seq", () => {
    const onConnection = vi.fn();
    subscribeJob("j", { onConnection });
    const first = FakeEventSource.last();
    first.emit("log", { seq: 7, at: "t", text: "x" }, "7");
    first.fail();
    expect(first.closed).toBe(true);
    expect(onConnection).toHaveBeenLastCalledWith(false);
    vi.advanceTimersByTime(2999);
    expect(FakeEventSource.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(FakeEventSource.last().params.get("after")).toBe("7");
  });

  it("终态后关闭且不再重连", () => {
    const onStatus = vi.fn();
    subscribeJob("j", { onStatus });
    const es = FakeEventSource.last();
    es.emit("status", { status: "succeeded", result: { n: 1 }, error: null });
    expect(onStatus).toHaveBeenCalledWith({ status: "succeeded", result: { n: 1 }, error: null });
    expect(es.closed).toBe(true);
    vi.advanceTimersByTime(10_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("取消订阅后不再重连", () => {
    const stop = subscribeJob("j", {});
    FakeEventSource.last().fail();
    stop();
    vi.advanceTimersByTime(10_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("会话失效后断线不重连", () => {
    subscribeJob("j", {});
    setSessionStatus("expired");
    FakeEventSource.last().fail();
    vi.advanceTimersByTime(10_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });
});
