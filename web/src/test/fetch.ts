import { vi } from "vitest";

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function apiError(status: number, code: string, message: string, details = {}): Response {
  return json({ error: { code, message, details, request_id: "req" } }, status);
}

/** Route fetch calls by "METHOD /path" (path without /api/v1 and query). Unrouted calls fail
 * the test loudly. Returns the recorded calls. */
export function mockApi(routes: Record<string, Handler | unknown>) {
  const calls: { method: string; path: string; init: RequestInit }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init = {}) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const path = url.replace(/^\/api\/v1/, "").split("?")[0] ?? "";
    const method = (init.method ?? "GET").toUpperCase();
    calls.push({ method, path, init });
    const route = routes[`${method} ${path}`];
    if (route === undefined) throw new Error(`Unexpected request ${method} ${path}`);
    return typeof route === "function" ? (route as Handler)(url, init) : json(route);
  });
  return calls;
}
