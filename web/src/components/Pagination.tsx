import { useState, type FormEvent } from "react";
import { LIBRARY_TEXT } from "../text";

interface Props {
  page: number;
  pages: number;
  onPage: (page: number) => void;
}

/** 上一页 / 下一页 / 页码跳转（规格 09 第 6.2 节）。只有一页时不显示。 */
export function Pagination({ page, pages, onPage }: Props) {
  const [jump, setJump] = useState("");
  if (pages <= 1) return null;
  const go = (e: FormEvent) => {
    e.preventDefault();
    const n = Number(jump);
    setJump("");
    if (Number.isInteger(n) && n >= 1 && n <= pages && n !== page) onPage(n);
  };
  return (
    <nav className="pagination" aria-label="分页">
      <button type="button" disabled={page <= 1} onClick={() => onPage(page - 1)}>
        {LIBRARY_TEXT.prevPage}
      </button>
      <span>{LIBRARY_TEXT.pageInfo(page, pages)}</span>
      <button type="button" disabled={page >= pages} onClick={() => onPage(page + 1)}>
        {LIBRARY_TEXT.nextPage}
      </button>
      <form onSubmit={go}>
        <input
          type="number"
          min={1}
          max={pages}
          aria-label={LIBRARY_TEXT.jumpTo}
          placeholder={LIBRARY_TEXT.jumpTo}
          value={jump}
          onChange={(e) => setJump(e.target.value)}
        />
      </form>
    </nav>
  );
}
