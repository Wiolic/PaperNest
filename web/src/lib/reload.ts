/** 整页刷新；单独成模块，测试里可替换（jsdom 不实现 location.reload）。 */
export function reloadPage(): void {
  window.location.reload();
}
