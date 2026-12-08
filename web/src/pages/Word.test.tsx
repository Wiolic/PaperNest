import { screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FakeApi, renderWithProviders } from "../test/fakeApi";
import Word from "./Word";

describe("Word 页", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("只显示说明与空态，不发任何请求", async () => {
    renderWithProviders(<Word />);
    expect(screen.getByText(/阶段 10/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "去文献库" })).toBeTruthy();
    await new Promise((r) => setTimeout(r, 20));
    expect(api.log).toHaveLength(0);
  });
});
