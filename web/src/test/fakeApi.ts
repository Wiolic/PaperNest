import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { render, type RenderResult } from "@testing-library/react";
import { createElement, type ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { createQueryClient } from "../api/queries";
import { ToastProvider } from "../components/Toasts";

// ---- fetch 替身 --------------------------------------------------------------

export interface FakeResponse {
  status?: number;
  /** 响应体，按 JSON 序列化；省略则为空体（用于 204） */
  json?: unknown;
}

export interface RecordedCall {
  method: string;
  /** 实际路径，如 /api/v1/papers/smith2020 */
  path: string;
  /** 路径模板里 {x} 对应的值 */
  params: Record<string, string>;
  /** 查询参数；重复的键得到数组 */
  query: Record<string, string | string[]>;
  body: unknown;
  headers: Record<string, string>;
}

type Handler = FakeResponse | ((call: RecordedCall) => FakeResponse);

interface Route {
  method: string;
  regex: RegExp;
  names: string[];
  handler: Handler;
}

function compile(template: string): { regex: RegExp; names: string[] } {
  const names: string[] = [];
  const src = template
    .split(/(\{[^}]+\})/)
    .map((part) => {
      const m = /^\{([^}]+)\}$/.exec(part);
      if (m) {
        names.push(m[1]!);
        return "([^/]+)";
      }
      return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    })
    .join("");
  return { regex: new RegExp(`^${src}$`), names };
}

/**
 * 内存版后端：按「方法 + 路径模板」注册响应，记录所有调用。不起服务、不触网。
 *
 *   const api = new FakeApi().install();
 *   api.on("GET", "/api/v1/papers/{citekey}", { json: {...} });
 *   api.on("POST", "/api/v1/inbox", (call) => ({ status: 202, json: { job_id: "j1" } }));
 *   ...
 *   expect(api.calls("GET", "/api/v1/jobs")[0].query.status).toEqual(["running", "queued"]);
 *
 * 后注册的同一路由覆盖先注册的。没有匹配的路由 → 404 JSON 错误，并记入 `unhandled`。
 */
export class FakeApi {
  readonly log: RecordedCall[] = [];
  readonly unhandled: RecordedCall[] = [];
  /** 置 true 则 fetch 抛 TypeError（模拟断网） */
  networkDown = false;
  private routes: Route[] = [];
  private original: typeof globalThis.fetch | null = null;

  on(method: string, template: string, handler: Handler): this {
    const { regex, names } = compile(template);
    this.routes.unshift({ method: method.toUpperCase(), regex, names, handler });
    return this;
  }

  /** 某方法+路径模板对应的调用（模板用 {x} 占位，或直接给具体路径）。 */
  calls(method: string, template?: string): RecordedCall[] {
    const m = method.toUpperCase();
    if (template === undefined) return this.log.filter((c) => c.method === m);
    const { regex } = compile(template);
    return this.log.filter((c) => c.method === m && regex.test(c.path));
  }

  reset(): void {
    this.log.length = 0;
    this.unhandled.length = 0;
    this.routes = [];
    this.networkDown = false;
  }

  install(): this {
    this.original ??= globalThis.fetch;
    globalThis.fetch = this.fetchImpl as typeof globalThis.fetch;
    return this;
  }

  restore(): void {
    if (this.original) globalThis.fetch = this.original;
    this.original = null;
  }

  private fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    if (this.networkDown) throw new TypeError("Failed to fetch");
    const req = input instanceof Request ? input : new Request(input, init);
    const url = new URL(req.url);
    const query: Record<string, string | string[]> = {};
    url.searchParams.forEach((v, k) => {
      const prev = query[k];
      if (prev === undefined) query[k] = v;
      else query[k] = Array.isArray(prev) ? [...prev, v] : [prev, v];
    });
    const text = await req.clone().text();
    let body: unknown = undefined;
    if (text) {
      try {
        body = JSON.parse(text);
      } catch {
        body = text;
      }
    }
    const headers: Record<string, string> = {};
    req.headers.forEach((v, k) => {
      headers[k] = v;
    });
    const call: RecordedCall = {
      method: req.method.toUpperCase(),
      path: url.pathname,
      params: {},
      query,
      body,
      headers,
    };
    this.log.push(call);
    const route = this.routes.find((r) => r.method === call.method && r.regex.test(call.path));
    if (!route) {
      this.unhandled.push(call);
      return jsonResponse({
        status: 404,
        json: { error: { code: "not_found", message: `FakeApi 未注册：${call.method} ${call.path}`, details: {} } },
      });
    }
    const match = route.regex.exec(call.path)!;
    route.names.forEach((n, i) => {
      call.params[n] = decodeURIComponent(match[i + 1]!);
    });
    const res = typeof route.handler === "function" ? route.handler(call) : route.handler;
    return jsonResponse(res);
  };
}

