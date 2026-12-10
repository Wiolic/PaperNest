import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import type { components } from "../../api/schema";
import { AsyncButton } from "../../components/AsyncButton";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { useToast } from "../../components/Toasts";
import { copyText } from "../../lib/clipboard";
import { wordErrorText } from "../../lib/word";
import { WORD_TEXT } from "../../text";

type PlainPlan = components["schemas"]["PlainCopyPlan"];
type PlainResult = components["schemas"]["PlainCopyResult"];
type LegacyPlan = components["schemas"]["LegacyPlan"];

function PlainPreview({ plan }: { plan: PlainPlan }) {
  const fields = Object.entries(plan.counts.fields ?? {}).filter(([, n]) => n > 0);
  return (
    <div>
      <p>{WORD_TEXT.plainIntro}</p>
      <ul>
        <li>{WORD_TEXT.plainCites(plan.counts.cites)}</li>
        <li>{WORD_TEXT.plainBibs(plan.counts.bibliographies)}</li>
        {fields.map(([k, n]) => (
          <li key={k}>{WORD_TEXT.plainFields(k, n)}</li>
        ))}
        <li>{WORD_TEXT.plainOther(plan.counts.other_fields)}</li>
      </ul>
      <p>
        {WORD_TEXT.plainPath}：<code className="mono">{plan.copy_path}</code>
      </p>
    </div>
  );
}

function LegacyPreview({ plan }: { plan: LegacyPlan }) {
  const markers = plan.markers ?? [];
  const unknown = plan.unknown_markers ?? [];
  const missing = plan.missing ?? [];
  const refs = (plan.references_preview ?? []).slice(0, 3);
  return (
    <div>
      <p>{WORD_TEXT.upgradeIntro}</p>
      {plan.note && <p className="warn-text">{plan.note}</p>}
      <ul>
        <li>{markers.length > 0 ? WORD_TEXT.upgradeConvertible(markers.length) : WORD_TEXT.upgradeNone}</li>
        <li>{WORD_TEXT.upgradeStyle(plan.target_style)}</li>
        {unknown.length > 0 && <li>{WORD_TEXT.upgradeUnknown(unknown.length)}</li>}
        {missing.length > 0 && <li>{WORD_TEXT.upgradeMissing(missing.join("，"))}</li>}
      </ul>
      {unknown.length > 0 && (
        <ul data-testid="legacy-unknown">
          {unknown.map((u, i) => (
            <li key={i}>
              <code className="mono">{u.marker}</code> {u.paragraph}
            </li>
          ))}
        </ul>
      )}
      {refs.length > 0 && (
        <>
          <strong>{WORD_TEXT.upgradeRefs}</strong>
          <ol data-testid="legacy-refs">
            {refs.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ol>
        </>
      )}
      {(plan.warnings ?? []).length > 0 && (
        <ul className="warn-text">
          {plan.warnings!.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** 卡片 4：纯文本副本（plan → 预览 → apply）；检测到旧 citemap 时多一个"升级旧文档"。 */
export function FinalCard({ doc, legacy }: { doc: string | undefined; legacy: boolean }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [plainPlan, setPlainPlan] = useState<PlainPlan | null>(null);
  const [plainResult, setPlainResult] = useState<PlainResult | null>(null);
  // apply 后 plan 就清掉了，打开文件夹要用的原文档 key 另存
  const [plainDocKey, setPlainDocKey] = useState<string | undefined>(undefined);
  const [legacyPlan, setLegacyPlan] = useState<LegacyPlan | null>(null);

  const planPlain = async () => {
    try {
      setPlainPlan(await unwrap(client.POST("/api/v1/word/plain/plan", { body: doc ? { doc } : {} })));
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };
  const applyPlain = async () => {
    if (!plainPlan) return;
    try {
      const r = await unwrap(client.POST("/api/v1/word/plain/apply", { body: plainPlan }));
      setPlainResult(r);
      setPlainDocKey(plainPlan.doc_key);
      setPlainPlan(null);
      toast({ text: WORD_TEXT.plainDone, kind: "ok" });
    } catch (e) {
      setPlainPlan(null);
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };
  const copyPath = async (path: string) => {
    const ok = await copyText(path);
    toast(ok ? { text: WORD_TEXT.copied, kind: "ok", timeoutMs: 2500 } : { text: WORD_TEXT.copyFailed, kind: "error" });
  };

  const revealFolder = async () => {
    try {
      await unwrap(client.POST("/api/v1/word/reveal", { body: plainDocKey ? { doc: plainDocKey } : {} }));
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };

  const planLegacy = async () => {
    try {
      setLegacyPlan(await unwrap(client.POST("/api/v1/word/legacy/plan", { body: doc ? { doc } : {} })));
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };
  const applyLegacy = async () => {
    if (!legacyPlan) return;
    try {
      const r = await unwrap(client.POST("/api/v1/word/legacy/apply", { body: legacyPlan }));
      setLegacyPlan(null);
      toast({ text: WORD_TEXT.upgradeDone(r.converted), kind: "ok" });
      void qc.invalidateQueries({ queryKey: [...qk.word] });
    } catch (e) {
      setLegacyPlan(null);
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };

  return (
    <section className="card word-card" aria-label={WORD_TEXT.finalTitle}>
      <h4>{WORD_TEXT.finalTitle}</h4>
      <div className="form-stack">
        <div className="form-stack">
          <p className="word-hint">{WORD_TEXT.plainHint}</p>
          <div>
            <AsyncButton onClick={planPlain}>{WORD_TEXT.plain}</AsyncButton>
          </div>
        </div>
        {legacy && (
          <div className="form-stack">
            <p className="word-hint">{WORD_TEXT.upgradeHint}</p>
            <div>
              <AsyncButton onClick={planLegacy}>{WORD_TEXT.upgrade}</AsyncButton>
            </div>
          </div>
        )}
        {plainResult && (
          <div data-testid="plain-result">
            <div>{WORD_TEXT.plainWhere}：</div>
            <code className="mono">{plainResult.path}</code>{" "}
            <button type="button" className="small" onClick={() => void copyPath(plainResult.path)}>
              {WORD_TEXT.copyPath}
            </button>{" "}
            <button type="button" className="small" onClick={() => void revealFolder()}>
              {WORD_TEXT.revealFolder}
            </button>
            {(plainResult.warnings ?? []).length > 0 && (
              <ul className="warn-text">
                {plainResult.warnings!.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>

      {plainPlan && (
        <ConfirmDialog
          title={WORD_TEXT.plainTitle}
          body={<PlainPreview plan={plainPlan} />}
          confirmText={WORD_TEXT.plainConfirm}
          onClose={() => setPlainPlan(null)}
          onConfirm={applyPlain}
        />
      )}
      {legacyPlan && (
        <ConfirmDialog
          title={WORD_TEXT.upgradeTitle}
          body={<LegacyPreview plan={legacyPlan} />}
          confirmText={WORD_TEXT.upgradeConfirm}
          onClose={() => setLegacyPlan(null)}
          onConfirm={applyLegacy}
        />
      )}
    </section>
  );
}
