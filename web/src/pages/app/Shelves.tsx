import { useAuth } from '../../auth/useAuth'
import { ShelfEditor } from '../../components/shelves/ShelfEditor'

/**
 * Shelves: the shop's shelving units, its own page in the menu. Every show uses this layout until
 * someone changes it; owners and managers lay it out, everyone else reads it.
 */
export function Shelves() {
  const { can } = useAuth()
  return <ShelfEditor canEdit={can('review.act')} />
}
