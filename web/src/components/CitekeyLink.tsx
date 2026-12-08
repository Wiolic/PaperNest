import { useOpenPaper } from "../lib/openPaper";

/** citekey 链接：点开全局阅读窗格（不离开当前页面）。 */
export function CitekeyLink({ citekey, label }: { citekey: string; label?: string }) {
  const open = useOpenPaper();
  return (
    <button type="button" className="link-button citekey-link" onClick={() => open(citekey)}>
      {label ?? citekey}
    </button>
  );
}
