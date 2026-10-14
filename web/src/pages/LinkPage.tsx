import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, post } from "../api/client";
import type { AuthConfig, LinkDetails } from "../api/types";
import { useSession } from "../auth";
import { ErrorBox, useLoad } from "../components/common";
import { ProviderButtons } from "./LoginPage";

const MIN_LENGTH = 12;

/** /invite#<token> and /reset#<token>. The token sits after "#", which browsers never send
 * to a server, so it doesn't end up in access logs; it goes to the API in a request body. */
export function LinkPage() {
  const navigate = useNavigate();
  const { completeLink } = useSession();
  const [token] = useState(() => window.location.hash.slice(1));
  const config = useLoad(() => api<AuthConfig>("/auth/config"), []);
  const [details, setDetails] = useState<LinkDetails | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    // Drop the token from the address bar and history once read.
    window.history.replaceState(null, "", window.location.pathname);
    if (!token) return;
    post<LinkDetails>("/auth/links/inspect", { token }).then(setDetails, setLoadError);
  }, [token]);

  async function submit(event: { preventDefault(): void }) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await completeLink(token, password);
      navigate("/", { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const invite = details?.purpose === "INVITE";
  const mismatch = confirm.length > 0 && confirm !== password;
  const providers = (config.data?.providers ?? []).filter((p) => p.accepts_invitations);

  return (
    <main className="login card">
      <h1>{invite ? "Welcome" : "Reset your password"}</h1>
      {!token && <p className="error">This link is incomplete. Open the full link you were given.</p>}
      <ErrorBox error={loadError} />
      {details && (
        <>
          <p className="muted">
            {invite ? (
              <>
                {details.display_name}, you're invited to <strong>{details.organization_name}</strong> as{" "}
                <strong>{details.email}</strong>.
              </>
            ) : (
              <>
                Choose a new password for <strong>{details.email}</strong>. Other devices will be signed out.
              </>
            )}
          </p>
          {invite && providers.length > 0 && (
            <>
              <ProviderButtons providers={providers} />
              <p className="muted small">Use the account for {details.email}.</p>
              <div className="divider">or set a password</div>
            </>
          )}
          <form onSubmit={submit}>
            <label>
              {invite ? "Password" : "New password"}
              <input
                type="password"
                autoComplete="new-password"
                minLength={MIN_LENGTH}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </label>
            <p className="muted small">At least {MIN_LENGTH} characters. A few random words work well.</p>
            <label>
              Confirm password
              <input
                type="password"
                autoComplete="new-password"
                className={mismatch ? "invalid" : undefined}
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                required
              />
            </label>
            {mismatch && <p className="error small">The passwords don't match.</p>}
            <button
              type="submit"
              className="wide"
              disabled={busy || password.length < MIN_LENGTH || password !== confirm}
            >
              {invite ? "Create account" : "Set new password"}
            </button>
          </form>
          <ErrorBox error={error} />
        </>
      )}
    </main>
  );
}
