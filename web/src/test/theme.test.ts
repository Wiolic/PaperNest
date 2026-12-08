import { describe, expect, it } from "vitest";
import css from "../theme.css?raw";

// 规格 5.1：主题变量的值
const EXPECTED: Record<string, string> = {
  bg: "#FAF9F5",
  sidebar: "#F0EEE6",
  card: "#FFFFFF",
  "card-hover": "#F5F3EC",
  primary: "#2E6BD1",
  "primary-hover": "#2459B3",
  "primary-soft": "#E8EFFB",
  "primary-2": "#6F95D9",
  line: "#E5E2D8",
  "line-strong": "#D3CFC2",
  ink: "#1F1E1B",
  muted: "#6B6A63",
  warn: "#B26B1F",
  danger: "#B54A3F",
  ok: "#3F7D53",
};

function value(name: string): string | undefined {
  const m = new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`).exec(css);
  return m?.[1]?.toUpperCase();
}

// WCAG 2.x 相对亮度与对比度
function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

describe("theme.css", () => {
  for (const [name, v] of Object.entries(EXPECTED)) {
    it(`--${name} = ${v}`, () => {
      expect(value(name)).toBe(v.toUpperCase());
    });
  }
  it("对比度：ink/bg ≥ 15，muted/bg ≥ 5，白字/primary ≥ 4.5", () => {
    expect(contrast(value("ink")!, value("bg")!)).toBeGreaterThanOrEqual(15);
    expect(contrast(value("muted")!, value("bg")!)).toBeGreaterThanOrEqual(5);
    expect(contrast("#FFFFFF", value("primary")!)).toBeGreaterThanOrEqual(4.5);
  });
  it("焦点环用 --primary 2px，并关闭动画", () => {
    expect(css).toMatch(/:focus-visible\s*{[^}]*2px solid var\(--primary\)/);
    expect(css).toContain("prefers-reduced-motion");
  });
  it("阅读窗格滑入 200ms", () => {
    expect(css).toMatch(/animation:\s*pane-in 200ms/);
  });
});
