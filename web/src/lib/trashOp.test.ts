import { describe, expect, it } from "vitest";
import { trashOpLabel } from "../text";

describe("trashOpLabel", () => {
  it("已知取值译成中文，回滚后缀读作（回滚），未知回退原值", () => {
    expect(trashOpLabel("inbox-clear")).toBe("清理 inbox");
    expect(trashOpLabel("merge-rollback")).toBe("合并（回滚）");
    expect(trashOpLabel("something-new")).toBe("something-new");
  });
});
