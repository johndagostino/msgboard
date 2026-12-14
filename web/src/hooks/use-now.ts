import { useEffect, useState } from 'react'

/** Current time in epoch seconds, re-rendering every `everyMs`. */
export function useNow(everyMs = 1000): number {
  const [now, setNow] = useState<number>(() => Date.now() / 1000)
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now() / 1000), everyMs)
    return () => clearInterval(id)
  }, [everyMs])
  return now
}
