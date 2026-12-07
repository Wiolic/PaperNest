// @ts-check
// 注入到落地页里的函数。它在页面上下文执行，必须自包含；只返回 HTML 文本（前 2 MB）与地址，
// 不读表单、输入框、存储或 cookie（static.test.js 比对本函数的源码）。

/**
 * @returns {{html: string, url: string}}
 */
export function snapshotPage() {
  return {
    html: document.documentElement.outerHTML.slice(0, 2 * 1024 * 1024),
    url: location.href,
  };
}
