import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthContext, type AuthState } from '../../auth/context'
import type { Me } from '../../lib/api'
import { Team } from './Team'

const me: Me = {
  user: { id: 1, email: 'owner@shop.test', name: 'Olive Owner', role: 'owner', disabled: false, createdAt: '', lastLoginAt: null },
  organization: { id: 1, name: 'Demo Card Shop', slug: 'demo', hostUsername: null },
  permissions: ['team.view', 'team.invite', 'team.manage'],
}

function mount(inviteDelivery: 'email' | 'link' | 'none', onInvite?: () => Response) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/team' && (init?.method ?? 'GET') === 'GET') {
        const team = { users: [me.user], invites: [], invitableRoles: ['viewer'], inviteDelivery }
        return new Response(JSON.stringify(team), { status: 200 })
      }
      if (url === '/api/team/invites' && init?.method === 'POST' && onInvite) return onInvite()
      return new Response('{}', { status: 404 })
    }),
  )
  const auth: AuthState = {
    me,
    loading: false,
    signupsOpen: false,
    signupAdminOnly: false,
    setupCodeRequired: false,
    can: (p) => me.permissions.includes(p),
    setMe: vi.fn(),
    logout: async () => {},
  }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth}>
        <Team />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

afterEach(() => vi.unstubAllGlobals())

test('with no way to reach anyone, the page says so instead of offering the invite form', async () => {
  mount('none')
  expect(await screen.findByTestId('invites-need-email')).toHaveTextContent('email isn’t set up')
  expect(screen.queryByRole('button', { name: 'Send invite' })).toBeNull()
})

test('a failed invite email shows the server’s plain words', async () => {
  const message = 'the invite email could not be sent, so nothing was saved; try again in a moment'
  mount('email', () => new Response(JSON.stringify({ error: message }), { status: 502 }))
  fireEvent.change(await screen.findByLabelText('Email'), { target: { value: 'mia@shop.test' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send invite' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(screen.queryByTestId('invite-result')).toBeNull()
})

const sections = [
  { key: 'money', label: 'Money', items: [{ permission: 'money.prices', label: 'Sale prices', defaultFor: ['owner', 'manager', 'fulfillment', 'viewer'] }] },
  { key: 'inventory', label: 'Inventory', items: [{ permission: 'inventory.write', label: 'Receive, count and adjust stock', defaultFor: ['owner', 'manager'] }] },
]
const packer = {
  id: 2,
  email: 'pat@shop.test',
  name: 'Pat Packer',
  role: 'fulfillment' as const,
  disabled: false,
  createdAt: '',
  lastLoginAt: null,
  permissions: ['orders.view', 'money.prices'],
  customPermissions: {},
}

function mountEditor(onPatch: (body: unknown) => Response) {
  const calls: unknown[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/team') {
        const team = { users: [me.user, packer], invites: [], invitableRoles: ['viewer'], inviteDelivery: 'email', permissionSections: sections }
        return new Response(JSON.stringify(team), { status: 200 })
      }
      if (url === '/api/team/users/2' && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        calls.push(body)
        return onPatch(body)
      }
      return new Response('{}', { status: 404 })
    }),
  )
  const auth: AuthState = {
    me,
    loading: false,
    signupsOpen: false,
    signupAdminOnly: false,
    setupCodeRequired: false,
    can: (p) => me.permissions.includes(p),
    setMe: vi.fn(),
    logout: async () => {},
  }
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth}>
        <Team />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return calls
}

test('the owner turns one permission off for one person; the owner row has no switches', async () => {
  const calls = mountEditor(() => new Response(JSON.stringify(packer), { status: 200 }))
  // Owners always have everything: no Permissions button on the owner's own row.
  expect(await screen.findAllByRole('button', { name: /^Permissions/ })).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: /^Permissions/ }))
  const prices = screen.getByRole('checkbox', { name: 'Sale prices' })
  const stock = screen.getByRole('checkbox', { name: 'Receive, count and adjust stock' })
  expect(prices).toBeChecked()
  expect(stock).not.toBeChecked()
  fireEvent.click(prices)
  await vi.waitFor(() => expect(calls).toEqual([{ permissions: { 'money.prices': false } }]))
})

test('a changed switch says so and can go back to the role', async () => {
  const changed = { ...packer, permissions: ['orders.view'], customPermissions: { 'money.prices': false } }
  const calls: unknown[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/team') return new Response(JSON.stringify({ users: [me.user, changed], invites: [], invitableRoles: [], inviteDelivery: 'email', permissionSections: sections }), { status: 200 })
      if (init?.method === 'PATCH') {
        calls.push(JSON.parse(String(init.body)))
        return new Response(JSON.stringify(packer), { status: 200 })
      }
      return new Response('{}', { status: 404 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={{ me, loading: false, signupsOpen: false, signupAdminOnly: false, setupCodeRequired: false, can: (p) => me.permissions.includes(p), setMe: vi.fn(), logout: async () => {} }}>
        <Team />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByRole('button', { name: 'Permissions · changed' }))
  expect(screen.getByText('changed')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Back to what a Fulfillment may do' }))
  await vi.waitFor(() => expect(calls).toEqual([{ permissions: { 'money.prices': null } }]))
})
