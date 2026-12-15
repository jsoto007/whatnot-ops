import { Navigate, Outlet, useLocation } from 'react-router'
import type { ReactNode } from 'react'
import { firstPage } from '../pages/app/nav'
import { useAuth } from './useAuth'

export function RequireAuth() {
  const { me, loading } = useAuth()
  const loc = useLocation()
  if (loading) return <p className="muted">Loading…</p>
  if (!me) return <Navigate to="/login" replace state={{ from: loc.pathname }} />
  return <Outlet />
}

export function RequirePermission({ permission }: { permission: string }) {
  const { can } = useAuth()
  if (!can(permission)) return <p className="card">You do not have access to this section.</p>
  return <Outlet />
}

/** `/app`: the dashboard, or for someone the owner kept from it, the first page they may open. */
export function AppHome({ dashboard }: { dashboard: ReactNode }) {
  const { can } = useAuth()
  if (can('dashboard.view')) return <>{dashboard}</>
  const to = firstPage(can)
  if (to) return <Navigate to={to} replace />
  return <p className="card">Your account has no pages to open yet. Ask the shop’s owner for access.</p>
}

export function RedirectIfAuthed() {
  const { me, loading } = useAuth()
  if (loading) return <p className="muted">Loading…</p>
  if (me) return <Navigate to="/app" replace />
  return <Outlet />
}
