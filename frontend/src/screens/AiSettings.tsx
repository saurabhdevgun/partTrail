/** The AI assistant's settings: off until the owner turns it on and agrees how data is used. */
import { useEffect, useState } from "preact/hooks";
import { Button, Card, Field, INPUT, Loading, Notice, Pill } from "../components/ui";
import { useOnce } from "../lib/once";
import { ApiError, api } from "../lib/api";
import { useSession } from "../lib/auth";
import { useApi } from "../lib/hooks";

type Provider = "anthropic" | "openai" | "google" | "xai";
type KeySource = "platform" | "own";

interface ProviderInfo {
  id: Provider;
  name: string;
  platform_key: boolean;
  models: { id: string; label: string; input_per_million: string; output_per_million: string }[];
}

export interface AiSettingsData {
  enabled: boolean;
  provider: Provider;
  model: string;
  key_source: KeySource;
  own_key_provider: Provider | null;
  own_key_hint: string | null;
  monthly_limit_usd: string | null;
  consented_at: string | null;
  usage_this_month: { calls: number; cost_usd: string; platform_cost_usd: string } | null;
}

const usd = new Intl.NumberFormat("en-CA", { style: "currency", currency: "USD", currencyDisplay: "narrowSymbol" });

export function dollars(value: string | null | undefined): string {
  return value === null || value === undefined ? "—" : `US${usd.format(Number(value))}`;
}

function Summary({ settings, providers }: { settings: AiSettingsData; providers: ProviderInfo[] }) {
  const provider = providers.find((p) => p.id === settings.provider);
  const model = provider?.models.find((m) => m.id === settings.model);
  return (
    <p class="text-[15px]">
      {settings.enabled ? "On" : "Off"} · {model?.label ?? settings.model} from {provider?.name ?? settings.provider} ·{" "}
      {settings.key_source === "own" ? "your company's key" : "PartTrail's key"}
    </p>
  );
}

