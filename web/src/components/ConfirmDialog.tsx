import type { ReactNode } from "react";
import { UI_TEXT } from "../text";
import { AsyncButton } from "./AsyncButton";
import { Modal } from "./Modal";

export interface ConfirmDialogProps {
  title: string;
  body?: ReactNode;
  /** 来自 confirmation_required 的 details：数量、预计调用次数等，逐项显示 */
  details?: Record<string, unknown> | null;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
  /** 返回 Promise 时按钮显示"…"直到完成；调用方在其中决定是否 onClose */
  onConfirm: () => Promise<unknown> | void;
  onClose: () => void;
}

/** 通用确认对话框。由调用方条件渲染；卸载时焦点回到触发元素。 */
export function ConfirmDialog({
  title,
  body,
  details,
  confirmText = UI_TEXT.confirm,
  cancelText = UI_TEXT.cancel,
  danger,
  onConfirm,
  onClose,
}: ConfirmDialogProps) {
  const entries = details ? Object.entries(details) : [];
  return (
    <Modal
      title={title}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            {cancelText}
          </button>
          <AsyncButton className={danger ? "danger" : "primary"} onClick={onConfirm}>
            {confirmText}
          </AsyncButton>
        </>
      }
    >
      {body && <div>{body}</div>}
      {entries.length > 0 && (
        <ul>
          {entries.map(([k, v]) => (
            <li key={k}>
              {k}：{typeof v === "object" ? JSON.stringify(v) : String(v)}
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}
