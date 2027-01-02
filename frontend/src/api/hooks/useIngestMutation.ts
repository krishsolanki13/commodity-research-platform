import { useMutation, useQueryClient } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'

type IngestRequest = components['schemas']['IngestRequest']
type IngestResponse = components['schemas']['IngestResponse']

/**
 * POST /api/system/ingest: read the stored price files again. Nothing is downloaded.
 * Pass `{ asset: null }` for all assets. The dates on the screen come from the server.
 */
export function useIngestMutation() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (request: IngestRequest) =>
      client.post<IngestResponse>('/api/system/ingest', request),
    onSuccess: async () => {
      // Everything about prices lies below the key of the assets
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: qk.dataStatus() }),
        queryClient.invalidateQueries({ queryKey: qk.assets() }),
      ])
    },
  })
}