export function AiSettings() {
  const { can } = useSession();
  const owner = can("manage_company");
  const settings = useApi<AiSettingsData>("/api/ai/settings");
  const catalogue = useApi<ProviderInfo[]>("/api/ai/models");
  const [form, setForm] = useState<AiSettingsData | null>(null);
  const [ownKey, setOwnKey] = useState("");
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState<"save" | "test" | null>(null);
  const once = useOnce();
  const [message, setMessage] = useState<{ tone: "danger" | "accent"; text: string } | null>(null);

  useEffect(() => {
    if (settings.data) setForm(settings.data);
  }, [settings.data]);

  const providers = catalogue.data ?? [];
  const error = settings.error ?? catalogue.error;
  if (error) {
    return (
      <Card class="p-5" label="AI assistant">
        <h2 class="text-[17px] font-semibold mb-3">AI assistant</h2>
        <Notice>{error.message}</Notice>
      </Card>
    );
  }
  if (!settings.data || !form || !catalogue.data) {
    return (
      <Card class="p-5" label="AI assistant">
        <Loading />
      </Card>
    );
  }

  const current = settings.data;
  const provider = providers.find((p) => p.id === form.provider) ?? providers[0];
  const hasOwnKey = form.own_key_provider === form.provider && form.own_key_hint !== null;
  const needsConsent = form.enabled && current.consented_at === null;
  const change = (changes: Partial<AiSettingsData>) => {
    setMessage(null);
    setForm({ ...form, ...changes });
  };

  const run = (work: () => Promise<string>, name: "save" | "test") =>
    once(async () => {
      setBusy(name);
      setMessage(null);
      try {
        setMessage({ tone: "accent", text: await work() });
      } catch (reason) {
        setMessage({ tone: "danger", text: reason instanceof ApiError ? reason.message : "Something went wrong." });
      } finally {
        setBusy(null);
      }
    });

  const save = (event: Event) => {
    event.preventDefault();
    void run(async () => {
      await api("/api/ai/settings", {
        method: "PUT",
        body: {
          enabled: form.enabled,
          provider: form.provider,
          model: form.model,
          key_source: form.key_source,
          own_key: form.key_source === "own" && ownKey.trim() ? ownKey.trim() : null,
          monthly_limit_usd: Number(form.monthly_limit_usd ?? 25).toFixed(2),
          accept_terms: agree,
        },
      });
      setOwnKey("");
      setAgree(false);
      settings.reload();
      return "Saved.";
    }, "save");
  };

  const test = () =>
    run(async () => {
      const result = await api<{ model: string; duration_ms: number }>("/api/ai/test", { method: "POST" });
      return `Working: ${result.model} answered in ${(result.duration_ms / 1000).toFixed(1)} s.`;
    }, "test");

  return (
    <Card class="p-5 flex flex-col gap-4" label="AI assistant">
      <div class="flex items-center justify-between gap-3">
        <h2 class="text-[17px] font-semibold">AI assistant</h2>
        <Pill tone={current.enabled ? "ok" : "neutral"}>{current.enabled ? "On" : "Off"}</Pill>
      </div>
      <Summary settings={current} providers={providers} />
      {current.usage_this_month && (
        <p class="text-sm text-muted">
          This month: {current.usage_this_month.calls} call{current.usage_this_month.calls === 1 ? "" : "s"} ·{" "}
          {dollars(current.usage_this_month.cost_usd)}
          {current.monthly_limit_usd !== null &&
            current.key_source === "platform" &&
            ` of ${dollars(current.monthly_limit_usd)} limit`}
        </p>
      )}

      {owner && (
        <form class="flex flex-col gap-4 border-t border-line pt-4" onSubmit={save}>
          <label class="flex items-center gap-3 text-[15px] font-medium">
            <input
              type="checkbox"
              class="w-5 h-5"
              checked={form.enabled}
              onChange={(e) => change({ enabled: (e.target as HTMLInputElement).checked })}
            />
            Turn on the AI assistant
          </label>

          <div class="grid gap-4 sm:grid-cols-2">
            <Field id="ai-provider" label="Provider">
              <select
                id="ai-provider"
                class={INPUT}
                value={form.provider}
                onChange={(e) => {
                  const next = providers.find((p) => p.id === (e.target as HTMLSelectElement).value) ?? provider;
                  change({
                    provider: next.id,
                    model: next.models[0].id,
                    key_source: next.platform_key ? form.key_source : "own",
                  });
                }}
              >
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field id="ai-model" label="Model">
              <select
                id="ai-model"
                class={INPUT}
                value={form.model}
                onChange={(e) => change({ model: (e.target as HTMLSelectElement).value })}
              >
                {provider.models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label} (US${m.input_per_million} in / US${m.output_per_million} out per million tokens)
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <fieldset class="flex flex-col gap-2">
            <legend class="text-sm font-medium text-[#374151] mb-1">Who pays the AI provider</legend>
            <label class={`flex items-center gap-3 ${provider.platform_key ? "" : "opacity-60"}`}>
              <input
                type="radio"
                name="key-source"
                checked={form.key_source === "platform"}
                disabled={!provider.platform_key}
                onChange={() => change({ key_source: "platform" })}
              />
              PartTrail's key{provider.platform_key ? " (included, with a monthly limit)" : " (not offered for this provider)"}
            </label>
            <label class="flex items-center gap-3">
              <input
                type="radio"
                name="key-source"
                checked={form.key_source === "own"}
                onChange={() => change({ key_source: "own" })}
              />
              Our own {provider.name} key (billed to you by {provider.name})
            </label>
          </fieldset>

          {form.key_source === "own" && (
            <Field
              id="ai-key"
              label={`Your ${provider.name} API key`}
              hint={
                hasOwnKey
                  ? `A key ending in ${form.own_key_hint} is saved. Type a new one only to replace it.`
                  : "Stored encrypted. PartTrail never shows it again."
              }
            >
              <input
                id="ai-key"
                type="password"
                autocomplete="off"
                class={INPUT}
                value={ownKey}
                placeholder={hasOwnKey ? `•••• ${form.own_key_hint}` : ""}
                onInput={(e) => setOwnKey((e.target as HTMLInputElement).value)}
              />
            </Field>
          )}

          {form.key_source === "platform" && (
            <Field id="ai-limit" label="Monthly spending limit (US dollars)" hint="AI stops for the month when it is reached.">
              <input
                id="ai-limit"
                type="number"
                min="0"
                max="10000"
                step="1"
                class={INPUT}
                value={form.monthly_limit_usd ?? "25"}
                onInput={(e) => change({ monthly_limit_usd: (e.target as HTMLInputElement).value })}
              />
            </Field>
          )}

          {needsConsent && (
            <label class="flex items-start gap-3 rounded-xl bg-warn-soft p-4 text-[15px] text-[#78350f]">
              <input
                type="checkbox"
                class="w-5 h-5 mt-0.5 shrink-0"
                checked={agree}
                onChange={(e) => setAgree((e.target as HTMLInputElement).checked)}
              />
              <span>
                I agree that questions, receipts and the figures needed to answer them are sent to {provider.name}.
                Customer and vendor names, emails and phone numbers are replaced with placeholders first, card numbers
                are removed, and {provider.name}'s business terms don't allow training on this data.
              </span>
            </label>
          )}

          {message && <Notice tone={message.tone}>{message.text}</Notice>}
          <div class="flex flex-wrap gap-2">
            <Button type="submit" busy={busy === "save"} disabled={busy !== null || (needsConsent && !agree)}>
              {busy === "save" ? "Saving…" : "Save"}
            </Button>
            <Button kind="secondary" busy={busy === "test"} disabled={busy !== null} onClick={() => void test()}>
              {busy === "test" ? "Testing…" : "Test connection"}
            </Button>
          </div>
        </form>
      )}
    </Card>
  );
}
