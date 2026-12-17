import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router'
import { useAuth } from '../../auth/useAuth'
import { Footer } from '../../components/Footer'
import { Icon } from '../../components/Icon'
import { GROUPS } from './nav'
import { LicenceBanner } from '../../components/Licence'
import { apiGet, type NavCounts } from '../../lib/api'
import { roleLabel } from '../../lib/labels'
import { UpdateBanner } from './settings/UpdateExtension'
import { WhatnotBanner } from './settings/WhatnotConnection'

/** Focus the keyboard moved (Tab), not a press: a press must not open the sidebar under the
 *  pointer between button down and up, or the click lands on what moved there. */
function keyboardFocus(el: Element): boolean {
  try {
    return el.matches(':focus-visible')
  } catch {
    return false
  }
}

export function AppLayout() {
  const { me, can, logout } = useAuth()
  const nav = useNavigate()
  const loc = useLocation()
  const [open, setOpen] = useState(false)
  // After a page opens the sidebar stays compact under a pointer still resting on it (the link just
  // clicked), until the pointer comes back or the keyboard moves into it: the new page is not covered.
  const [rest, setRest] = useState(true)
  const countsQ = useQuery({
    queryKey: ['nav-counts'],
    queryFn: () => apiGet<NavCounts>('/api/dashboard/counts'),
    enabled: can('shows.view'),
    refetchInterval: 30_000,
  })
  const counts = countsQ.data
  const refetchCounts = countsQ.refetch
  const mayCount = can('shows.view')
  // Badges follow the user around: refresh them on every navigation, not only on the 30 s poll.
  useEffect(() => {
    if (mayCount) void refetchCounts()
  }, [loc.pathname, mayCount, refetchCounts])
  const badge = (to: string): { text: string; tone: 'live' | 'count' } | null => {
    if (!counts) return null
    if (to === '/app/shows' && counts.live) return { text: 'Live', tone: 'live' }
    if (to === '/app/orders' && counts.toFulfil) return { text: String(counts.toFulfil), tone: 'count' }
    if (to === '/app/review' && counts.openReviews) return { text: String(counts.openReviews), tone: 'count' }
    return null
  }

  // The drawer closes on navigation and on Escape; the page does not scroll behind it.
  useEffect(() => {
    setOpen(false)
    setRest(true)
  }, [loc.pathname])
  useEffect(() => {
    document.body.classList.toggle('drawer-open', open)
    if (!open) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const userInitials = (me?.user.name ?? '?')
    .split(/\s+/)
    .map((w) => w[0])
    .join('')
    .slice(0, 2)
    .toUpperCase()

  // On a computer the sidebar is icons only and opens over the page while the pointer is on it
  // (or the keyboard is in it); on a phone it is the drawer.
  return (
    <div className="app">
      <header className="topbar">
        <button className="icon-btn" aria-label="Open menu" aria-expanded={open} onClick={() => setOpen(true)} data-testid="open-menu">
          <Icon name="menu" size={22} />
        </button>
        <span className="mark" aria-hidden>
          <img src="/logo.png" alt="" />
        </span>
        <span className="topbar-title">{me?.organization.name}</span>
        <span className="avatar small" title={me?.user.name}>
          {userInitials}
        </span>
      </header>
      {open && <div className="scrim" onClick={() => setOpen(false)} data-testid="scrim" />}
      <aside className={'sidebar' + (open ? ' open' : '') + (rest ? ' rest' : '')} aria-label="Sidebar" onPointerEnter={() => setRest(false)} onFocus={(e) => keyboardFocus(e.target) && setRest(false)}>
        <div className="brand">
          <span className="mark" aria-hidden>
            <img src="/logo.png" alt="" />
          </span>
          <span className="label brand-name">
            <b>{me?.organization.name}</b>
            <span>Sales Ops</span>
          </span>
          <button className="icon-btn drawer-close" aria-label="Close menu" onClick={() => setOpen(false)}>
            <Icon name="close" size={20} />
          </button>
        </div>
        <nav aria-label="Sections">
          {GROUPS.map((g) => {
            const items = g.items.filter((i) => can(i.permission))
            if (!items.length) return null
            return (
              <div key={g.title} className="nav-section">
                <div className="nav-group">{g.title}</div>
                {items.map((s) => {
                  const b = badge(s.to)
                  return (
                    <NavLink key={s.to} to={s.to} end={s.end} className={({ isActive }) => (isActive ? 'active' : '')}>
                      <span className="nav-ico">
                        <Icon name={s.icon} />
                        {b && <span className={'nav-dot ' + b.tone} aria-hidden />}
                      </span>
                      <span className="label">{s.label}</span>
                      {b && <span className={'nav-badge ' + b.tone}>{b.text}</span>}
                    </NavLink>
                  )
                })}
              </div>
            )
          })}
        </nav>
        <div className="me">
          <span className="avatar" title={me?.user.name}>
            {userInitials}
          </span>
          <div className="label">
            <b>{me?.user.name}</b>
            <div className="role">{roleLabel(me?.user.role)}</div>
          </div>
          <button
            className="icon-btn"
            title="Sign out"
            aria-label="Sign out"
            onClick={async () => {
              await logout()
              nav('/login')
            }}
          >
            <Icon name="logout" />
          </button>
        </div>
      </aside>
      <div className="main-col">
        <main className="content">
          <LicenceBanner />
          <WhatnotBanner show={!!counts?.whatnotProblem} notice={counts?.whatnotNotice} manager={can('whatnot.view')} />
          <UpdateBanner enabled={can('shows.view')} />
          <Outlet />
        </main>
        <Footer />
      </div>
    </div>
  )
}
