import type { IconName } from '../../components/Icon'

/** The side menu: each page and the permission that opens it (the server checks again). */
export const GROUPS: { title: string; items: { to: string; label: string; permission: string; icon: IconName; end?: boolean }[] }[] = [
  {
    title: 'Operate',
    items: [
      { to: '/app', label: 'Dashboard', permission: 'dashboard.view', icon: 'dashboard', end: true },
      { to: '/app/shows', label: 'Shows', permission: 'shows.view', icon: 'shows' },
      { to: '/app/orders', label: 'Orders', permission: 'orders.view', icon: 'orders' },
      { to: '/app/buyers', label: 'Buyers', permission: 'buyers.view', icon: 'buyers' },
      { to: '/app/review', label: 'Review', permission: 'review.act', icon: 'review' },
    ],
  },
  {
    title: 'Catalog',
    items: [
      { to: '/app/inventory', label: 'Inventory', permission: 'inventory.view', icon: 'inventory' },
      { to: '/app/products', label: 'Products', permission: 'inventory.view', icon: 'products' },
      { to: '/app/shelves', label: 'Shelves', permission: 'shows.view', icon: 'shelves' },
    ],
  },
  {
    title: 'Admin',
    items: [
      { to: '/app/reports', label: 'Reports', permission: 'reports.view', icon: 'reports' },
      { to: '/app/team', label: 'Team', permission: 'team.view', icon: 'team' },
      { to: '/app/settings', label: 'Settings', permission: 'devices.manage', icon: 'settings' },
    ],
  },
]

/** Where someone lands who may not see the dashboard: the first page they may open. */
export function firstPage(can: (p: string) => boolean): string | null {
  for (const g of GROUPS) for (const i of g.items) if (i.to !== '/app' && can(i.permission)) return i.to
  return null
}
