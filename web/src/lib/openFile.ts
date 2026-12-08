import { useCallback } from "react";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { useToast } from "../components/Toasts";
import { ERROR_TEXT, LIBRARY_TEXT } from "../text";

export type OpenWhich = "pdf" | "note" | "si";

/**
 * 用系统程序打开某篇的 PDF / 笔记 / SI（`POST /papers/{ck}/open`，规格 09 第 4.3 节）。
 * 失败（如无 PDF → 404 source_missing）只弹 toast，不打断页面。
 */
export function useOpenFile(): (citekey: string, which: OpenWhich, si?: number) => Promise<void> {
  const toast = useToast();
  return useCallback(
    async (citekey, which, si) => {
      try {
        await unwrap(
          client.POST("/api/v1/papers/{ck}/open", {
            params: { path: { ck: citekey } },
            body: si === undefined ? { which } : { which, si },
          }),
        );
      } catch (e) {
        toast({
          text: e instanceof ApiError ? e.message : `${LIBRARY_TEXT.openFailed}：${ERROR_TEXT.unknown}`,
          kind: "error",
        });
      }
    },
    [toast],
  );
}
