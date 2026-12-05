export type ServerStatus = "checking" | "online" | "offline";

/** Ask the backend whether it is up. Never throws: a network error means "offline". */
export async function checkHealth(fetcher: typeof fetch = fetch): Promise<ServerStatus> {
  try {
    const res = await fetcher("/api/health", { headers: { Accept: "application/json" } });
    if (!res.ok) return "offline";
    const body = (await res.json()) as { status?: unknown };
    return body.status === "ok" ? "online" : "offline";
  } catch {
    return "offline";
  }
}
