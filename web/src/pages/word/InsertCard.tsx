import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import { AsyncButton } from "../../components/AsyncButton";
import { useToast } from "../../components/Toasts";
import { errorText } from "../../lib/errorText";
import { wordErrorText } from "../../lib/word";
import { useInsertIntoWord } from "../../lib/wordInsert";
import { metaLine } from "../../components/PaperCard";
import { COMMON_TEXT, WORD_TEXT } from "../../text";

const MAX_PENDING = 20;

interface Pending {
  citekey: string;
  title: string;
  year: number | null;
}

const CHIP_TITLE_MAX = 18;

const shortTitle = (t: string) => (t.length > CHIP_TITLE_MAX ? `${t.slice(0, CHIP_TITLE_MAX)}…` : t);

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
  // null = 用户没动过下拉，取文档样式 → 库默认样式 → 列表第一项
  const [picked, setPicked] = useState<string | null>(null);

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

  const config = useQuery({
    queryKey: [...qk.settings, "config"],
    queryFn: () => unwrap(client.GET("/api/v1/config/library")),
    staleTime: 60_000,
    retry: false,
  });
  const defaultStyle = (() => {
    const w = (config.data?.config as Record<string, unknown> | undefined)?.word;
    const v = w && typeof w === "object" ? (w as Record<string, unknown>).default_style : undefined;
    return typeof v === "string" ? v : null;
  })();

  // 文档样式变化（换文档、换样式）时回到"跟随文档"
  useEffect(() => setPicked(null), [currentStyle, doc]);

  const available = (styles.data ?? []).filter((s) => s.available);
  const styleId =
    picked ??
    [currentStyle, defaultStyle].find((id) => id && available.some((s) => s.id === id)) ??
    available[0]?.id ??
    "";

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
            const isPicked = pending.some((x) => x.citekey === p.citekey);
            return (
              <div key={p.citekey} className="word-pick">
                <div className="word-pick-main">
                  <div className="word-pick-title">{p.title}</div>
                  <div className="muted">{metaLine(p)}</div>
                </div>
                <button
                  type="button"
                  disabled={isPicked || full}
                  aria-label={`${WORD_TEXT.pick} ${p.citekey}`}
                  onClick={() => add({ citekey: p.citekey, title: p.title, year: p.year ?? null })}
                >
                  {isPicked ? WORD_TEXT.picked : WORD_TEXT.pick}
                </button>
              </div>
            );
          })}

        <div className="word-pending">
          <strong>{WORD_TEXT.pendingTitle}</strong>
          {pending.length === 0 ? (
            <span className="muted">{WORD_TEXT.pendingNone}</span>
          ) : (
            <div className="tag-chips" data-testid="word-pending">
              {pending.map((p) => (
                <span key={p.citekey} className="tag-chip" title={`${p.citekey}\n${p.title}`}>
                  {shortTitle(p.title)} · {p.year ?? WORD_TEXT.pendingYearUnknown}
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
          {full && <div className="word-hint">{WORD_TEXT.pendingFull}</div>}
        </div>

        <div className="word-actions">
          <AsyncButton className="primary" disabled={pending.length === 0} onClick={doInsert}>
            {WORD_TEXT.insertHere}
          </AsyncButton>
          <label className="inline-check">
            <input type="checkbox" checked={merge} onChange={(e) => setMerge(e.target.checked)} />
            {WORD_TEXT.mergeAdjacent}
          </label>
        </div>

        <div className="word-style-row">
          <label>
            {WORD_TEXT.style}
            <select value={styleId} onChange={(e) => setPicked(e.target.value)}>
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
          <AsyncButton className="text-btn" onClick={bibHere}>
            {WORD_TEXT.bibHere}
          </AsyncButton>
          <p className="word-hint">{WORD_TEXT.bibHereHint}</p>
        </div>
      </div>
    </section>
  );
}
