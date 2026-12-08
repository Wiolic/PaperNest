import { describe, expect, it } from "vitest";
import css from "../theme.css?raw";

// 规格 5.1：10 个主题变量的值
const EXPECTED: Record<string, string> = {
  bg: "#F4F1EC",
  card: "#E6E9E4",
  primary: "#5B7C99",
  "primary-2": "#7B93AB",
  line: "#C4D1DB",
  ink: "#2E3A44",
  muted: "#6B7680",
  warn: "#B5835A",
  danger: "#A35D5D",
  ok: "#6B8F71",
};

describe("theme.css", () => {
  for (const [name, value] of Object.entries(EXPECTED)) {
    it(`--${name} = ${value}`, () => {
      const m = new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`).exec(css);
      expect(m?.[1]?.toUpperCase()).toBe(value.toUpperCase());
    });
  }
  it("焦点环用 --primary 2px，并关闭动画", () => {
    expect(css).toMatch(/:focus-visible\s*{[^}]*2px solid var\(--primary\)/);
    expect(css).toContain("prefers-reduced-motion");
  });
});
