/** Signing in: password, then the 6-digit code from an authenticator app (or a recovery code
 * when the phone is gone), or setting one up and saving the recovery codes that come with it. */
import { useEffect, useState } from "preact/hooks";
import { QrCode } from "../components/QrCode";
import { Button, Field, INPUT, Notice } from "../components/ui";
import { useOnce } from "../lib/once";
import { ApiError, api } from "../lib/api";

type Step = "password" | "code" | "setup" | "codes";

interface LoginOut {
  status: "ok" | "mfa_required" | "mfa_setup_required";
  recovery_codes?: string[] | null;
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

/** "ABCDEFGH…" → "ABCD EFGH …": easier to read and type. Authenticator apps ignore the spaces. */
export function groupKey(secret: string): string {
  return secret.replace(/\s/g, "").replace(/(.{4})(?=.)/g, "$1 ");
}

export function SignIn(props: { startAt?: Step; onSignedIn: () => void }) {
  const [step, setStep] = useState<Step>(props.startAt ?? "password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [setup, setSetup] = useState<SetupOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [recovering, setRecovering] = useState(false);
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [saved, setSaved] = useState(false);

  // Copies the key without spaces (the form every authenticator app accepts), or the codes.
  const copyText = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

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
    setRecovering(false);
    setCopied(false);
    if (result.recovery_codes?.length) {
      // 2-step sign-in just went on: these are shown once, so they're saved before going in.
      setRecoveryCodes(result.recovery_codes);
      setStep("codes");
      return;
    }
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
    // A recovery code keeps its dashes; the server ignores spaces and dashes in both kinds.
    const typed = recovering ? code.trim() : code.replace(/\s/g, "");
    void run(async () => {
      await moveOn(await api<LoginOut>(path, { method: "POST", body: { code: typed } }));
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

          {step === "codes" && (
            <div class="flex flex-col gap-5">
              <h1 class="font-display text-2xl font-bold">Save your recovery codes</h1>
              <p class="text-[15px]">
                If you lose your phone, sign in with one of these instead of the 6-digit code. Keep them
                somewhere safe that isn't your phone, like a password manager or a printed page. They
                won't be shown again.
              </p>
              <ul aria-label="Recovery codes" class="grid grid-cols-2 gap-x-4 gap-y-1 font-mono text-[15px] bg-canvas rounded-lg px-4 py-3 select-all">
                {recoveryCodes.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
              <div>
                <Button kind="secondary" onClick={() => void copyText(recoveryCodes.join("\n"))}>
                  {copied ? "Copied" : "Copy codes"}
                </Button>
              </div>
              <label class="flex items-center gap-3 text-[15px]">
                <input
                  type="checkbox"
                  class="size-5"
                  checked={saved}
                  onChange={(e) => setSaved((e.target as HTMLInputElement).checked)}
                />
                I've saved my recovery codes
              </label>
              <Button disabled={!saved} onClick={() => props.onSignedIn()}>
                Continue
              </Button>
            </div>
          )}

          {(step === "code" || step === "setup") && (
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
                      <div class="flex flex-col items-center gap-2 py-1">
                        <QrCode value={setup.otpauth_uri} label="QR code to add PartTrail to your authenticator app" />
                        <p class="text-sm text-muted">Scan this with your phone's authenticator app.</p>
                      </div>
                      <p>
                        On this phone?{" "}
                        <a class="text-accent font-semibold underline" href={setup.otpauth_uri}>
                          Open in my authenticator app
                        </a>
                      </p>
                      <div class="flex flex-col gap-2">
                        <p>Can't scan? Enter this key in the app instead:</p>
                        <div class="flex items-center gap-2">
                          <code
                            class="flex-1 font-mono text-[15px] tracking-wide bg-canvas px-3 py-2 rounded-lg select-all"
                            aria-label="Setup key"
                          >
                            {groupKey(setup.secret)}
                          </code>
                          <Button kind="secondary" onClick={() => void copyText(setup.secret)}>
                            {copied ? "Copied" : "Copy"}
                          </Button>
                        </div>
                      </div>
                    </>
                  ) : (
                    !error && <p class="text-muted">Preparing your key…</p>
                  )}
                </div>
              ) : recovering ? (
                <p class="text-[15px]">
                  Type one of the recovery codes you saved when you set up 2-step sign-in. Each works once;
                  then you'll add PartTrail to the authenticator app on your new phone.
                </p>
              ) : (
                <p class="text-[15px]">Open your authenticator app and type the 6-digit code.</p>
              )}
              {recovering ? (
                <Field id="code" label="Recovery code">
                  <input
                    key="recovery"
                    id="code"
                    autocomplete="off"
                    autocapitalize="none"
                    spellcheck={false}
                    maxLength={20}
                    required
                    class={`${INPUT} font-mono text-lg`}
                    value={code}
                    onInput={(e) => setCode(value(e))}
                  />
                </Field>
              ) : (
                <Field id="code" label="6-digit code">
                  <input
                    key="app"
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
              )}
              {error && <Notice>{error}</Notice>}
              <Button type="submit" busy={busy}>
                {busy ? "Checking…" : "Continue"}
              </Button>
              {step === "code" && (
                <Button
                  kind="quiet"
                  onClick={() => {
                    setRecovering(!recovering);
                    setCode("");
                    setError(null);
                  }}
                >
                  {recovering ? "Use the code from my app instead" : "Lost your phone? Use a recovery code"}
                </Button>
              )}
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
