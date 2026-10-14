import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, post } from "../api/client";
import type { AuthConfig } from "../api/types";
import { SIGN_IN_ERRORS, useSession } from "../auth";
import { ErrorBox, Section, useLoad } from "../components/common";
import { ProviderButtons } from "./LoginPage";

export function AccountPage() {
  const { me } = useSession();
  const config = useLoad(() => api<AuthConfig>("/auth/config"), []);
  const [params] = useSearchParams();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<unknown>(null);
  if (!me) return null;

  const linked = params.get("linked");
  const redirectError = params.get("error");
  const providers = config.data?.providers ?? [];
  const unlinked = providers.filter((p) => !me.identities.includes(p.name));

  async function changePassword(event: { preventDefault(): void }) {
    event.preventDefault();
    setError(null);
    setSaved(false);
    try {
      await post("/auth/password", { current_password: current, new_password: next });
      setCurrent("");
      setNext("");
      setSaved(true);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <>
      <Section title="My account">
        {me.auth === "DEV_TOKEN" ? (
          <p className="muted">
            Signed in with a development token: there's no account record to manage.
          </p>
        ) : (
          <table className="responsive">
            <tbody>
              <tr>
                <td data-label="Field">Name</td>
                <td data-label="Value">{me.display_name}</td>
              </tr>
              <tr>
                <td data-label="Field">Email</td>
                <td data-label="Value">{me.email}</td>
              </tr>
              <tr>
                <td data-label="Field">Organization</td>
                <td data-label="Value">{me.organization_name}</td>
              </tr>
              <tr>
                <td data-label="Field">Roles</td>
                <td data-label="Value">{me.roles.join(", ").toLowerCase()}</td>
              </tr>
            </tbody>
          </table>
        )}
      </Section>

      {me.auth === "SESSION" && (
        <Section title="Sign-in methods">
          {linked && <p className="notice">Linked your {providers.find((p) => p.name === linked)?.label ?? linked} account.</p>}
          {redirectError && (
            <p role="alert" className="error">
              {SIGN_IN_ERRORS[redirectError] ?? "Linking failed."}
            </p>
          )}
          <ul className="methods">
            <li>
              Password: {me.has_password ? "set" : <span className="muted">not set (ask an admin for a reset link to add one)</span>}
            </li>
            {me.identities.map((name) => (
              <li key={name}>{providers.find((p) => p.name === name)?.label ?? name}: linked</li>
            ))}
          </ul>
          {unlinked.length > 0 && (
            <>
              <p className="muted small">Sign in with another account next time:</p>
              <ProviderButtons providers={unlinked} intent="link" verb="Link" />
            </>
          )}
        </Section>
      )}

      {me.auth === "SESSION" && me.has_password && (
        <Section title="Change password">
          <form onSubmit={changePassword} className="narrow">
            <label>
              Current password
              <input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
            </label>
            <label>
              New password (at least 12 characters)
              <input type="password" autoComplete="new-password" minLength={12} value={next} onChange={(e) => setNext(e.target.value)} required />
            </label>
            <button type="submit" disabled={!current || next.length < 12}>
              Change password
            </button>
          </form>
          {saved && <p className="notice">Password changed. Other devices were signed out.</p>}
          <ErrorBox error={error} />
        </Section>
      )}
    </>
  );
}
