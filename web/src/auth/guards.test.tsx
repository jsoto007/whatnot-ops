import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { expect, test } from 'vitest'
import { AuthContext, type AuthState } from './context'
import { AppHome } from './guards'

function at(permissions: string[]) {
  const auth = { me: null, loading: false, can: (p: string) => permissions.includes(p), setMe: () => {}, logout: async () => {} } as unknown as AuthState
  render(
    <AuthContext.Provider value={auth}>
      <MemoryRouter initialEntries={['/app']}>
        <Routes>
          <Route path="/app" element={<AppHome dashboard={<p>the dashboard</p>} />} />
          <Route path="/app/orders" element={<p>the orders</p>} />
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>,
  )
}

test('the dashboard opens for who may see it', () => {
  at(['dashboard.view', 'orders.view'])
  expect(screen.getByText('the dashboard')).toBeInTheDocument()
})

test('someone kept from the dashboard lands on the first page they may open', () => {
  at(['orders.view'])
  expect(screen.getByText('the orders')).toBeInTheDocument()
})

test('someone with no page at all is told to ask the owner', () => {
  at([])
  expect(screen.getByText(/Ask the shop’s owner for access/)).toBeInTheDocument()
})
