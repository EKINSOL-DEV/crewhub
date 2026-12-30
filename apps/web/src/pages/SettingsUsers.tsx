/* /settings/users (admin): user accounts. Server enforces the rules (last admin, 403). */
import { useState, type FormEvent } from "react";
import { useCreateUser, usePatchUser, useUsers } from "../api/users";
import type { UserOut, UserRole } from "../api/types";
import { Avatar } from "../components/Avatar";
import { Button, Card, Chip, Field } from "../components/primitives";
import { RestrictionDialog, type RestrictionKind } from "../components/settings/RestrictionDialog";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import AdminOnly from "../components/settings/AdminOnly";
import { useToast } from "../components/Toast";
import { byNumber, byText, sortRows, useTableSort, type Compare } from "../components/table/sort";
import { SortTh } from "../components/table/SortTh";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { usePageLayout } from "../mobile/layout";
import UsersPhone from "../mobile/pages/Users";

const USER_ROLES: readonly UserRole[] = ["admin", "member"];

function UserRow({ user }: { user: UserOut }) {
  const { t } = useT();
  const { principal, isOwner } = useSession();
  // Mirror of the server's rules (domain/user_access.py, CL-91; the server enforces them): the owner's account and every
  // admin are the owner's, an ordinary admin manages members, nobody changes their own role here, and an account's own
  // password changes in its profile (it asks for the current one).
  const self = principal?.id === user.id;
  const canRole = isOwner && !self && !user.restricted; // CL-853 S3: a restricted person is converted back first
  const canManage = !self && (isOwner || user.role !== "admin");
  const { toast, toastError } = useToast();
  const patch = usePatchUser();
  const [pw, setPw] = useState<string | null>(null);
  const [access, setAccess] = useState<RestrictionKind | null>(null);
  const confirm = useConfirm();
  const update = (body: Parameters<typeof patch.mutate>[0], done?: () => void) =>
    patch.mutate(body, { onSuccess: () => { toast(t("users.updated", { name: user.displayName })); done?.(); }, onError: toastError });
  return (
    <tr>
      <td><span className="actor"><Avatar kind="user" name={user.displayName} size="xs" /><span className="actor-name">{user.displayName}</span></span></td>
      <td className="cell-mono">{user.id}</td>
      <td>
        {canRole ? <Field inline hideLabel control="select" size="sm" label={t("users.roleFor", { name: user.displayName })} value={user.role} onChange={(e) => update({ id: user.id, role: e.target.value as UserRole })}>
          {USER_ROLES.map((r) => <option key={r} value={r}>{t(`role.${r}`)}</option>)}
        </Field> : <span data-testid={`role-${user.id}`}>{t(`role.${user.role}`)}</span>}
      </td>
      <td>{user.hasPassword ? t("users.hasPassword") : t("users.noPassword")}</td>
      <td>
        <span className="cluster">
          {user.disabled ? t("users.disabled") : t("users.active")}
          {user.restricted ? <Chip tone="warn" data-testid={`restricted-${user.id}`}>{t("users.restricted")}</Chip> : null}
        </span>
      </td>
      <td>
        {!canManage ? (
          <span className="subtle" data-testid={`row-note-${user.id}`}>{t(self ? "users.selfRow" : "users.ownerOnlyRow")}</span>
        ) : pw === null ? (
          <div className="cell-actions">
            <Button size="sm" onClick={() => setPw("")}>{t("users.setPassword")}</Button>
            {user.role === "member" ? (
              <Button size="sm" variant={user.restricted ? "default" : "danger"} onClick={() => setAccess(user.restricted ? "conversion" : "marking")} data-testid={`access-${user.id}`}>
                {t(user.restricted ? "users.convert" : "users.restrict")}
              </Button>
            ) : null}
            {access ? <RestrictionDialog user={user} kind={access} onClose={() => setAccess(null)} /> : null}
            {confirm.open ? (
              <ConfirmRow confirm={confirm} question={t("users.disableConfirm", { name: user.displayName })} onConfirm={() => update({ id: user.id, disabled: true })} />
            ) : (
              <Button size="sm" variant={user.disabled ? "default" : "danger"} ref={confirm.trigger} onClick={() => (user.disabled ? update({ id: user.id, disabled: false }) : confirm.ask())}>{t(user.disabled ? "users.enable" : "users.disable")}</Button>
            )}
          </div>
        ) : (
          <form className="cell-actions" onSubmit={(e) => { e.preventDefault(); update({ id: user.id, password: pw }, () => setPw(null)); }}>
            <Field inline hideLabel className="cell-field" size="sm" type="password" autoComplete="new-password" minLength={8} maxLength={256} required label={t("users.newPassword", { name: user.displayName })} value={pw} onChange={(e) => setPw(e.target.value)} />
            <Button variant="primary" size="sm" type="submit">{t("common.save")}</Button>
            <Button size="sm" onClick={() => setPw(null)}>{t("common.cancel")}</Button>
          </form>
        )}
      </td>
    </tr>
  );
}

