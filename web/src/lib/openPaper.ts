import { useCallback } from "react";
import { useSearchParams } from "react-router-dom";

/** 阅读窗格由 URL 的 `open` 参数驱动（规格 09 第 6.3 节）。 */
export const OPEN_PARAM = "open";

/**
 * 返回一个函数：在当前页面打开（或换成）某篇的阅读窗格。
 * 只改 `open` 参数且 `replace`，不新增历史记录、不卸载当前页面（第 6.2 节"保持位置"）。
 */
export function useOpenPaper(): (citekey: string) => void {
  const [, setParams] = useSearchParams();
  return useCallback(
    (citekey: string) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set(OPEN_PARAM, citekey);
          return next;
        },
        { replace: true },
      );
    },
    [setParams],
  );
}

/** 关闭阅读窗格：只删 `open` 参数。 */
export function useClosePaper(): () => void {
  const [, setParams] = useSearchParams();
  return useCallback(() => {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete(OPEN_PARAM);
        return next;
      },
      { replace: true },
    );
  }, [setParams]);
}
