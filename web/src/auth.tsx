import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, getToken, post, setToken } from "./api/client";
import type { Me, Role } from "./api/types";

interface Session {
  me: Me | null;
  loading: boolean;
  /** Development bearer token (ADR-007). */
  login: (token: string) => Promise<void>;
  signInWithPassword: (email: string, password: string) => Promise<void>;
  /** Accept an invitation or finish a password reset; signs the user in. */
  completeLink: (token: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
  has: (...roles: Role[]) => boolean;
}

const SessionContext = createContext<Session | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  // A session cookie may already exist (it's HttpOnly, so only the API can tell).
  useEffect(() => {
    api<Me>("/me")
      .then(setMe)
      .catch(() => setToken(null))
      .finally(() => setLoading(false));
  }, []);

  const login = useCallback(async (token: string) => {
    setToken(token);
    try {
      setMe(await api<Me>("/me"));
    } catch (error) {
      setToken(null);
      throw error;
    }
  }, []);

  const signInWithPassword = useCallback(async (email: string, password: string) => {
    setToken(null);
    setMe(await post<Me>("/auth/login", { email, password }));
  }, []);

  const completeLink = useCallback(async (token: string, password: string) => {
    setToken(null);
    setMe(await post<Me>("/auth/links/complete", { token, password }));
  }, []);

  const logout = useCallback(async () => {
    if (!getToken()) {
      try {
        await post("/auth/logout");
      } catch {
        // Already signed out on the server; clear the page either way.
      }
    }
    setToken(null);
    setMe(null);
  }, []);

  const refresh = useCallback(async () => {
    setMe(await api<Me>("/me"));
  }, []);

  // Hiding what a role can't use is convenience; the API authorizes every call on its own.
  const has = useCallback((...roles: Role[]) => roles.some((r) => me?.roles.includes(r)), [me]);

  return (
    <SessionContext.Provider
      value={{ me, loading, login, signInWithPassword, completeLink, logout, refresh, has }}
    >
      {children}
    </SessionContext.Provider>
  );
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession outside SessionProvider");
  return session;
}

/** Messages for the `?error=` codes the sign-in redirects carry (API_SPEC §3a). */
export const SIGN_IN_ERRORS: Record<string, string> = {
  STATE_MISMATCH: "That sign-in expired or was started in another browser. Please try again.",
  PROVIDER_ERROR: "The sign-in provider couldn't confirm who you are. Please try again.",
  PROVIDER_UNAVAILABLE: "The sign-in provider is unavailable right now. Please try again later.",
  NO_ACCOUNT: "No account matches that sign-in. Ask an admin to invite you.",
  EMAIL_NOT_VERIFIED: "Your email isn't verified with that provider.",
  ACCOUNT_DISABLED: "This account is disabled. Contact an admin.",
  IDENTITY_IN_USE: "That account is already linked to another user.",
  ALREADY_LINKED: "An account from that provider is already linked.",
  SIGN_IN_REQUIRED: "Sign in first, then link the account.",
  CANCELLED: "Sign-in was cancelled.",
  RETRY: "Please try signing in again.",
};
