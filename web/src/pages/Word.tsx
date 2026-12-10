import { useQuery, useQueryClient } from "@tanstack/react-query";
import { client, unwrap } from "../api/client";
import { qk } from "../api/queries";
import { useDocStatus, useSelectedWordDoc, useWordStatus } from "../lib/word";
import { WORD_TEXT } from "../text";
import { AutociteCard } from "./word/AutociteCard";
import { DocCard } from "./word/DocCard";
import { FinalCard } from "./word/FinalCard";
import { InsertCard } from "./word/InsertCard";

/** Word 页（规格 10 第 11.1 节）：文档 / 插入引用 / 自动建议 / 定稿与旧文档四张卡片。 */
export default function Word() {
  const qc = useQueryClient();
  const status = useWordStatus(true);
  const connected = status.isSuccess;
  const { doc, shown, select } = useSelectedWordDoc(status.data?.documents);
  const docStatus = useDocStatus(doc, shown?.key, connected);
  const styles = useQuery({
    queryKey: [...qk.word, "styles"],
    queryFn: () => unwrap(client.GET("/api/v1/word/styles")),
    staleTime: 60_000,
  });
  const styleId = docStatus.data?.style ?? null;
  const styleName = styleId ? (styles.data?.find((s) => s.id === styleId)?.name ?? styleId) : null;

  // 未连接时其余卡片置灰（fieldset disabled 同时挡住键盘与点击）
  const rest = (
    <fieldset className="word-rest" disabled={!connected} aria-disabled={!connected}>
      <div className="page-stack">
        <InsertCard doc={doc} currentStyle={styleId} />
        <AutociteCard doc={doc} />
        <FinalCard doc={doc} legacy={docStatus.data?.legacy_citemap === true} />
      </div>
    </fieldset>
  );

  return (
    <div className="page-stack">
      <p className="muted">{WORD_TEXT.intro}</p>
      <DocCard
        statusError={status.error}
        statusPending={status.isPending}
        documents={status.data?.documents ?? []}
        shown={shown}
        doc={doc}
        onSelect={select}
        onRedetect={() => void qc.invalidateQueries({ queryKey: [...qk.word] })}
        docStatus={docStatus.data}
        docError={docStatus.error}
        styleName={styleName}
      />
      {rest}
    </div>
  );
}
