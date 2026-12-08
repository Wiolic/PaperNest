import { useState } from "react";
import { ApiError } from "../api/errors";
import { SETTINGS_TEXT } from "../text";

interface Props {
  value: string;
  onChange: (value: string) => void;
  /** 要高亮的行号（从 1 起） */
  highlightLines?: readonly number[];
  ariaLabel?: string;
}

/** 等宽 textarea + 行号；可高亮指定行（服务端校验报错的位置）。行高固定 20px 以便行号、高亮带与文字对齐。 */
export function YamlEditor({ value, onChange, highlightLines = [], ariaLabel = SETTINGS_TEXT.editorLabel }: Props) {
  const [scrollTop, setScrollTop] = useState(0);
  const count = value.split("\n").length;
  const hl = new Set(highlightLines);
  const lines = Array.from({ length: count }, (_, i) => i + 1);
  // 内容随 scrollTop 平移，行号栏与高亮带都跟着 textarea 滚
  const shift = { transform: `translateY(${-scrollTop}px)` };

  return (
    <div className="yaml-editor">
      <div className="yaml-gutter" aria-hidden="true">
        <div style={shift}>
          {lines.map((n) => (
            <div key={n} className={hl.has(n) ? "hl" : ""} data-line={n}>
              {n}
            </div>
          ))}
        </div>
      </div>
      <div className="yaml-body">
        <div className="yaml-bands" aria-hidden="true">
          <div style={shift}>
            {lines.map((n) => (
              <div key={n} className={hl.has(n) ? "hl" : ""} />
            ))}
          </div>
        </div>
        <textarea
          aria-label={ariaLabel}
          spellCheck={false}
          wrap="off"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
        />
      </div>
    </div>
  );
}

/**
 * 从服务端错误里取出行号（从 1 起）：优先 details.line / details.lines，
 * 其次从 message 里找“line N”或“第 N 行”（PyYAML 的报错就是这种写法）。
 */
export function extractErrorLines(e: ApiError): number[] {
  const found = new Set<number>();
  const add = (v: unknown) => {
    const n = typeof v === "string" ? Number(v) : v;
    if (typeof n === "number" && Number.isInteger(n) && n > 0) found.add(n);
  };
  const d = e.details;
  add(d.line);
  if (Array.isArray(d.lines)) d.lines.forEach(add);
  const text = `${e.message}`;
  for (const m of text.matchAll(/line\s+(\d+)/gi)) add(m[1]);
  for (const m of text.matchAll(/第\s*(\d+)\s*行/g)) add(m[1]);
  return [...found].sort((a, b) => a - b);
}
