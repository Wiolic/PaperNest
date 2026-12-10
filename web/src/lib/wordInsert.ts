import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { client, unwrap } from "../api/client";
import { qk } from "../api/queries";
import { useToast } from "../components/Toasts";
import { WORD_TEXT } from "../text";
import { wordErrorText } from "./word";

/**
 * 把若干篇插入 Word 光标处（`POST /word/insert`）。成功/失败都弹 toast，返回是否成功。
 * doc 为空 = 活动文档。
 */
export function useInsertIntoWord(): (
  citekeys: string[],
  opts?: { doc?: string; mergeAdjacent?: boolean },
) => Promise<boolean> {
  const toast = useToast();
  const qc = useQueryClient();
  return useCallback(
    async (citekeys, opts = {}) => {
      try {
        const r = await unwrap(
          client.POST("/api/v1/word/insert", {
            body: {
              ...(opts.doc ? { doc: opts.doc } : {}),
              citekeys,
              merge_adjacent: opts.mergeAdjacent ?? true,
            },
          }),
        );
        toast({ text: WORD_TEXT.inserted(r.rendered_text), kind: "ok" });
        void qc.invalidateQueries({ queryKey: [...qk.word] });
        return true;
      } catch (e) {
        toast({ text: wordErrorText(e), kind: "error" });
        return false;
      }
    },
    [toast, qc],
  );
}
