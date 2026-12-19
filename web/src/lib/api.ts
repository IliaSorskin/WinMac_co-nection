// HTTP-обёртки: cookie сессии отправляется браузером, CSRF-токен — заголовком.
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

let csrf = "";
export function setCsrf(token: string) {
  csrf = token || "";
}

export async function api<T = any>(method: string, path: string, body?: unknown, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as any) };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  let payload: BodyInit | undefined = init.body as any;
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(path, { ...init, method, headers, body: payload, credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new ApiError(0, "network", "Нет связи с сервисом. Проверьте сеть и адрес");
  }
  const ctype = res.headers.get("content-type") || "";
  const data = ctype.startsWith("application/json") ? await res.json() : await res.blob();
  if (!res.ok) {
    const e = (data as any)?.error || {};
    throw new ApiError(res.status, e.code || "http_" + res.status, e.message || `Ошибка ${res.status}`);
  }
  return data as T;
}

export function newRequestId(): string {
  return crypto.randomUUID();
}

export async function sha256Hex(buf: ArrayBuffer): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(d)).map((b) => b.toString(16).padStart(2, "0")).join("");
}
