import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { AsyncButton } from "../../components/AsyncButton";
import { PaperCard } from "../../components/PaperCard";
import { useToast } from "../../components/Toasts";
import { errorText } from "../../lib/errorText";
import { wordErrorText } from "../../lib/word";
import { useInsertIntoWord } from "../../lib/wordInsert";
import { COMMON_TEXT, WORD_TEXT } from "../../text";

const MAX_PENDING = 20;

interface Pending {
  citekey: string;
  title: string;
}

interface Props {
  doc: string | undefined;
  /** 文档当前样式 id，用作样式下拉的初值 */
  currentStyle: string | null;
}

/** 卡片 2：搜索文献 → 待插入 → 插入到光标处；样式切换与参考文献表位置。 */
export function InsertCard({ doc, currentStyle }: Props) {
  const toast = useToast();
  const qc = useQueryClient();
  const insert = useInsertIntoWord();
  const [text, setText] = useState("");
  const [debounced, setDebounced] = useState("");
  const [pending, setPending] = useState<Pending[]>([]);
  const [merge, setMerge] = useState(true);
  const [styleId, setStyleId] = useState("");

  useEffect(() => {
    const t = setTimeout(() => setDebounced(text.trim()), 300);
    return () => clearTimeout(t);
  }, [text]);

  const results = useQuery({
    queryKey: [...qk.papers, "word-search", debounced],
    queryFn: () => unwrap(client.GET("/api/v1/papers", { params: { query: { text: debounced, limit: 8 } } })),
    enabled: debounced !== "",
  });
  const styles = useQuery({
    queryKey: [...qk.word, "styles"],
    queryFn: () => unwrap(client.GET("/api/v1/word/styles")),
    staleTime: 60_000,
  });

  useEffect(() => {
    if (currentStyle) setStyleId(currentStyle);
  }, [currentStyle]);

  const add = (p: Pending) =>
    setPending((xs) => (xs.length >= MAX_PENDING || xs.some((x) => x.citekey === p.citekey) ? xs : [...xs, p]));

  const doInsert = async () => {
    const ok = await insert(
      pending.map((p) => p.citekey),
      { doc, mergeAdjacent: merge },
    );
    if (ok) setPending([]);
  };

  const applyStyle = async () => {
    try {
      const r = await unwrap(
        client.POST("/api/v1/word/style", { body: { ...(doc ? { doc } : {}), style: styleId } }),
      );
      const name = styles.data?.find((s) => s.id === styleId)?.name ?? r.style;
      toast({ text: WORD_TEXT.styleApplied(name), kind: "ok" });
      void qc.invalidateQueries({ queryKey: [...qk.word] });
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };

  const bibHere = async () => {
    try {
      await unwrap(client.POST("/api/v1/word/bibliography/here", { body: doc ? { doc } : {} }));
      toast({ text: WORD_TEXT.bibMoved, kind: "ok" });
      void qc.invalidateQueries({ queryKey: [...qk.word] });
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };

  const full = pending.length >= MAX_PENDING;

  return (
    <section className="card word-card" aria-label={WORD_TEXT.insertTitle}>
      <h4>{WORD_TEXT.insertTitle}</h4>
      <div className="form-stack">
        <label>
          {WORD_TEXT.searchLabel}
          <input
            type="search"
            value={text}
            placeholder={WORD_TEXT.searchPlaceholder}
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        {results.isPending && debounced !== "" && <div className="muted">{COMMON_TEXT.loading}</div>}
        {results.isError && <div className="error-text">{errorText(results.error)}</div>}
        {results.isSuccess && results.data.items.length === 0 && (
          <div className="muted">{WORD_TEXT.searchNone}</div>
        )}
        {debounced !== "" &&
          results.data?.items.map((p) => {
            const picked = pending.some((x) => x.citekey === p.citekey);
            return (
              <PaperCard
                key={p.citekey}
                paper={p}
                compact
                extra={
                  <button
                    type="button"
                    disabled={picked || full}
                    aria-label={`${WORD_TEXT.pick} ${p.citekey}`}
                    onClick={() => add({ citekey: p.citekey, title: p.title })}
                  >
                    {picked ? WORD_TEXT.picked : WORD_TEXT.pick}
                  </button>
                }
              />
            );
          })}

        <div>
          <strong>{WORD_TEXT.pendingTitle}</strong>
          {pending.length === 0 ? (
            <span className="muted"> {WORD_TEXT.pendingNone}</span>
          ) : (
            <div className="tag-chips" data-testid="word-pending">
              {pending.map((p) => (
                <span key={p.citekey} className="tag-chip" title={p.title}>
                  {p.citekey}{" "}
                  <button
                    type="button"
                    className="small"
                    aria-label={WORD_TEXT.pendingRemove(p.citekey)}
                    onClick={() => setPending((xs) => xs.filter((x) => x.citekey !== p.citekey))}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}
          {full && <div className="muted">{WORD_TEXT.pendingFull}</div>}
        </div>

        <div className="row-gap">
          <AsyncButton className="primary" disabled={pending.length === 0} onClick={doInsert}>
            {WORD_TEXT.insertHere}
          </AsyncButton>
          <label className="inline-check">
            <input type="checkbox" checked={merge} onChange={(e) => setMerge(e.target.checked)} />
            {WORD_TEXT.mergeAdjacent}
          </label>
        </div>

        <div className="row-gap">
          <label>
            {WORD_TEXT.style}
            <select value={styleId} onChange={(e) => setStyleId(e.target.value)}>
              {styleId === "" && <option value="" />}
              {(styles.data ?? []).map((s) => (
                <option key={s.id} value={s.id} disabled={!s.available}>
                  {s.name}
                  {s.available ? "" : WORD_TEXT.styleUnavailable}
                </option>
              ))}
            </select>
          </label>
          <AsyncButton disabled={styleId === ""} onClick={applyStyle}>
            {WORD_TEXT.applyStyle}
          </AsyncButton>
        </div>
        <div>
          <AsyncButton onClick={bibHere}>{WORD_TEXT.bibHere}</AsyncButton>
        </div>
      </div>
    </section>
  );
}
