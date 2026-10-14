import { useState } from "react";
import { api, patch, post } from "../api/client";
import type { IssuedLink, Role, UserRecord } from "../api/types";
import { useSession } from "../auth";
import { Badge, ErrorBox, Section, useLoad } from "../components/common";

const ROLES: Role[] = ["EMPLOYEE", "APPROVER", "FINANCE", "ADMIN", "AUDITOR"];

function RolePicker({ value, onChange }: { value: Role[]; onChange: (roles: Role[]) => void }) {
  return (
    <div className="role-picker">
      {ROLES.map((role) => (
        <label key={role} className="choice small">
          <input
            type="checkbox"
            checked={value.includes(role)}
            onChange={(e) => onChange(e.target.checked ? [...value, role] : value.filter((r) => r !== role))}
          />
          {role.toLowerCase()}
        </label>
      ))}
    </div>
  );
}

/** A one-time link to hand over. Shown once: the API keeps only its digest. */
function LinkBox({ issued, onClose }: { issued: IssuedLink; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const what = issued.link.purpose === "INVITE" ? "Invitation" : "Password-reset";
  return (
    <div className="link-box" role="status">
      <p>
        <strong>{what} link for {issued.user.email}</strong> (works once, until{" "}
        {new Date(issued.link.expires_at).toLocaleString()}). Send it over a channel you trust; it isn't
        shown again.
      </p>
      <div className="row">
        <input readOnly value={issued.link.url} aria-label={`${what} link`} onFocus={(e) => e.target.select()} />
        <button
          type="button"
          onClick={() => {
            void navigator.clipboard?.writeText(issued.link.url).then(() => setCopied(true));
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
        <button type="button" className="secondary" onClick={onClose}>
          Done
        </button>
      </div>
    </div>
  );
}

function UserRow({
  user,
  canManage,
  onIssued,
  onChanged,
}: {
  user: UserRecord;
  canManage: boolean;
  onIssued: (issued: IssuedLink) => void;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [roles, setRoles] = useState<Role[]>(user.roles);
  const [error, setError] = useState<unknown>(null);

  async function act(action: () => Promise<unknown>) {
    setError(null);
    try {
      await action();
      onChanged();
    } catch (err) {
      setError(err);
    }
  }

  const methods = [user.has_password ? "password" : null, ...user.identities].filter(Boolean).join(", ");

  return (
    <tr>
      <td data-label="Name">
        {user.display_name}
        <div className="muted small">{user.email}</div>
      </td>
      <td data-label="Roles">
        {editing ? <RolePicker value={roles} onChange={setRoles} /> : user.roles.join(", ").toLowerCase()}
      </td>
      <td data-label="Status">
        <Badge value={user.status} />
      </td>
      <td data-label="Signs in with">{methods || <span className="muted">not yet</span>}</td>
      <td data-label="Last sign-in">
        {user.last_sign_in_at ? new Date(user.last_sign_in_at).toLocaleDateString() : <span className="muted">never</span>}
      </td>
      {canManage && (
        <td data-label="Actions">
          <div className="actions compact">
            {editing ? (
              <>
                <button
                  type="button"
                  disabled={!roles.length}
                  onClick={() =>
                    void act(async () => {
                      await patch(`/users/${user.user_id}`, { roles });
                      setEditing(false);
                    })
                  }
                >
                  Save
                </button>
                <button type="button" className="secondary" onClick={() => { setEditing(false); setRoles(user.roles); }}>
                  Cancel
                </button>
              </>
            ) : (
              <>
                <button type="button" className="secondary" onClick={() => setEditing(true)}>
                  Roles
                </button>
                {user.status === "INVITED" && (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => void act(async () => onIssued(await post<IssuedLink>(`/users/${user.user_id}/invitation`)))}
                  >
                    New invite link
                  </button>
                )}
                {user.status === "ACTIVE" && (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => void act(async () => onIssued(await post<IssuedLink>(`/users/${user.user_id}/password-reset`)))}
                  >
                    Reset link
                  </button>
                )}
                {user.status === "DISABLED" ? (
                  <button type="button" className="secondary" onClick={() => void act(() => patch(`/users/${user.user_id}`, { enabled: true }))}>
                    Enable
                  </button>
                ) : (
                  <button type="button" className="danger" onClick={() => void act(() => patch(`/users/${user.user_id}`, { enabled: false }))}>
                    Disable
                  </button>
                )}
              </>
            )}
          </div>
          <ErrorBox error={error} />
        </td>
      )}
    </tr>
  );
}

export function UsersPage() {
  const { has } = useSession();
  const canManage = has("ADMIN");
  const users = useLoad(() => api<UserRecord[]>("/users"), []);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [roles, setRoles] = useState<Role[]>(["EMPLOYEE"]);
  const [issued, setIssued] = useState<IssuedLink | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function invite(event: { preventDefault(): void }) {
    event.preventDefault();
    setError(null);
    try {
      setIssued(await post<IssuedLink>("/users", { email: email.trim(), display_name: name.trim(), roles }));
      setEmail("");
      setName("");
      setRoles(["EMPLOYEE"]);
      users.reload();
    } catch (err) {
      setError(err);
    }
  }

  return (
    <>
      {canManage && (
        <Section title="Invite a user">
          <p className="muted">
            They get a one-time link to set a password. Where Google sign-in is set up, they can also use the Google account with this email.
          </p>
          <form onSubmit={(e) => void invite(e)}>
            <div className="row wrap">
              <label className="grow">
                Email
                <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
              </label>
              <label className="grow">
                Name
                <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
              </label>
            </div>
            <fieldset>
              <legend className="muted small">Roles</legend>
              <RolePicker value={roles} onChange={setRoles} />
            </fieldset>
            <button type="submit" disabled={!email.trim() || !name.trim() || !roles.length}>
              Invite
            </button>
          </form>
          <ErrorBox error={error} />
        </Section>
      )}
      {issued && <LinkBox issued={issued} onClose={() => setIssued(null)} />}
      <Section title="Users">
        <ErrorBox error={users.error} />
        {users.data && users.data.length === 0 && <p className="muted">No users yet. Invite someone above.</p>}
        {users.data && users.data.length > 0 && (
          <table className="responsive">
            <thead>
              <tr>
                <th>Name</th>
                <th>Roles</th>
                <th>Status</th>
                <th>Signs in with</th>
                <th>Last sign-in</th>
                {canManage && <th />}
              </tr>
            </thead>
            <tbody>
              {users.data.map((user) => (
                <UserRow
                  key={`${user.user_id}-${user.roles.join()}-${user.status}`}
                  user={user}
                  canManage={canManage}
                  onIssued={setIssued}
                  onChanged={users.reload}
                />
              ))}
            </tbody>
          </table>
        )}
      </Section>
    </>
  );
}
