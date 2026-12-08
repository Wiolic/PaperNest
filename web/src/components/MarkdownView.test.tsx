import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { renderWithProviders } from "../test/fakeApi";
import { linkifyCitekeys, MarkdownView } from "./MarkdownView";

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="loc">{loc.pathname + loc.search}</div>;
}

const NL = String.fromCharCode(10);

describe("MarkdownView", () => {
  it("外部链接新标签页打开，不渲染原始 HTML", () => {
    renderWithProviders(<MarkdownView text={"[x](https://example.org) <b>raw</b>"} />);
    const a = screen.getByRole("link", { name: "x" });
    expect(a.getAttribute("target")).toBe("_blank");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    expect(document.querySelector("b")).toBeNull();
  });

  it("linkifyCitekeys 跳过行内代码与围栏代码块，正常引用照换", () => {
    const text = ["`[[citekey]]` 与 [[a2020]]", "", "```", "[[in-fence]]", "```", "", "~~~", "[[tilde]]", "~~~", "尾 ``[[x]]`` [[b2021]]"].join(NL);
    const out = linkifyCitekeys(text);
    expect(out).toContain("`[[citekey]]`");
    expect(out).toContain("[a2020](#pn-cite=a2020)");
    expect(out).toContain("[[in-fence]]");
    expect(out).toContain("[[tilde]]");
    expect(out).toContain("``[[x]]``");
    expect(out).toContain("[b2021](#pn-cite=b2021)");
  });

  it("行内代码里的 [[citekey]] 渲染成 code，不变成链接", () => {
    renderWithProviders(<MarkdownView text="`[[citekey]]` 引用" citekeyLinks />);
    expect(document.querySelector("code")!.textContent).toBe("[[citekey]]");
  });

  it("linkifyCitekeys 只换双方括号", () => {
    expect(linkifyCitekeys("见 [[2020-A-B]] 与 [c]")).toBe("见 [2020-A-B](#pn-cite=2020-A-B) 与 [c]");
  });

  it("citekeyLinks 时点击设置 open 参数且不换页", async () => {
    renderWithProviders(
      <Routes>
        <Route
          path="/topics/x"
          element={
            <>
              <MarkdownView text="见 [[2020-A-B]]。" citekeyLinks />
              <LocationProbe />
            </>
          }
        />
      </Routes>,
      { route: "/topics/x?tab=1" },
    );
    await userEvent.click(screen.getByRole("button", { name: "2020-A-B" }));
    expect(screen.getByTestId("loc").textContent).toBe("/topics/x?tab=1&open=2020-A-B");
  });
});
