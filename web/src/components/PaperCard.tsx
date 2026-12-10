import type { ReactNode } from "react";
import type { components } from "../api/schema";
import { useOpenFile } from "../lib/openFile";
import { useOpenPaper } from "../lib/openPaper";
import { LIBRARY_TEXT } from "../text";

type PaperRow = components["schemas"]["PaperRow"];

interface Props {
  paper: PaperRow;
  /** 精简版（总览用）：只有标题、期刊·年份·citekey 和"笔记"按钮 */
  compact?: boolean;
  /** 放在按钮区最前面的额外控件（如 Word 页的"加入"） */
  extra?: ReactNode;
}

export function metaLine(p: Pick<PaperRow, "journal" | "year" | "citekey">): string {
  return [p.journal || LIBRARY_TEXT.journalUnknown, p.year ?? LIBRARY_TEXT.yearUnknown, p.citekey].join(" · ");
}

/** 文献卡片（规格 09 第 6.2 节）：标题、期刊·年份·citekey、标签、关键词、笔记 / PDF 按钮。 */
export function PaperCard({ paper, compact = false, extra }: Props) {
  const openPaper = useOpenPaper();
  const openFile = useOpenFile();
  return (
    <article className={compact ? "paper-card compact" : "paper-card"}>
      <div className="paper-card-main">
        <div className="paper-card-title">{paper.title}</div>
        <div className="muted">{metaLine(paper)}</div>
        {!compact && paper.tags.length > 0 && (
          <div className="tag-chips">
            {paper.tags.map((t) => (
              <span key={t} className="tag-chip">
                {t}
              </span>
            ))}
          </div>
        )}
        {!compact && paper.keywords.length > 0 && (
          <div className="muted paper-card-keywords">{paper.keywords.join("，")}</div>
        )}
      </div>
      <div className="paper-card-actions">
        {extra}
        <button type="button" onClick={() => openPaper(paper.citekey)}>
          {LIBRARY_TEXT.note}
        </button>
        {!compact &&
          (paper.has_pdf ? (
            <button type="button" onClick={() => void openFile(paper.citekey, "pdf")}>
              {LIBRARY_TEXT.pdf}
            </button>
          ) : (
            <button type="button" disabled>
              {LIBRARY_TEXT.noPdf}
            </button>
          ))}
      </div>
    </article>
  );
}
