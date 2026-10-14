import { useState } from "react";
import { useSession } from "../auth";
import { ErrorBox } from "../components/common";

// The sample identities from .env.example. Development builds only: production login goes
// through the organization's identity provider (not built yet, ADR-018).
const DEV_TOKENS = [
  ["Employee", "dev-employee-token"],
  ["Finance", "dev-finance-token"],
  ["Approver", "dev-approver-token"],
  ["Admin", "dev-admin-token"],
] as const;

export function LoginPage() {
  const { login } = useSession();
  const [token, setToken] = useState("");
  const [error, setError] = useState<unknown>(null);

  async function signIn(value: string) {
    setError(null);
    try {
      await login(value.trim());
    } catch (err) {
      setError(err);
    }
  }

  function submit(event: { preventDefault(): void }) {
    event.preventDefault();
    void signIn(token);
  }

  return (
    <main className="login card">
      <h1>AI Expense Agent</h1>
      <p className="muted">Development sign-in with a bearer token from DEV_AUTH_TOKENS.</p>
      <form onSubmit={submit}>
        <label>
          Token
          <input
            type="password"
            autoComplete="off"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        </label>
        <button type="submit" disabled={!token.trim()}>
          Sign in
        </button>
      </form>
      {import.meta.env.DEV && (
        <div className="quick">
          <p className="muted">Sample identities:</p>
          {DEV_TOKENS.map(([label, value]) => (
            <button key={value} type="button" className="secondary" onClick={() => void signIn(value)}>
              {label}
            </button>
          ))}
        </div>
      )}
      <ErrorBox error={error} />
    </main>
  );
}
