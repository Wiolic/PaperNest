/** 显示用的页面地址：去掉查询串与片段（规格 8.4：不显示出版商页面的查询串）。 */
export function stripQuery(url: string | null | undefined): string {
  if (!url) return "";
  const cut = url.search(/[?#]/);
  return cut === -1 ? url : url.slice(0, cut);
}
