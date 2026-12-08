import { act, screen } from "@testing-library/react";
import { useNavigate } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { renderWithProviders } from "../test/fakeApi";
import { ScrollKeeper } from "./ScrollKeeper";

let nav: ReturnType<typeof useNavigate>;
function Probe() {
  nav = useNavigate();
  return null;
}
const main = () => document.querySelector<HTMLElement>(".main")!;

function setup(route: string) {
  return renderWithProviders(
    <>
      <main className="main" data-testid="main" />
      <Probe />
      <ScrollKeeper />
    </>,
    { route },
  );
}

describe("ScrollKeeper", () => {
  it("同页只改查询参数（开关阅读窗格）不动滚动位置；换页回到顶部；后退恢复原位置", () => {
    setup("/library");
    main().scrollTop = 420;
    act(() => nav("/library?open=a", { replace: true }));
    expect(main().scrollTop).toBe(420);
    act(() => nav("/library", { replace: true }));
    expect(main().scrollTop).toBe(420);

    act(() => nav("/jobs"));
    expect(main().scrollTop).toBe(0);

    act(() => nav(-1));
    expect(screen.getByTestId("main")).toBeTruthy();
    expect(main().scrollTop).toBe(420);
  });
});
