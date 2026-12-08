import type { ComponentProps } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CitekeyLink } from "./CitekeyLink";

/** `[[citekey]]` 的匹配：与服务端 topics.check 一致，取方括号内去空白的整串。 */
const WIKILINK = /\[\[([^\[\]\n]+?)\]\]/g;
const CITE_HREF = "#pn-cite=";

/** 把 `[[ck]]` 换成指向内部锚点的 Markdown 链接，再由 `a` 渲染器变成 CitekeyLink。 */
export function linkifyCitekeys(text: string): string {
  return text.replace(WIKILINK, (_m, ck: string) => {
    const key = ck.trim();
    return `[${key}](${CITE_HREF}${encodeURIComponent(key)})`;
  });
}

interface Props {
  text: string;
  /** 为 true 时 `[[citekey]]` 渲染为可点开阅读窗格的链接（综述预览用）。 */
  citekeyLinks?: boolean;
  className?: string;
}

/**
 * 笔记/综述的 Markdown 渲染。不启用原始 HTML（不加解析原始 HTML 的插件）；
 * 外部链接一律新标签页打开（规格 09 第 2.1 节）。
 */
export function MarkdownView({ text, citekeyLinks = false, className }: Props) {
  const source = citekeyLinks ? linkifyCitekeys(text) : text;
  const components: ComponentProps<typeof ReactMarkdown>["components"] = {
    a: ({ href, children }) => {
      if (href?.startsWith(CITE_HREF)) {
        return <CitekeyLink citekey={decodeURIComponent(href.slice(CITE_HREF.length))} />;
      }
      return (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {children}
        </a>
      );
    },
  };
  return (
    <div className={className ? `markdown ${className}` : "markdown"}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {source}
      </ReactMarkdown>
    </div>
  );
}
