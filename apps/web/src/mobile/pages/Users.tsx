/* Users on a phone (CL-474 slice 8b): the table becomes rows (name, `user name · role · status`), a tap opens the person's sheet (role for the owner, set password,
   disable or enable: the same mutations, the same rules as the desktop rows) and the app bar's + opens "Add user" as a sheet. Admin only, as on the desktop. */
import { useCallback, useMemo, useState, type FormEvent } from "react";
import { useCreateUser, usePatchUser, useUsers } from "../../api/users";
import type { UserOut, UserRole } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { Avatar } from "../../components/Avatar";
import { Icon } from "../../components/Icon";
import { Button, Chip, Field } from "../../components/primitives";
import { RestrictionDialog, type RestrictionKind } from "../../components/settings/RestrictionDialog";
import AdminOnly from "../../components/settings/AdminOnly";
import { ConfirmRow, useConfirm } from "../../components/settings/confirm";
import { useToast } from "../../components/Toast";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { ownAction, useAppBar } from "../appbar";
import { CardSheet } from "../CardSheet";
import "../phone.css";
import "./settings-phone.css";

const USER_ROLES: readonly UserRole[] = ["admin", "member"];

export default function UsersPhone() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const users = useUsers(isAdmin);
  const list = users.data?.users ?? [];
  /* the sheet keeps only WHICH person (and what opened it); it reads the person from the current list, so it stays live and closes when the account is gone */
  const [open, setOpen] = useState<{ id: string; opener: HTMLElement } | null>(null);
  const [adding, setAdding] = useState<HTMLElement | null>(null);
  const current = open ? list.find((u) => u.id === open.id) : undefined;
  if (open && users.isSuccess && !current) setOpen(null);
  const add = useCallback((e: { currentTarget: HTMLElement }) => setAdding(e.currentTarget), []);
  const title = t("users.users");
  /* Add user is an admin's button: a member who opens the URL sees the forbidden state and no dead button */
  const action = useMemo(() => (isAdmin ? <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("users.add")} onClick={add} /> : undefined), [t, add, isAdmin]);
  useAppBar({ title, action: ownAction(action) });
  return (
    <AdminOnly>
      <div data-testid="settings-users" className="phone-page">
        <LoadError query={users} what={t("users.loadError")} />
        {users.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {users.isSuccess && list.length === 0 ? <p className="phone-empty">{t("users.empty")}</p> : null}
        <ul className="phone-list">
          {list.map((u) => (
            <li key={u.id}>
              <button type="button" className="row-stack" aria-haspopup="dialog" onClick={(e) => setOpen({ id: u.id, opener: e.currentTarget })}>
                <span className="lead"><Avatar kind="user" name={u.displayName} /></span>
                <span className="row-stack-title">{u.displayName}</span>
                <span className="row-stack-meta">{[u.id, t(`role.${u.role}`), t(u.disabled ? "users.disabled" : "users.active"), ...(u.restricted ? [t("users.restricted")] : [])].join(" · ")}</span>
                <span className="trail"><Icon name="chevron-right" /></span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      {open && current ? <UserSheet user={current} opener={open.opener} onClose={() => setOpen(null)} /> : null}
      {adding ? <AddUserSheet opener={adding} onClose={() => setAdding(null)} /> : null}
    </AdminOnly>
  );
}

function UserSheet({ user, opener, onClose }: { user: UserOut; opener: HTMLElement; onClose: () => void }) {
  const { t } = useT();
  const { principal, isOwner } = useSession();
  // the desktop row's rules (domain/user_access.py, CL-91; the server enforces them): the owner's account and every admin are the owner's, an ordinary admin
  // manages members, nobody changes their own role here, and an account's own password changes in its profile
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
    <CardSheet title={user.displayName} onClose={onClose} opener={opener}>
      <div className="settings-sheet">
        <dl className="settings-sheet-facts">
          <div><dt>{t("users.colId")}</dt><dd className="cell-mono">{user.id}</dd></div>
          <div><dt>{t("users.colRole")}</dt><dd>{t(`role.${user.role}`)}</dd></div>
          <div><dt>{t("users.colPassword")}</dt><dd>{user.hasPassword ? t("users.hasPassword") : t("users.noPassword")}</dd></div>
          <div><dt>{t("users.colStatus")}</dt><dd>{user.disabled ? t("users.disabled") : t("users.active")}{user.restricted ? <> <Chip tone="warn" data-testid={`restricted-${user.id}`}>{t("users.restricted")}</Chip></> : null}</dd></div>
        </dl>
        {canRole ? (
          <Field control="select" label={t("users.roleFor", { name: user.displayName })} value={user.role} onChange={(e) => update({ id: user.id, role: e.target.value as UserRole })}>
            {USER_ROLES.map((r) => <option key={r} value={r}>{t(`role.${r}`)}</option>)}
          </Field>
        ) : null}
        {!canManage ? (
          <p className="subtle" data-testid={`row-note-${user.id}`}>{t(self ? "users.selfRow" : "users.ownerOnlyRow")}</p>
        ) : pw === null ? (
          <div className="settings-sheet-actions">
            <Button onClick={() => setPw("")}>{t("users.setPassword")}</Button>
            {user.role === "member" ? (
              <Button variant={user.restricted ? "default" : "danger"} onClick={() => setAccess(user.restricted ? "conversion" : "marking")} data-testid={`access-${user.id}`}>
                {t(user.restricted ? "users.convert" : "users.restrict")}
              </Button>
            ) : null}
            {confirm.open ? (
              <ConfirmRow confirm={confirm} question={t("users.disableConfirm", { name: user.displayName })} onConfirm={() => update({ id: user.id, disabled: true })} />
            ) : (
              <Button variant={user.disabled ? "default" : "danger"} ref={confirm.trigger} onClick={() => (user.disabled ? update({ id: user.id, disabled: false }) : confirm.ask())}>{t(user.disabled ? "users.enable" : "users.disable")}</Button>
            )}
          </div>
        ) : (
          <form className="settings-sheet" onSubmit={(e) => { e.preventDefault(); update({ id: user.id, password: pw }, () => setPw(null)); }}>
            <Field type="password" autoComplete="new-password" minLength={8} maxLength={256} required label={t("users.newPassword", { name: user.displayName })} value={pw} onChange={(e) => setPw(e.target.value)} />
            <div className="settings-sheet-actions">
              <Button variant="primary" type="submit">{t("common.save")}</Button>
              <Button onClick={() => setPw(null)}>{t("common.cancel")}</Button>
            </div>
          </form>
        )}
      </div>
      {access ? <RestrictionDialog user={user} kind={access} onClose={() => setAccess(null)} /> : null}
    </CardSheet>
  );
}

function AddUserSheet({ opener, onClose }: { opener: HTMLElement; onClose: () => void }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const create = useCreateUser();
  const { isOwner } = useSession();
  const [id, setId] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [role, setRole] = useState<UserRole>("member");
  const [restricted, setRestricted] = useState(false);
  const member = !isOwner || role === "member";
  function submit(e: FormEvent) {
    e.preventDefault();
    create.mutate({ id: id.trim(), displayName: displayName.trim(), role: isOwner ? role : "member", restricted: member && restricted }, {
      onSuccess: () => { toast(t("users.created", { name: displayName.trim() })); onClose(); },
      onError: toastError,
    });
  }
  return (
    <CardSheet
      title={t("users.add")}
      onClose={onClose}
      opener={opener}
      footer={<>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" type="submit" form="add-user-form" disabled={create.isPending}>{t("users.add")}</Button>
      </>}
    >
      <form id="add-user-form" className="settings-sheet" onSubmit={submit} aria-label={t("users.add")}>
        <Field label={t("users.addId")} required maxLength={64} value={id} onChange={(e) => setId(e.target.value)} />
        <Field label={t("users.addName")} required maxLength={80} value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
        {isOwner ? (
          <Field control="select" label={t("users.addRole")} value={role} onChange={(e) => setRole(e.target.value as UserRole)}>
            {USER_ROLES.map((r) => <option key={r} value={r}>{t(`role.${r}`)}</option>)}
          </Field>
        ) : <span className="subtle" data-testid="add-member-only">{t("users.addMemberOnly")}</span>}
        {member ? <Field control="checkbox" label={t("users.addRestricted")} hint={t("users.addRestricted.hint")} checked={restricted} onChange={(e) => setRestricted(e.target.checked)} /> : null}
      </form>
    </CardSheet>
  );
}
