/** Signing in: password, then the 6-digit code from an authenticator app, or setting one up. */
import { useEffect, useState } from "preact/hooks";
import { Button, Field, INPUT, Notice } from "../components/ui";
import { useOnce } from "../lib/once";
import { ApiError, api } from "../lib/api";

type Step = "password" | "code" | "setup";

interface LoginOut {
  status: "ok" | "mfa_required" | "mfa_setup_required";
}

interface SetupOut {
  secret: string;
  otpauth_uri: string;
}

const NEXT_STEP: Record<LoginOut["status"], Step | "done"> = {
  ok: "done",
  mfa_required: "code",
  mfa_setup_required: "setup",
};

function value(event: Event): string {
  return (event.target as HTMLInputElement).value;
}

export function SignIn(props: { startAt?: Step; onSignedIn: () => void }) {
  const [step, setStep] = useState<Step>(props.startAt ?? "password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [setup, setSetup] = useState<SetupOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const attempt = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  };
  // What the person presses runs once at a time. Steps the page takes itself (fetching the
  // setup key when it reaches that step) run on their own: they start while a press is
  // still finishing, and must not be skipped.
  const once = useOnce();
  const run = (work: () => Promise<void>) => once(() => attempt(work));

  async function moveOn(result: LoginOut) {
    const next = NEXT_STEP[result.status];
    if (next === "done") {
      props.onSignedIn();
      return;
    }
    setCode("");
    setStep(next);
  }

  // Whichever way someone arrives at setup (after the password, or straight after joining from
  // an invitation), get them a key to add to their authenticator app.
  useEffect(() => {
    if (step !== "setup" || setup) return;
    void attempt(async () => {
      setSetup(await api<SetupOut>("/api/auth/2fa/setup", { method: "POST" }));
    });
  }, [step]);

  const submitPassword = (event: Event) => {
    event.preventDefault();
    void run(async () => {
      const result = await api<LoginOut>("/api/auth/login", {
        method: "POST",
        body: { email: email.trim(), password },
        expectSignedOut: true,
      });
      setPassword("");
      await moveOn(result);
    });
  };

  const submitCode = (event: Event) => {
    event.preventDefault();
    const path = step === "setup" ? "/api/auth/2fa/enable" : "/api/auth/login/verify";
    void run(async () => {
      await moveOn(
        await api<LoginOut>(path, { method: "POST", body: { code: code.replace(/\s/g, "") } }),
      );
    });
  };

  return (
    <main class="min-h-screen grid place-items-center p-4 bg-canvas">
      <div class="w-full max-w-md">
        <p class="font-display text-3xl font-bold text-center mb-6">PartTrail</p>
        <div class="bg-white border border-line rounded-2xl p-6 sm:p-8 flex flex-col gap-5">
          {step === "password" && (
            <form class="flex flex-col gap-5" onSubmit={submitPassword}>
              <h1 class="font-display text-2xl font-bold">Sign in</h1>
              <Field id="email" label="Email">
                <input
                  id="email"
                  type="email"
                  autocomplete="username"
                  required
                  class={INPUT}
                  value={email}
                  onInput={(e) => setEmail(value(e))}
                />
              </Field>
              <Field id="password" label="Password">
                <input
                  id="password"
                  type="password"
                  autocomplete="current-password"
                  required
                  class={INPUT}
                  value={password}
                  onInput={(e) => setPassword(value(e))}
                />
              </Field>
              {error && <Notice>{error}</Notice>}
              <Button type="submit" busy={busy}>
                {busy ? "Signing in…" : "Sign in"}
              </Button>
            </form>
          )}

          {step !== "password" && (
            <form class="flex flex-col gap-5" onSubmit={submitCode}>
              <h1 class="font-display text-2xl font-bold">
                {step === "setup" ? "Set up 2-step sign-in" : "Enter your code"}
              </h1>
              {step === "setup" ? (
                <div class="flex flex-col gap-3 text-[15px]">
                  <p>
                    Your role needs a second step when signing in. Add PartTrail to an authenticator
                    app (Google Authenticator, Microsoft Authenticator or 1Password), then type the
                    6-digit code it shows.
                  </p>
                  {setup ? (
                    <>
                      <a class="text-accent font-semibold underline" href={setup.otpauth_uri}>
                        Open in my authenticator app
                      </a>
                      <p>
                        Or type this key into the app:{" "}
                        <code class="break-all font-mono bg-canvas px-1.5 py-0.5 rounded">
                          {setup.secret}
                        </code>
                      </p>
                    </>
                  ) : (
                    !error && <p class="text-muted">Preparing your key…</p>
                  )}
                </div>
              ) : (
                <p class="text-[15px]">Open your authenticator app and type the 6-digit code.</p>
              )}
              <Field id="code" label="6-digit code">
                <input
                  id="code"
                  inputMode="numeric"
                  autocomplete="one-time-code"
                  pattern="[0-9 ]*"
                  maxLength={12}
                  required
                  class={`${INPUT} tracking-[0.3em] text-lg`}
                  value={code}
                  onInput={(e) => setCode(value(e))}
                />
              </Field>
              {error && <Notice>{error}</Notice>}
              <Button type="submit" busy={busy}>
                {busy ? "Checking…" : "Continue"}
              </Button>
            </form>
          )}
        </div>
        <p class="mt-4 text-center text-sm text-muted">
          <a href="/privacy.html" class="text-muted underline underline-offset-2">
            Privacy
          </a>
          {" · "}
          <a href="/terms.html" class="text-muted underline underline-offset-2">
            Terms
          </a>
        </p>
      </div>
    </main>
  );
}
