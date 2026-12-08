import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import { ERROR_TEXT, UI_TEXT } from "../text";
import { useToast } from "./Toasts";

const ACCEPT = [".pdf", ".docx", ".doc"];

export function isAcceptedFile(name: string): boolean {
  const lower = name.toLowerCase();
  return ACCEPT.some((ext) => lower.endsWith(ext));
}

/** 上传到 inbox：过滤扩展名（被拒文件名 toast 列出）、多文件一次请求、成功 toast 带"去入库"。 */
export function useUploadFiles(): (files: File[]) => Promise<void> {
  const qc = useQueryClient();
  const toast = useToast();
  return useCallback(
    async (files: File[]) => {
      const accepted = files.filter((f) => isAcceptedFile(f.name));
      const rejected = files.filter((f) => !isAcceptedFile(f.name)).map((f) => f.name);
      if (rejected.length > 0) toast({ text: UI_TEXT.rejectedFiles(rejected), kind: "warn" });
      if (accepted.length === 0) return;
      const form = new FormData();
      for (const f of accepted) form.append("files", f, f.name);
      try {
        const result = await unwrap(
          client.POST("/api/v1/inbox", {
            body: { files: [] },
            // 多文件走 multipart；Content-Type 由浏览器带上 boundary
            bodySerializer: () => form,
          }),
        );
        const n = result.files.length;
        toast({
          text: UI_TEXT.uploadedToInbox(n, Math.max(0, accepted.length - n)),
          kind: "ok",
          action: { label: UI_TEXT.goIngest, to: "/ingest" },
        });
        void qc.invalidateQueries({ queryKey: [...qk.inbox] });
        void qc.invalidateQueries({ queryKey: [...qk.overview] });
      } catch (e) {
        toast({ text: e instanceof ApiError ? e.message : ERROR_TEXT.unknown, kind: "error" });
      }
    },
    [qc, toast],
  );
}

/** 大块虚线框 + "选择文件"按钮。拖放由全局 GlobalDropOverlay 统一处理，这里只负责外观与文件选择。 */
export function DropZone({ large }: { large?: boolean }) {
  const upload = useUploadFiles();
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className={`dropzone ${large ? "large" : ""}`}>
      <span>{UI_TEXT.dropHint}</span>{" "}
      <button type="button" onClick={() => input.current?.click()}>
        {UI_TEXT.chooseFiles}
      </button>
      <input
        ref={input}
        type="file"
        multiple
        accept={ACCEPT.join(",")}
        hidden
        data-testid="file-input"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length > 0) void upload(files);
        }}
      />
    </div>
  );
}

function hasFiles(e: DragEvent): boolean {
  return Array.from(e.dataTransfer?.types ?? []).includes("Files");
}

/** 全窗口拖放：拖入文件显示遮罩，松开上传。 */
export function GlobalDropOverlay() {
  const upload = useUploadFiles();
  const [active, setActive] = useState(false);
  const depth = useRef(0);
  const uploadRef = useRef(upload);
  uploadRef.current = upload;

  useEffect(() => {
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth.current += 1;
      setActive(true);
    };
    const over = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth.current = Math.max(0, depth.current - 1);
      if (depth.current === 0) setActive(false);
    };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth.current = 0;
      setActive(false);
      void uploadRef.current(Array.from(e.dataTransfer?.files ?? []));
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
    };
  }, []);

  if (!active) return null;
  return (
    <div className="drop-overlay" aria-hidden="true">
      {UI_TEXT.dropRelease}
    </div>
  );
}
