import { Fragment, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from '../../auth/useAuth'
import { Field, Form } from '../../components/Form'
import { api, apiGet, type Invite, type Role, type User } from '../../lib/api'
import { roleLabel } from '../../lib/labels'

interface TeamData {
  users: User[]
  invites: Invite[]
  invitableRoles: Role[]
  /** How an invite reaches the person right now; "none" means inviting is refused. */
  inviteDelivery: 'email' | 'link' | 'none'
  /** The switches the owner may set per person, in words, with which roles have each by default. */
  permissionSections?: PermissionSection[]
}

export interface PermissionSection {
  key: string
  label: string
  items: { permission: string; label: string; defaultFor: Role[] }[]
}

/** One person's switches, section by section. Each change is saved at once; the server
 * decides what they may do and strips the money they may not see. */
export function PermissionsEditor({ user, sections, onSave, busy }: { user: User; sections: PermissionSection[]; onSave: (changes: Record<string, boolean | null>) => void; busy: boolean }) {
  const have = new Set(user.permissions ?? [])
  const custom = user.customPermissions ?? {}
  const changed = Object.keys(custom)
  return (
    <div className="perm-editor" data-testid={`permissions-${user.id}`}>
      <p className="muted small">
        Starts from what a {roleLabel(user.role)} may do. A changed switch is marked “changed”. Changing the role puts them all back.
      </p>
      <div className="perm-sections">
        {sections.map((sec) => (
          <fieldset key={sec.key} className="perm-section">
            <legend>{sec.label}</legend>
            {sec.items.map((it) => {
              const on = have.has(it.permission)
              return (
                <label key={it.permission} className="perm-item">
                  <input type="checkbox" checked={on} disabled={busy} onChange={() => onSave({ [it.permission]: !on })} />
                  <span>{it.label}</span>
                  {it.permission in custom && <span className="perm-changed">changed</span>}
                </label>
              )
            })}
          </fieldset>
        ))}
      </div>
      {changed.length > 0 && (
        <button type="button" className="btn small ghost" disabled={busy} onClick={() => onSave(Object.fromEntries(changed.map((p) => [p, null])))}>
          Back to what a {roleLabel(user.role)} may do
        </button>
      )}
    </div>
  )
}

export function Team() {
  const { me, can } = useAuth()
  const qc = useQueryClient()
  const team = useQuery({ queryKey: ['team'], queryFn: () => apiGet<TeamData>('/api/team') })
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('fulfillment')
  const [editing, setEditing] = useState<number | null>(null)
  const [lastInvite, setLastInvite] = useState<{ email: string; acceptUrl?: string; emailSent: boolean } | null>(null)
  const refresh = () => qc.invalidateQueries({ queryKey: ['team'] })
  const update = useMutation({
    mutationFn: ({ id, ...body }: { id: number; role?: Role; disabled?: boolean; permissions?: Record<string, boolean | null> }) => api('PATCH', `/api/team/users/${id}`, body),
    onSuccess: refresh,
  })
  const revoke = useMutation({ mutationFn: (id: number) => api('DELETE', `/api/team/invites/${id}`), onSuccess: refresh })

  if (team.isPending) return <p className="muted">Loading…</p>
  if (team.isError) return <p className="form-error">Could not load the team.</p>
  const { users, invites, invitableRoles, inviteDelivery, permissionSections = [] } = team.data
  const mayEdit = (u: User) => can('team.manage') && u.role !== 'owner' && !u.isAdmin && permissionSections.length > 0
  return (
    <section>
      <div className="page-head">
        <div>
          <h2>Team</h2>
        </div>
      </div>
      <table className="table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Email</th>
            <th>Role</th>
            <th>Last sign-in</th>
            {can('team.manage') && <th></th>}
          </tr>
        </thead>
        <tbody>
          {users.map((u) => (
            <Fragment key={u.id}>
            <tr className={u.disabled ? 'disabled' : ''}>
              <td>
                {u.name}
                {u.isAdmin && (
                  <span className="badge live" title="The shop's protected owner: always an owner, cannot be changed here">
                    admin
                  </span>
                )}
              </td>
              <td>{u.email}</td>
              <td>
                {can('team.manage') && u.id !== me?.user.id && !u.isAdmin ? (
                  <select value={u.role} aria-label={`Role for ${u.email}`} onChange={(e) => update.mutate({ id: u.id, role: e.target.value as Role })}>
                    {(['owner', 'manager', 'fulfillment', 'viewer'] as Role[]).map((r) => (
                      <option key={r} value={r}>
                        {roleLabel(r)}
                      </option>
                    ))}
                  </select>
                ) : (
                  roleLabel(u.role)
                )}
              </td>
              <td>{u.lastLoginAt ? new Date(u.lastLoginAt).toLocaleString() : '—'}</td>
              {can('team.manage') && (
                <td>
                  {mayEdit(u) && (
                    <button className="btn small ghost" aria-expanded={editing === u.id} onClick={() => setEditing(editing === u.id ? null : u.id)}>
                      {editing === u.id ? 'Close' : 'Permissions'}
                      {Object.keys(u.customPermissions ?? {}).length > 0 && editing !== u.id ? ' · changed' : ''}
                    </button>
                  )}{' '}
                  {u.id !== me?.user.id && !u.isAdmin && (
                    <button className="btn small" onClick={() => update.mutate({ id: u.id, disabled: !u.disabled })}>
                      {u.disabled ? 'Enable' : 'Disable'}
                    </button>
                  )}
                </td>
              )}
            </tr>
            {editing === u.id && mayEdit(u) && (
              <tr className="perm-row">
                <td colSpan={5}>
                  <PermissionsEditor user={u} sections={permissionSections} busy={update.isPending} onSave={(permissions) => update.mutate({ id: u.id, permissions })} />
                </td>
              </tr>
            )}
            </Fragment>
          ))}
        </tbody>
      </table>
      {update.isError && <p className="form-error">{(update.error as Error).message}</p>}

      {can('team.invite') && (
        <>
          <h3>Invite someone</h3>
          {inviteDelivery === 'none' ? (
            <p className="card muted" data-testid="invites-need-email">
              Invites can’t be sent yet: email isn’t set up for Sales Ops, so an invite would reach no one. Ask your Sales Ops
              support to turn email on.
            </p>
          ) : (
            <Form
              className="card inline-form"
              submitLabel="Send invite"
              onSubmit={async () => {
                const r = await api<{ acceptUrl?: string; emailSent: boolean }>('POST', '/api/team/invites', { email, role })
                setLastInvite({ email, acceptUrl: r.acceptUrl, emailSent: r.emailSent })
                setEmail('')
                await refresh()
              }}
            >
              <Field label="Email">
                <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
              </Field>
              <Field label="Role">
                <select value={role} onChange={(e) => setRole(e.target.value as Role)}>
                  {invitableRoles.map((r) => (
                    <option key={r} value={r}>
                      {roleLabel(r)}
                    </option>
                  ))}
                </select>
              </Field>
            </Form>
          )}
          {lastInvite && (
            <p className="card" data-testid="invite-result">
              {lastInvite.emailSent ? `Invite emailed to ${lastInvite.email}.` : `Email is not configured, so nothing was sent to ${lastInvite.email}.`}
              {lastInvite.acceptUrl && (
                <>
                  {' '}
                  Share this link: <code data-testid="accept-url">{lastInvite.acceptUrl}</code>
                </>
              )}
            </p>
          )}
          {invites.length > 0 && (
            <>
              <h3>Pending invites</h3>
              <table className="table">
                <thead>
                  <tr>
                    <th>Email</th>
                    <th>Role</th>
                    <th>Invited by</th>
                    <th>Expires</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {invites.map((i) => (
                    <tr key={i.id}>
                      <td>{i.email}</td>
                      <td>{roleLabel(i.role)}</td>
                      <td>{i.invitedBy ?? '—'}</td>
                      <td>{new Date(i.expiresAt).toLocaleDateString()}</td>
                      <td>
                        <button className="btn small" onClick={() => revoke.mutate(i.id)}>
                          Revoke
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </>
      )}
    </section>
  )
}
