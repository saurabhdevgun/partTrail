import type { ComponentChildren } from "preact";
import { createContext } from "preact";
import { useContext } from "preact/hooks";

export interface Me {
  email: string;
  full_name: string;
  role: string;
  permissions: string[];
  mfa_state: "complete" | "pending" | "setup_required";
  totp_enabled: boolean;
  tenant_slug: string;
}

export type Permission =
  | "view_inventory"
  | "view_customers"
  | "view_prices"
  | "view_costs"
  | "view_money"
  | "view_expenses"
  | "use_assistant"
  | "upload_documents"
  | "post_to_quickbooks"
  | "manage_users"
  | "manage_company"
  | "view_audit_log";

export interface Session {
  me: Me;
  can: (permission: Permission) => boolean;
  signOut: () => void;
}

const SessionContext = createContext<Session | null>(null);

export function SessionProvider(props: { session: Session; children: ComponentChildren }) {
  return <SessionContext.Provider value={props.session}>{props.children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession outside a signed-in screen");
  return session;
}

export function sessionFor(me: Me, signOut: () => void): Session {
  const granted = new Set(me.permissions);
  return { me, can: (permission) => granted.has(permission), signOut };
}
