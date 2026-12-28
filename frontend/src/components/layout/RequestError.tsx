import { errorMessage } from '@/api/client'
import { ErrorState } from '@/components/layout/ErrorState'

interface RequestErrorProps {
  /** The error of a mutation or query; nothing is shown without one. */
  error: unknown
  className?: string
}

/** Why the server refused a request, for the place next to the button that sent it. */
export function RequestError({ error, className }: RequestErrorProps) {
  if (!error) return null
  return (
    <div role="alert" className={className}>
      <ErrorState error={{ message: errorMessage(error) }} compact />
    </div>
  )
}
