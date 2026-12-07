/** Talking to the PartTrail server.
 *
 * - Always same-origin: the browser sends the session cookie itself.
 * - Changes (anything but GET) carry the CSRF token, read from its cookie.
 * - Errors become ApiError with a message that can be shown to the person as is.
 * - A 401 means the session ended: the app is told so it can show the sign-in screen.
 */

export class ApiError extends Error {
  readonly status: number;
  /** The whole answer, for screens that show more than the message (like a list of problems). */
  readonly body: unknown;

  constructor(status: number, message: string, body: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

type Handler = () => void;
let signedOut: Handler = () => {};

/** Called when any request finds the session has ended. */
export function onSignedOut(handler: Handler): void {
  signedOut = handler;
}

const CSRF_COOKIES = ["__Host-pt_csrf", "pt_csrf"];

export function csrfToken(cookies: string = document.cookie): string | null {
  for (const part of cookies.split(";")) {
    const index = part.indexOf("=");
    if (index < 0) continue;
    const name = part.slice(0, index).trim();
    if (CSRF_COOKIES.includes(name)) return decodeURIComponent(part.slice(index + 1).trim());
  }
  return null;
}

export type Params = Record<string, string | number | boolean | null | undefined>;

/** "?a=1&b=x" from the values that are set; "" when none are. */
export function query(params: Params): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "" || value === false) continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  /** For the sign-in screen: a 401 there is a wrong password, not an ended session. */
  expectSignedOut?: boolean;
}

function messageFrom(data: unknown, status: number): string {
  if (data && typeof data === "object" && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return "Please check what you typed.";
  }
  if (status === 403) return "Your role can't see this.";
  if (status === 404) return "That isn't here any more.";
  return `Something went wrong (${status}). Please try again.`;
}

export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, signal, expectSignedOut = false } = options;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    const token = csrfToken();
    if (token) headers["X-CSRF-Token"] = token;
  }
  let response: Response;
  try {
    response = await globalThis.fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "Can't reach PartTrail. Check your internet connection.");
  }
  if (response.status === 204) return undefined as T;
  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (response.status === 401 && !expectSignedOut) {
    signedOut();
    throw new ApiError(401, "Please sign in again.");
  }
  if (!response.ok) throw new ApiError(response.status, messageFrom(data, response.status), data);
  return data as T;
}

/** Send a file as the request body, its name in X-File-Name. */
export async function uploadFile<T>(path: string, file: File): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
    "Content-Type": file.type || "application/octet-stream",
    "X-File-Name": encodeURIComponent(file.name),
  };
  const token = csrfToken();
  if (token) headers["X-CSRF-Token"] = token;
  let response: Response;
  try {
    response = await globalThis.fetch(path, {
      method: "POST",
      headers,
      body: file,
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, "Can't reach PartTrail. Check your internet connection.");
  }
  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (response.status === 401) {
    signedOut();
    throw new ApiError(401, "Please sign in again.");
  }
  if (!response.ok) throw new ApiError(response.status, messageFrom(data, response.status), data);
  return data as T;
}

/** A file from the server, for showing a picture or saving it. */
export async function fetchBlob(path: string): Promise<Blob> {
  const response = await globalThis.fetch(path, { credentials: "same-origin" });
  if (!response.ok) throw new ApiError(response.status, messageFrom(null, response.status));
  return response.blob();
}
