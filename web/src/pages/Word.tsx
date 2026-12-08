import { EmptyState } from "../components/EmptyState";
import { WORD_TEXT } from "../text";

/** 阶段 10 才有功能；这里不调用任何接口。 */
export default function Word() {
  return (
    <div className="page-stack">
      <p>{WORD_TEXT.intro}</p>
      <EmptyState text={WORD_TEXT.empty} action={{ label: WORD_TEXT.action, to: "/library" }} />
    </div>
  );
}
