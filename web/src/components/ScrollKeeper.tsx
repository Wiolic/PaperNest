import { useEffect, useRef } from "react";
import { useLocation, useNavigationType } from "react-router-dom";

/** 各历史条目（location.key）离开时的滚动位置；只在内存里，刷新页面即丢（够用）。 */
const positions = new Map<string, number>();

/**
 * 主区滚动位置的保持与恢复（规格 09 第 6.2 节"保持位置"）。
 * 滚动容器是 `.main` 而不是 window，React Router 自带的 ScrollRestoration 管不到，所以自己做：
 * - 同一页面内只改查询参数（开关阅读窗格、翻筛选）：不动滚动位置；
 * - 换了页面：前进/后退（POP）恢复该历史条目的位置，其余回到顶部。
 * 以 location.key 为键。位置在渲染阶段（旧页面的 DOM 还没被换掉时）读取，
 * 避免内容替换后浏览器把 scrollTop 夹到 0 再被误记。
 */
export function ScrollKeeper() {
  const location = useLocation();
  const navType = useNavigationType();
  const seen = useRef({ key: location.key, pathname: location.pathname });

  if (seen.current.key !== location.key) {
    const el = document.querySelector<HTMLElement>(".main");
    if (el) positions.set(seen.current.key, el.scrollTop);
  }

  useEffect(() => {
    const last = seen.current;
    seen.current = { key: location.key, pathname: location.pathname };
    if (last.key === location.key) return;
    const el = document.querySelector<HTMLElement>(".main");
    if (!el) return;
    if (last.pathname === location.pathname) {
      // 同页 replace：位置带到新 key 上，之后离开再回来仍能恢复
      const carried = positions.get(last.key);
      if (carried !== undefined) positions.set(location.key, carried);
      return;
    }
    el.scrollTop = navType === "POP" ? (positions.get(location.key) ?? 0) : 0;
  }, [location.key, location.pathname, navType]);

  return null;
}
