/**
 * 把围栏代码块与行内代码换成等长空白（换行保留），字符偏移不变。
 * 与服务端 core/wikilinks.py 同口径：`[[ck]]` 写在代码里不算引用。
 */
const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})/;
const INLINE = /(?<!`)(`+)(?!`)([\s\S]+?)(?<!`)\1(?!`)/g;

const blank = (s: string): string => s.replace(/[^\n]/g, " ");

export function maskCode(text: string): string {
  const lines = text.match(/[^\n]*\n|[^\n]+$/g) ?? [];
  let fence: string | null = null;
  const out: string[] = [];
  for (const line of lines) {
    const body = line.replace(/[\r\n]+$/, "");
    if (fence === null) {
      const m = FENCE_OPEN.exec(body);
      if (m) {
        fence = m[1]!;
        out.push(blank(line));
      } else {
        out.push(line);
      }
    } else {
      out.push(blank(line));
      const t = body.trim();
      if (t && [...t].every((c) => c === fence![0]) && t.length >= fence.length) fence = null;
    }
  }
  return out.join("").replace(INLINE, (m) => blank(m));
}
