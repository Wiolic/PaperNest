/** 只读 JSON 折叠块（原生 details，文本经 React 转义，不用 innerHTML）。 */
export function JsonFold({ title, value, open }: { title: string; value: unknown; open?: boolean }) {
  return (
    <details open={open}>
      <summary>{title}</summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  );
}
