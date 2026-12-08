import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet } from './api'
import { invalidateShowPage } from './invalidate'

/** While the show is on, ask how often. One small read, no open connection (the server has few threads). */
export const LIVE_POLL_MS = 4000
/**
 * Not on now: a slow check still, so a page left open before the show starts (or a laptop that
 * begins recording) wakes up by itself. One cheap read a minute per open tab.
 */
export const IDLE_POLL_MS = 60000

type Pulse = { live: boolean; mark: string }

/**
 * Keeps a show page current without a reload: polls `/api/shows/:id/pulse` and, when what the
 * page shows about winnings changed (or the show went on or off air), refetches that show's own
 * queries. The first answer only sets the baseline. TanStack pauses the interval while the tab
 * is hidden (`refetchIntervalInBackground` stays off) and a returning tab refetches at once.
 */
export function useShowPulse(showId: string): { live: boolean } {
  const qc = useQueryClient()
  const pulse = useQuery({
    queryKey: ['show-pulse', showId],
    queryFn: () => apiGet<Pulse>(`/api/shows/${showId}/pulse`),
    enabled: !!showId,
    refetchInterval: (q) => (q.state.data?.live ? LIVE_POLL_MS : IDLE_POLL_MS),
  })
  const seen = useRef<{ showId: string; key: string } | null>(null)
  const data = pulse.data
  useEffect(() => {
    if (!data) return
    const key = `${data.live}|${data.mark}`
    const before = seen.current
    seen.current = { showId, key }
    if (before && before.showId === showId && before.key !== key) void invalidateShowPage(qc, showId)
  }, [data, showId, qc])
  return { live: !!data?.live }
}
