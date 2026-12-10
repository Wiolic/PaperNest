import { claimToMarkdown, resultToMarkdown, venueOf, verdictLabel, type CiteResultView } from "../lib/citeResult";
import { copyText } from "../lib/clipboard";
import { useSelectedWordDoc, useWordStatus } from "../lib/word";
import { useInsertIntoWord } from "../lib/wordInsert";
import { CITE_TEXT, WORD_TEXT } from "../text";
import { CitekeyLink } from "./CitekeyLink";
import { useToast } from "./Toasts";

/** 引文献结果：逐论点一块，候选 citekey 可点开阅读窗格，可复制 `[[citekey]]` 与 Markdown。 */
export function CiteResult({ result }: { result: CiteResultView }) {
  const toast = useToast();
  // Word 没开（状态接口非 200）就不显示"插入到 Word"
  const wordStatus = useWordStatus(false);
  const wordDoc = useSelectedWordDoc(wordStatus.data?.documents).doc;
  const insertIntoWord = useInsertIntoWord();
  const word = wordStatus.isSuccess;
  const copy = async (text: string) => {
    const ok = await copyText(text);
    toast(ok ? { text: CITE_TEXT.copied, kind: "ok", timeoutMs: 2500 } : { text: CITE_TEXT.copyFailed, kind: "error" });
  };

  return (
    <div className="page-stack" data-testid="cite-result">
      <div className="row-between">
        <h3>{CITE_TEXT.resultTitle}</h3>
        <span className="muted">{CITE_TEXT.llmCalls(result.llm_calls)}</span>
        <button type="button" onClick={() => void copy(resultToMarkdown(result))}>
          {CITE_TEXT.copyAllMarkdown}
        </button>
      </div>
      {result.claims.map((claim, i) => (
        <section className="card cite-claim" key={i}>
          <div className="row-between">
            <strong>{CITE_TEXT.claim(i + 1)}</strong>
            <button type="button" onClick={() => void copy(claimToMarkdown(claim, i))}>
              {CITE_TEXT.copyMarkdown}
            </button>
          </div>
          <p className="cite-claim-text">{claim.text}</p>
          {!claim.needs_citation ? (
            <p className="muted">{CITE_TEXT.noNeed(claim.reason_if_not ?? "")}</p>
          ) : (
            <>
              {claim.keywords.length > 0 && <p className="muted">{CITE_TEXT.keywordsLine(claim.keywords)}</p>}
              {claim.judged.length === 0 && <p className="muted">{CITE_TEXT.noCandidates}</p>}
              <ul className="cite-judged">
                {claim.judged.map((j) => (
                  <li key={j.citekey}>
                    <div className="cite-judged-head">
                      <CitekeyLink citekey={j.citekey} />
                      <span className={`verdict ${j.verdict}`}>{verdictLabel(j.verdict)}</span>
                      <button
                        type="button"
                        className="small"
                        aria-label={`${CITE_TEXT.copyCite} ${j.citekey}`}
                        onClick={() => void copy(`[[${j.citekey}]]`)}
                      >
                        {CITE_TEXT.copyCite}
                      </button>
                      {word && (
                        <button
                          type="button"
                          className="small"
                          aria-label={`${WORD_TEXT.insertToWord} ${j.citekey}`}
                          onClick={() => void insertIntoWord([j.citekey], { doc: wordDoc })}
                        >
                          {WORD_TEXT.insertToWord}
                        </button>
                      )}
                    </div>
                    <div>{j.title}</div>
                    <div className="muted">{venueOf(j)}</div>
                    <div>{j.reason}</div>
                    {j.contradicts_clause && (
                      <div className="warn-text">{CITE_TEXT.contradicts(j.contradicts_clause)}</div>
                    )}
                  </li>
                ))}
              </ul>
              {claim.skipped_candidates > 0 && (
                <p className="muted">{CITE_TEXT.skipped(claim.skipped_candidates)}</p>
              )}
            </>
          )}
        </section>
      ))}
    </div>
  );
}
