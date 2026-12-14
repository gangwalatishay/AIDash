/** Fetch wrapper: same-origin cookies, double-submit CSRF header, typed errors. */

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

function csrfToken(): string | undefined {
  const m = document.cookie.match(/(?:^|;\s*)aidash_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : undefined;
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return "Something went wrong.";
}

function messageFrom(status: number, body: any): string {
  const d = body?.detail;
  if (typeof d === "string") {
    if (d === "Invalid request" && Array.isArray(body.errors) && body.errors.length) {
      const e = body.errors[0];
      const field = (e.loc || []).filter((x: string) => x !== "body").join(".");
      return field ? `${field}: ${e.msg}` : e.msg;
    }
    return d;
  }
  if (d && typeof d === "object" && typeof d.message === "string") return d.message;
  if (status === 401) return "Your session has expired. Please sign in again.";
  if (status === 403) return "You don't have permission to do that.";
  if (status === 404) return "Not found.";
  if (status === 429) return "Too many requests. Please wait a moment and try again.";
  if (status >= 500) return "The server had a problem. Please try again.";
  return `Request failed (${status}).`;
}

type Opts = { method?: string; body?: unknown; headers?: Record<string, string>; signal?: AbortSignal; form?: FormData };

export async function api<T = any>(path: string, opts: Opts = {}): Promise<T> {
  const method = opts.method ?? (opts.body !== undefined || opts.form ? "POST" : "GET");
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  if (method !== "GET") {
    const t = csrfToken();
    if (t) headers["X-CSRF-Token"] = t;
  }
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, { method, headers, body, credentials: "same-origin", signal: opts.signal });
  const text = await res.text();
  let data: any = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) throw new ApiError(res.status, messageFrom(res.status, data), data?.detail ?? data);
  return data as T;
}

/** Upload with progress (fetch has no upload progress events). */
export function uploadWithProgress<T = any>(path: string, form: FormData, onProgress: (pct: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path);
    xhr.withCredentials = true;
    const t = csrfToken();
    if (t) xhr.setRequestHeader("X-CSRF-Token", t);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    xhr.onload = () => {
      let data: any = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new ApiError(xhr.status, messageFrom(xhr.status, data), data?.detail));
    };
    xhr.onerror = () => reject(new ApiError(0, "Network error — check your connection and try again.", null));
    xhr.send(form);
  });
}

export const qs = (params: Record<string, string | number | boolean | undefined | null>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : "";
};
