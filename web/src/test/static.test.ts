import { describe, expect, it } from "vitest";

// 规格 10.2 末条：源码里不出现这些危险写法。本文件自身含有这些字符串，需排除。
const FORBIDDEN = ["dangerouslySetInnerHTML", "rehype-raw", "localStorage.setItem(", "eval("];

const modules = import.meta.glob<string>("../**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
});
const files = Object.entries(modules).filter(
  ([path]) => !path.endsWith("test/static.test.ts") && !path.endsWith("schema.d.ts"),
);

describe("静态检查", () => {
  it("扫到了源码", () => expect(files.length).toBeGreaterThan(5));
  for (const word of FORBIDDEN) {
    it(`不出现 ${word}`, () => {
      expect(files.filter(([, src]) => src.includes(word)).map(([p]) => p)).toEqual([]);
    });
  }
});
