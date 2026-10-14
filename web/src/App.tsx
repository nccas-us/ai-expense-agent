import { Link, NavLink, Navigate, Route, Routes } from "react-router-dom";
import type { Role } from "./api/types";
import { useSession } from "./auth";
import { AccountPage } from "./pages/AccountPage";
import { ApproversPage } from "./pages/ApproversPage";
import { CategoriesPage } from "./pages/CategoriesPage";
import { ClaimPage } from "./pages/ClaimPage";
import { ClaimsPage } from "./pages/ClaimsPage";
import { DraftPage } from "./pages/DraftPage";
import { ExpensesPage } from "./pages/ExpensesPage";
import { InboxPage } from "./pages/InboxPage";
import { LinkPage } from "./pages/LinkPage";
import { LoginPage } from "./pages/LoginPage";
import { PolicySetsPage } from "./pages/PolicySetsPage";
import { UsersPage } from "./pages/UsersPage";

// Navigation per role. Purely a convenience: the API refuses anything a role can't do.
const NAV: { to: string; label: string; roles: Role[] }[] = [
  { to: "/expenses", label: "My expenses", roles: ["EMPLOYEE"] },
  { to: "/inbox", label: "Approvals", roles: ["APPROVER", "FINANCE"] },
  { to: "/claims", label: "Reports", roles: ["FINANCE", "ADMIN", "AUDITOR"] },
  { to: "/admin/categories", label: "Categories", roles: ["ADMIN"] },
  { to: "/admin/policies", label: "Policies", roles: ["ADMIN", "FINANCE", "AUDITOR"] },
  { to: "/admin/approvers", label: "Approvers", roles: ["ADMIN", "FINANCE", "AUDITOR"] },
  { to: "/admin/users", label: "Users", roles: ["ADMIN", "FINANCE", "AUDITOR"] },
];

export function home(roles: Role[]): string {
  return NAV.find((item) => item.roles.some((role) => roles.includes(role)))?.to ?? "/claims";
}

export function App() {
  const { me, loading, logout } = useSession();
  if (loading) return <p className="muted">Loading…</p>;
  if (!me) {
    return (
      <Routes>
        <Route path="/invite" element={<LinkPage />} />
        <Route path="/reset" element={<LinkPage />} />
        <Route path="*" element={<LoginPage />} />
      </Routes>
    );
  }
  const items = NAV.filter((item) => item.roles.some((role) => me.roles.includes(role)));

  return (
    <>
      <header className="top">
        <strong>AI Expense Agent</strong>
        <nav>
          {items.map((item) => (
            <NavLink key={item.to} to={item.to}>
              {item.label}
            </NavLink>
          ))}
        </nav>
        <span className="who">
          <Link to="/account" className="account-link" title={me.roles.join(", ").toLowerCase()}>
            {me.display_name ?? me.email ?? (
              <>
                {me.roles.join(", ").toLowerCase()} · <code>{me.user_id.slice(0, 8)}</code>
              </>
            )}
          </Link>{" "}
          <button className="link" onClick={() => void logout()}>
            sign out
          </button>
        </span>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Navigate to={home(me.roles)} replace />} />
          <Route path="/expenses" element={<ExpensesPage />} />
          <Route path="/drafts/:draftId" element={<DraftPage />} />
          <Route path="/claims" element={<ClaimsPage />} />
          <Route path="/claims/:claimId" element={<ClaimPage />} />
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/admin/categories" element={<CategoriesPage />} />
          <Route path="/admin/policies" element={<PolicySetsPage />} />
          <Route path="/admin/approvers" element={<ApproversPage />} />
          <Route path="/admin/users" element={<UsersPage />} />
          <Route path="/account" element={<AccountPage />} />
          <Route path="/invite" element={<LinkPage />} />
          <Route path="/reset" element={<LinkPage />} />
          <Route path="/login" element={<Navigate to="/" replace />} />
          <Route path="*" element={<p className="muted">Page not found.</p>} />
        </Routes>
      </main>
    </>
  );
}
