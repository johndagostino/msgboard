/** Splits a comma- or newline-separated field into trimmed, non-empty items. */
export function splitList(raw: string): Array<string> {
  return raw
    .split(/[,\n]/)
    .map((s) => s.trim())
    .filter(Boolean)
}

/**
 * Dependencies typed into the composer. Ids (`12` or `#12`) become numbers so
 * the board treats them as ids; anything else (`api`, `api:ready`) is a key.
 */
export function parseDeps(raw: string): Array<number | string> {
  return splitList(raw).map((d) => {
    const bare = d.replace(/^#/, '')
    return /^\d+$/.test(bare) ? Number(bare) : bare
  })
}