function AddUser() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const create = useCreateUser();
  const [id, setId] = useState("");
  const [displayName, setDisplayName] = useState("");
  const { isOwner } = useSession();
  const [role, setRole] = useState<UserRole>("member");
  const [restricted, setRestricted] = useState(false);
  const member = !isOwner || role === "member";
  function submit(e: FormEvent) {
    e.preventDefault();
    create.mutate({ id: id.trim(), displayName: displayName.trim(), role: isOwner ? role : "member", restricted: member && restricted }, {
      onSuccess: () => { toast(t("users.created", { name: displayName.trim() })); setId(""); setDisplayName(""); setRestricted(false); },
      onError: toastError,
    });
  }
  return (
    <Card.Body as="form" className="form-row" onSubmit={submit} aria-label={t("users.add")}>
      <Field label={t("users.addId")} id="add-id" required maxLength={64} value={id} onChange={(e) => setId(e.target.value)} />
      <Field label={t("users.addName")} id="add-name" required maxLength={80} value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
      {isOwner ? <Field control="select" label={t("users.addRole")} id="add-role" value={role} onChange={(e) => setRole(e.target.value as UserRole)}>
        {USER_ROLES.map((r) => <option key={r} value={r}>{t(`role.${r}`)}</option>)}
      </Field> : <span className="subtle" data-testid="add-member-only">{t("users.addMemberOnly")}</span>}
      {member ? <Field control="checkbox" label={t("users.addRestricted")} id="add-restricted" hint={t("users.addRestricted.hint")} checked={restricted} onChange={(e) => setRestricted(e.target.checked)} /> : null}
      <div className="form-row-action">
        <Button variant="primary" type="submit" disabled={create.isPending}>{t("users.add")}</Button>
      </div>
    </Card.Body>
  );
}

/* The headers that sort the table (CL-275): the whole list is in the browser. The state is in the URL (`?sort=&dir=`). */
const USER_SORTS = ["name", "id", "role", "status"] as const;
const USER_COMPARE: Record<(typeof USER_SORTS)[number], Compare<UserOut>> = {
  name: byText((u) => u.displayName),
  id: byText((u) => u.id),
  role: byText((u) => u.role),
  status: byNumber((u) => (u.disabled ? 1 : 0)),
};

/* CL-474: on a phone (picked when the page opens, mobile/layout.ts) the rows and sheets of src/mobile/pages/Users.tsx; the desktop table below is unchanged. */
export default function SettingsUsersPage() {
  return usePageLayout() ? <UsersPhone /> : <DesktopUsersPage />;
}

function DesktopUsersPage() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const users = useUsers(isAdmin);
  const { sort, toggle } = useTableSort(USER_SORTS);
  const rows = sortRows(users.data?.users ?? [], sort, USER_COMPARE);
  return (
    <AdminOnly>
      <div data-testid="settings-users">
        <Card as="section" aria-labelledby="users-title">
          <Card.Header title={t("users.users")} titleId="users-title" />
          <div className="table-wrap">
            <table className="table">
              <thead><tr><SortTh col="name" sort={sort} onSort={toggle}>{t("users.colName")}</SortTh><SortTh col="id" sort={sort} onSort={toggle}>{t("users.colId")}</SortTh><SortTh col="role" sort={sort} onSort={toggle}>{t("users.colRole")}</SortTh><th>{t("users.colPassword")}</th><SortTh col="status" sort={sort} onSort={toggle}>{t("users.colStatus")}</SortTh><th><span className="sr-only">{t("users.colActions")}</span></th></tr></thead>
              <tbody>{rows.map((u) => <UserRow key={u.id} user={u} />)}</tbody>
            </table>
          </div>
          <AddUser />
        </Card>
      </div>
    </AdminOnly>
  );
}
