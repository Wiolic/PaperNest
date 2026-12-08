import { useCallback, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { UI_TEXT } from "../text";

/** 包装异步动作：进行中 pending=true，且同一时刻不会重复触发。 */
export function useAsyncAction<A extends unknown[]>(fn: (...args: A) => Promise<unknown> | void) {
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const run = useCallback(
    async (...args: A) => {
      if (busy.current) return;
      busy.current = true;
      setPending(true);
      try {
        await fn(...args);
      } finally {
        busy.current = false;
        setPending(false);
      }
    },
    [fn],
  );
  return { run, pending };
}

interface Props extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onClick"> {
  onClick: () => Promise<unknown> | void;
  children: ReactNode;
}

/** 请求进行中禁用并显示"…"（规格 5.3）。onClick 里抛的错由调用方自己处理。 */
export function AsyncButton({ onClick, children, disabled, ...rest }: Props) {
  const { run, pending } = useAsyncAction(onClick);
  return (
    <button type="button" {...rest} disabled={disabled || pending} onClick={() => void run()}>
      {pending ? UI_TEXT.pending : children}
    </button>
  );
}
