import { useState } from "react";
import { copyText } from "../lib/clipboard";
import { EXT_TEXT, UI_TEXT } from "../text";
import { Modal } from "./Modal";
import { useToast } from "./Toasts";

interface Props {
  token: string;
  port: number;
  onClose: () => void;
}

/**
 * 配对令牌对话框（规格 7.2）。令牌只来自父组件的 state、只活在这个对话框里：
 * 不进 Query 缓存、不写任何 storage、不进 URL；关闭（卸载）即丢。默认遮蔽。
 */
export function TokenDialog({ token, port, onClose }: Props) {
  const toast = useToast();
  const [shown, setShown] = useState(false);
  const copy = async () => {
    const ok = await copyText(token);
    toast(
      ok
        ? { text: EXT_TEXT.tokenCopied, kind: "ok", timeoutMs: 2500 }
        : { text: EXT_TEXT.tokenCopyFailed, kind: "error" },
    );
  };
  return (
    <Modal
      title={EXT_TEXT.tokenTitle}
      onClose={onClose}
      actions={
        <button type="button" className="primary" onClick={onClose}>
          {UI_TEXT.close}
        </button>
      }
    >
      <div className="form-stack">
        <div className="row-gap">
          <input
            className="token-input"
            aria-label={EXT_TEXT.tokenLabel}
            type={shown ? "text" : "password"}
            readOnly
            autoComplete="off"
            spellCheck={false}
            value={token}
          />
          <button type="button" onClick={() => setShown((v) => !v)}>
            {shown ? EXT_TEXT.hide : EXT_TEXT.show}
          </button>
          <button type="button" onClick={() => void copy()}>
            {EXT_TEXT.copy}
          </button>
        </div>
        <div>{EXT_TEXT.tokenPort(port)}</div>
        <p className="muted">{EXT_TEXT.tokenNote}</p>
      </div>
    </Modal>
  );
}