function jsonResponse(res: FakeResponse): Response {
  const status = res.status ?? 200;
  const empty = res.json === undefined || status === 204;
  return new Response(empty ? null : JSON.stringify(res.json), {
    status,
    headers: empty ? {} : { "Content-Type": "application/json" },
  });
}

/** 标准错误响应体 `{"error": {code, message, details}}`。 */
export function errorResponse(
  status: number,
  code: string,
  message: string,
  details: Record<string, unknown> = {},
): FakeResponse {
  return { status, json: { error: { code, message, details } } };
}

// ---- EventSource 替身 ---------------------------------------------------------

type Listener = (ev: MessageEvent | Event) => void;

/**
 * 可手动推事件的 EventSource 替身：
 *   FakeEventSource.install();
 *   const es = FakeEventSource.last();
 *   es.emit("progress", { done: 1, total: 3, message: "…" });
 *   es.fail();   // 触发 error 事件（模拟断线）
 */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static last(): FakeEventSource {
    const es = FakeEventSource.instances.at(-1);
    if (!es) throw new Error("还没有创建过 EventSource");
    return es;
  }
  static install(): void {
    FakeEventSource.instances = [];
    (globalThis as { EventSource: unknown }).EventSource = FakeEventSource;
  }
  static reset(): void {
    FakeEventSource.instances = [];
  }

  readonly url: string;
  readyState = 0; // 0 连接中，1 已开，2 已关
  closed = false;
  private listeners = new Map<string, Set<Listener>>();

  constructor(url: string | URL) {
    this.url = String(url);
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: Listener): void {
    let set = this.listeners.get(type);
    if (!set) this.listeners.set(type, (set = new Set()));
    set.add(listener);
  }

  removeEventListener(type: string, listener: Listener): void {
    this.listeners.get(type)?.delete(listener);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  /** 查询参数，便于断言 token / after。 */
  get params(): URLSearchParams {
    return new URL(this.url, "http://localhost").searchParams;
  }

  open(): void {
    this.readyState = 1;
    this.dispatch("open", new Event("open"));
  }

  emit(type: string, data: unknown, lastEventId = ""): void {
    if (this.closed) return;
    this.readyState = 1;
    this.dispatch(type, new MessageEvent(type, { data: JSON.stringify(data), lastEventId }));
  }

  fail(): void {
    if (this.closed) return;
    this.dispatch("error", new Event("error"));
  }

  private dispatch(type: string, ev: Event): void {
    this.listeners.get(type)?.forEach((l) => l(ev));
  }
}

// ---- 渲染助手 ----------------------------------------------------------------

export interface RenderOptions {
  /** 初始路由，含查询串，默认 "/" */
  route?: string;
  queryClient?: QueryClient;
}

/** 包上 QueryClientProvider（retry 关闭）、MemoryRouter 与 ToastProvider（组件里可直接 useToast）。返回值多带 queryClient。 */
export function renderWithProviders(
  ui: ReactElement,
  options: RenderOptions = {},
): RenderResult & { queryClient: QueryClient } {
  const queryClient =
    options.queryClient ??
    (() => {
      const qc = createQueryClient();
      qc.setDefaultOptions({
        queries: { ...qc.getDefaultOptions().queries, retry: false, staleTime: 0 },
      });
      return qc;
    })();
  const tree = createElement(
    QueryClientProvider,
    { client: queryClient },
    createElement(
      MemoryRouter,
      { initialEntries: [options.route ?? "/"] },
      createElement(ToastProvider, null, ui),
    ),
  );
  return { ...render(tree), queryClient };
}
