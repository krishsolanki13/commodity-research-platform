/** Compare two parameter sets by name and value; the order of the names does not matter. */
export function sameParams(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
  const canonical = (params: Record<string, unknown>) =>
    JSON.stringify(
      Object.keys(params)
        .sort()
        .map((key) => [key, params[key]])
    )
  return canonical(a) === canonical(b)
}
