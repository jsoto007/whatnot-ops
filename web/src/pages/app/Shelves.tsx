import { Link } from 'react-router'
import { useAuth } from '../../auth/useAuth'
import { ShelfEditor } from '../../components/shelves/ShelfEditor'

/** Inventory › Shelves: the shop's own shelving units, laid out before any show. */
export function Shelves() {
  const { can } = useAuth()
  return (
    <section className="shelves-page">
      <div className="page-head">
        <div>
          <nav aria-label="Breadcrumb" className="sub">
            <Link to="/app/inventory">Inventory</Link> <span aria-hidden="true">›</span> Shelves
          </nav>
          <h2>Shelving units</h2>
        </div>
      </div>
      <ShelfEditor
        scope={{ kind: 'shop' }}
        canEdit={can('review.act')}
        intro="The shop's layout. Every new show starts with a copy of it; changing it later never changes a show that already began."
      />
    </section>
  )
}
