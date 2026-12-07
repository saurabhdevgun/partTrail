/** Joining a company from an invitation link (…/accept-invite#token=…). */
import { useState } from "preact/hooks";
import { Button, Field, INPUT, Notice } from "../components/ui";
import { useOnce } from "../lib/once";
import { ApiError, api } from "../lib/api";

interface AcceptOut {
  status: "ok";
  must_set_up_2fa: boolean;
}

export function inviteToken(hash: string = window.location.hash): string | null {
  const token = new URLSearchParams(hash.replace(/^#/, "")).get("token");
  return token && token.length >= 20 ? token : null;
}

export function AcceptInvite(props: { onJoined: () => void }) {
  const token = inviteToken();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const once = useOnce();
  const submit = (event: Event) => {
    event.preventDefault();
    if (!token) return;
    void once(join);
  };

  const join = async () => {
    setBusy(true);
    setError(null);
    try {
      await api<AcceptOut>("/api/auth/accept-invite", {
        method: "POST",
        body: { token, full_name: name.trim(), password },
        expectSignedOut: true,
      });
      // The token is single-use; drop it from the address bar and history.
      window.history.replaceState(null, "", "/");
      props.onJoined();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main class="min-h-screen grid place-items-center p-4 bg-canvas">
      <div class="w-full max-w-md bg-white border border-line rounded-2xl p-6 sm:p-8">
        <h1 class="font-display text-2xl font-bold mb-5">Join your team on PartTrail</h1>
        {!token ? (
          <Notice>This invitation link is incomplete. Ask for a new one.</Notice>
        ) : (
          <form class="flex flex-col gap-5" onSubmit={submit}>
            <Field id="name" label="Your name">
              <input
                id="name"
                autocomplete="name"
                required
                class={INPUT}
                value={name}
                onInput={(e) => setName((e.target as HTMLInputElement).value)}
              />
            </Field>
            <Field
              id="new-password"
              label="Choose a password"
              hint="At least 12 characters. A short sentence is easy to remember."
            >
              <input
                id="new-password"
                type="password"
                autocomplete="new-password"
                required
                minLength={12}
                class={INPUT}
                value={password}
                onInput={(e) => setPassword((e.target as HTMLInputElement).value)}
              />
            </Field>
            {error && <Notice>{error}</Notice>}
            <Button type="submit" busy={busy}>
              {busy ? "Joining…" : "Join"}
            </Button>
          </form>
        )}
      </div>
    </main>
  );
}
