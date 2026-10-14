import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { AuthConfig, SignInProvider } from "../api/types";
import { SIGN_IN_ERRORS, useSession } from "../auth";
import { ErrorBox, useLoad } from "../components/common";

// The sample identities from .env.example, for development builds against an API that
// accepts development tokens (never in production, ADR-007).
const DEV_TOKENS = [
  ["Employee", "dev-employee-token"],
  ["Finance", "dev-finance-token"],
  ["Approver", "dev-approver-token"],
  ["Admin", "dev-admin-token"],
] as const;

/** Full-page navigation: the provider redirects back to the API, which sets the cookie. */
export function ProviderButtons({
  providers,
  intent = "login",
  verb = "Continue with",
}: {
  providers: SignInProvider[];
  intent?: "login" | "link";
  verb?: string;
}) {
  if (!providers.length) return null;
  return (
    <div className="providers">
      {providers.map((provider) => (
        <a
          key={provider.name}
          className={`provider-button ${provider.name}`}
          href={`/api/v1/auth/oidc/${encodeURIComponent(provider.name)}/start?intent=${intent}`}
        >
          {verb} {provider.label}
        </a>
      ))}
    </div>
  );
}

export function LoginPage() {
  const { login, signInWithPassword } = useSession();
  const config = useLoad(() => api<AuthConfig>("/auth/config"), []);
  const [params] = useSearchParams();
  const redirectError = params.get("error");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function run(action: () => Promise<void>) {
    setError(null);
    setBusy(true);
    try {
      await action();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const providers = config.data?.providers ?? [];
  const passwordEnabled = config.data?.password ?? true;

  return (
    <main className="login card">
      <h1>AI Expense Agent</h1>
      <p className="muted">Sign in to submit and review expenses.</p>
      {redirectError && (
        <p role="alert" className="error">
          {SIGN_IN_ERRORS[redirectError] ?? "Sign-in failed. Please try again."}
        </p>
      )}

      <ProviderButtons providers={providers} />
      {providers.length > 0 && passwordEnabled && <div className="divider">or</div>}

      {passwordEnabled && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void run(() => signInWithPassword(email.trim(), password));
          }}
        >
          <label>
            Email
            <input
              type="email"
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
          </label>
          <label>
            Password
            <input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </label>
          <button type="submit" className="wide" disabled={busy || !email.trim() || !password}>
            Sign in
          </button>
        </form>
      )}
      <ErrorBox error={error} />
      <p className="muted small">
        New here? Ask your admin for an invitation. Forgot your password? Your admin can send you a
        reset link.
      </p>

      {config.data?.dev_tokens && import.meta.env.DEV && (
        <details className="dev">
          <summary>Development sign-in</summary>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void run(() => login(token.trim()));
            }}
          >
            <label>
              Token
              <input
                type="password"
                autoComplete="off"
                value={token}
                onChange={(e) => setToken(e.target.value)}
              />
            </label>
            <button type="submit" className="secondary" disabled={!token.trim()}>
              Use token
            </button>
          </form>
          <div className="quick">
            <span className="muted">Sample identities:</span>
            {DEV_TOKENS.map(([label, value]) => (
              <button
                key={value}
                type="button"
                className="secondary"
                onClick={() => void run(() => login(value))}
              >
                {label}
              </button>
            ))}
          </div>
        </details>
      )}
    </main>
  );
}
