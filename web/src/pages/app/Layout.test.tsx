import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { AuthContext, type AuthState } from '../../auth/context'
import { AppLayout } from './Layout'

const auth: AuthState = {
  me: {
    user: { id: 1, email: 'o@x.test', name: 'Olive Owner', role: 'owner', disabled: false, createdAt: '', lastLoginAt: null },
    organization: { id: 1, name: 'Demo Card Shop', slug: 'demo', hostUsername: null },
    permissions: ['dashboard.view', 'shows.view', 'orders.view', 'review.act', 'inventory.view', 'reports.view', 'team.view', 'devices.manage'],
  },
  loading: false,
  signupsOpen: false,
  signupAdminOnly: false,
  setupCodeRequired: false,
  can: (p) => auth.me!.permissions.includes(p),
  setMe: () => {},
  logout: async () => {},
}

function mount(path = '/app', counts = { openReviews: 0, toFulfil: 0, live: false }) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(counts), { status: 200 })))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
    <AuthContext.Provider value={auth}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/app" element={<AppLayout />}>
            <Route index element={<p>dash</p>} />
            <Route path="orders" element={<p>orders page</p>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

beforeEach(() => localStorage.clear())

test('shows every section the user may see, grouped, with icons', () => {
  mount()
  const nav = screen.getByRole('navigation', { name: 'Sections' })
  expect(nav).toHaveTextContent('Operate')
  expect(nav).toHaveTextContent('Catalog')
  expect(nav).toHaveTextContent('Admin')
  // Shelves is its own page, under Catalog.
  expect(nav.querySelectorAll('a').length).toBe(10)
  expect(nav.querySelectorAll('svg').length).toBe(10)
  expect(screen.getByRole('link', { name: 'Shelves' })).toHaveAttribute('href', '/app/shelves')
})

test('starts compact, with tooltips, and the toggle opens it and is remembered', () => {
  const { container } = mount()
  expect(container.querySelector('.app')).toHaveClass('collapsed')
  expect(screen.getByRole('link', { name: 'Orders' })).toHaveAttribute('title', 'Orders')
  expect(screen.getByTestId('collapse-sidebar')).toHaveAttribute('aria-expanded', 'false')
  fireEvent.click(screen.getByTestId('collapse-sidebar'))
  expect(container.querySelector('.app')).not.toHaveClass('collapsed')
  expect(localStorage.getItem('wn.sidebar')).toBe('expanded')
  expect(screen.getByRole('link', { name: 'Orders' })).not.toHaveAttribute('title')
  fireEvent.click(screen.getByTestId('collapse-sidebar'))
  expect(container.querySelector('.app')).toHaveClass('collapsed')
  expect(localStorage.getItem('wn.sidebar')).toBe('collapsed')
})

test('the footer sits under the page, outside main, as its own landmark', () => {
  const { container } = mount()
  const footer = screen.getByRole('contentinfo')
  expect(footer).toHaveTextContent("Sales Ops is built to follow Whatnot's policies")
  expect(screen.getByRole('main')).not.toContainElement(footer)
  expect(container.querySelector('.main-col > main.content + footer.site-footer')).toBe(footer)
  // The sidebar's own links are untouched: the footer adds none to the Sections nav.
  expect(screen.getByRole('navigation', { name: 'Sections' }).querySelectorAll('a').length).toBe(10)
})

test('starts open when that was saved', () => {
  localStorage.setItem('wn.sidebar', 'expanded')
  const { container } = mount()
  expect(container.querySelector('.app')).not.toHaveClass('collapsed')
})

test('mobile drawer opens from the top bar and closes after navigating or on Escape', () => {
  const { container } = mount()
  const sidebar = container.querySelector('.sidebar')!
  fireEvent.click(screen.getByTestId('open-menu'))
  expect(sidebar).toHaveClass('open')
  expect(document.body).toHaveClass('drawer-open')
  fireEvent.click(screen.getByRole('link', { name: 'Orders' }))
  expect(screen.getByText('orders page')).toBeInTheDocument()
  expect(sidebar).not.toHaveClass('open')
  fireEvent.click(screen.getByTestId('open-menu'))
  fireEvent.keyDown(window, { key: 'Escape' })
  expect(sidebar).not.toHaveClass('open')
  expect(document.body).not.toHaveClass('drawer-open')
})

test('badges: live show on Shows, counts on Orders and Review', async () => {
  mount('/app', { openReviews: 6, toFulfil: 7, live: true })
  expect(await screen.findByText('Live')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: /Orders/ })).toHaveTextContent('Orders7')
  expect(screen.getByRole('link', { name: /Review/ })).toHaveTextContent('Review6')
})

test('every page carries the notice that Whatnot reads went quiet, in words for this role', async () => {
  mount('/app', { openReviews: 0, toFulfil: 0, live: false, whatnotNotice: { code: 'reads_failing', minutes: 50 } } as never)
  const banner = await screen.findByTestId('whatnot-banner')
  expect(banner).toHaveTextContent('Sales Ops cannot read Whatnot right now.')
  // This role cannot open Settings → Whatnot: it is told to ask a manager, not sent there.
  expect(banner).toHaveTextContent('Tell a manager')
  expect(banner).not.toHaveTextContent('Settings')
})
