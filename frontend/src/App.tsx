import { useEffect, useState } from "preact/hooks";
import { checkHealth, type ServerStatus } from "./api";

const STATUS_TEXT: Record<ServerStatus, string> = {
  checking: "Checking connection…",
  online: "Connected",
  offline: "Can't reach the server",
};

const STATUS_COLOR: Record<ServerStatus, string> = {
  checking: "bg-gray-400",
  online: "bg-green-600",
  offline: "bg-red-600",
};

export function App({ fetcher }: { fetcher?: typeof fetch }) {
  const [status, setStatus] = useState<ServerStatus>("checking");

  useEffect(() => {
    let active = true;
    checkHealth(fetcher).then((s) => active && setStatus(s));
    return () => {
      active = false;
    };
  }, [fetcher]);

  return (
    <div class="min-h-screen flex flex-col">
      <header class="bg-[#1e3a5f] text-white px-4 py-3 flex items-center justify-between">
        <h1 class="text-xl font-bold">PartTrail</h1>
        <p class="flex items-center gap-2 text-sm" role="status" aria-live="polite">
          <span class={`inline-block w-3 h-3 rounded-full ${STATUS_COLOR[status]}`} aria-hidden="true" />
          {STATUS_TEXT[status]}
        </p>
      </header>
      <main class="flex-1 p-4 max-w-3xl w-full mx-auto">
        <h2 class="text-2xl font-semibold mb-2">Welcome</h2>
        <p>Search parts, check the prices you gave each customer, and see today's money in and out.</p>
      </main>
    </div>
  );
}
