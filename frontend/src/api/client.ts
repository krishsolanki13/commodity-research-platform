const BASE_URL = import.meta.env.VITE_API_URL ?? ''

export interface ApiErrorPayload {
  code: string
  message: string
  detail?: string
  fieldErrors?: Record<string, string>
  status: number
}

export class ApiClientError extends Error {
  readonly apiError: ApiErrorPayload

  constructor(payload: ApiErrorPayload) {
    super(payload.message)
    this.name = 'ApiClientError'
    this.apiError = payload
  }
}

interface ValidationItem {
  msg?: string
  loc?: (string | number)[]
}

/** Path of the refused field, without the leading "body" or "query". Empty for the whole body. */
function fieldOf(item: ValidationItem): string {
  return (item.loc ?? []).slice(1).join('.')
}

/** The sentence of one entry of a FastAPI validation error, with its field when it has one. */
function sentenceOf(item: ValidationItem): string {
  const field = fieldOf(item)
  return field ? `${field}: ${item.msg ?? ''}` : (item.msg ?? '')
}

/** Text to show a user for a refused or failed request. */
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Unknown error'
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const url = `${BASE_URL}${path}`

  let response: Response
  try {
    response = await fetch(url, {
      headers: {
        'Content-Type': 'application/json',
        ...options?.headers,
      },
      ...options,
    })
  } catch {
    throw new ApiClientError({
      code: 'NETWORK_ERROR',
      message: 'Cannot reach the API server. Is `make dev` running?',
      status: 0,
    })
  }

  if (!response.ok) {
    let envelope: {
      error?: {
        code?: string
        message?: string
        detail?: string
        field_errors?: Record<string, string>
      }
      detail?: unknown
    }
    try {
      envelope = (await response.json()) as typeof envelope
    } catch {
      envelope = {}
    }

    const fastapiDetail =
      envelope.detail && typeof envelope.detail === 'object' && !Array.isArray(envelope.detail)
        ? (envelope.detail as {
            code?: string
            message?: string
            curve_coverage_start?: string
          })
        : undefined

    // Request validation answers with a list: {detail: [{msg, loc}]}
    const validation = Array.isArray(envelope.detail)
      ? (envelope.detail as ValidationItem[]).filter((item) => !!item?.msg)
      : []
    const validationFields = Object.fromEntries(
      validation.filter((item) => fieldOf(item)).map((item) => [fieldOf(item), item.msg ?? ''])
    )

    throw new ApiClientError({
      code:
        envelope.error?.code ??
        fastapiDetail?.code ??
        (validation.length > 0 ? 'VALIDATION_ERROR' : 'UNKNOWN'),
      message:
        envelope.error?.message ??
        fastapiDetail?.message ??
        (validation.length > 0
          ? validation.map(sentenceOf).join('; ')
          : typeof envelope.detail === 'string'
            ? envelope.detail
            : `HTTP ${response.status}`),
      detail:
        envelope.error?.detail ??
        (typeof envelope.detail === 'string'
          ? envelope.detail
          : fastapiDetail?.curve_coverage_start),
      fieldErrors:
        envelope.error?.field_errors ??
        (Object.keys(validationFields).length > 0 ? validationFields : undefined),
      status: response.status,
    })
  }

  return response.json() as Promise<T>
}

export const client = {
  get: <T>(path: string): Promise<T> => request<T>(path),
  post: <T>(path: string, body: unknown): Promise<T> =>
    request<T>(path, { method: 'POST', body: JSON.stringify(body) }),
  delete: <T>(path: string): Promise<T> => request<T>(path, { method: 'DELETE' }),
}
