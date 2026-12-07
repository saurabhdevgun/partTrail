/** Who is signed in decides what is shown: sign-in, joining from an invitation, or the app. */
import { useCallback, useEffect, useMemo, useState } from "preact/hooks";
import { ApiError, api, onSignedOut } from "./lib/api";
import { type Me, SessionProvider, sessionFor } from "./lib/auth";
import { match, navigate, useLocation } from "./lib/router";
import { AcceptInvite } from "./screens/AcceptInvite";
import { Ask } from "./screens/Ask";
import { Customer } from "./screens/Customer";
import { Customers } from "./screens/Customers";
import { Documents } from "./screens/Documents";
import { Home } from "./screens/Home";
import { Part } from "./screens/Part";
import { Parts } from "./screens/Parts";
import { Review } from "./screens/Review";
import { NotFound } from "./screens/Placeholders";
import { Settings } from "./screens/Settings";
import { SignIn } from "./screens/SignIn";

type State =
  | { kind: "loading" }
  | { kind: "offline"; message: string }
  | { kind: "signed_out" }
  | { kind: "needs_code"; step: "code" | "setup" }
  | { kind: "signed_in"; me: Me };

function Screen() {
  const location = useLocation();
  const path = location.path.replace(/\/+$/, "") || "/";
  if (path === "/") return <Home />;
  if (path === "/customers") return <Customers />;
  const customer = match("/customers/:id", path);
  if (customer) return <Customer key={customer.id} id={customer.id} />;
  if (path === "/parts") return <Parts />;
  const part = match("/parts/:id", path);
  if (part) return <Part key={part.id} id={part.id} />;
  if (path === "/ask") return <Ask />;
  if (path === "/documents") return <Documents />;
  const document = match("/documents/:id", path);
  if (document) return <Review key={document.id} id={document.id} />;
  if (path === "/settings" || path === "/settings/quickbooks") return <Settings />;
  return <NotFound />;
}

export function App() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const location = useLocation();

  const load = useCallback(async () => {
    try {
      const me = await api<Me>("/api/auth/me", { expectSignedOut: true });
      if (me.mfa_state === "complete") setState({ kind: "signed_in", me });
      else setState({ kind: "needs_code", step: me.mfa_state === "setup_required" ? "setup" : "code" });
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) setState({ kind: "signed_out" });
      else
        setState({
          kind: "offline",
          message: reason instanceof ApiError ? reason.message : "Can't reach PartTrail.",
        });
    }
  }, []);

  useEffect(() => {
    onSignedOut(() => setState({ kind: "signed_out" }));
    if (location.path !== "/accept-invite") void load();
  }, []);

  const signOut = useCallback(() => {
    void api("/api/auth/logout", { method: "POST" })
      .catch(() => undefined)
      .finally(() => {
        setState({ kind: "signed_out" });
        navigate("/", { replace: true });
      });
  }, []);

  const session = useMemo(
    () => (state.kind === "signed_in" ? sessionFor(state.me, signOut) : null),
    [state, signOut],
  );

  if (location.path === "/accept-invite" && state.kind !== "signed_in" && state.kind !== "needs_code") {
    return <AcceptInvite onJoined={() => void load()} />;
  }
  switch (state.kind) {
    case "loading":
      return (
        <p role="status" class="min-h-screen grid place-items-center text-muted">
          Loading PartTrail…
        </p>
      );
    case "offline":
      return (
        <main class="min-h-screen grid place-items-center p-6 text-center">
          <div>
            <h1 class="font-display text-2xl font-bold mb-2">PartTrail</h1>
            <p role="alert" class="mb-4">{state.message}</p>
            <button type="button" class="text-accent font-semibold" onClick={() => void load()}>
              Try again
            </button>
          </div>
        </main>
      );
    case "signed_out":
      return <SignIn onSignedIn={() => void load()} />;
    case "needs_code":
      return <SignIn key={state.step} startAt={state.step} onSignedIn={() => void load()} />;
    case "signed_in":
      return (
        <SessionProvider session={session!}>
          <Screen />
        </SessionProvider>
      );
  }
}
