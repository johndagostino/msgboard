import { useCallback, useEffect, useRef, useState } from 'react'

import type { PointerEvent as ReactPointerEvent } from 'react'

type Options = {
  storageKey: string
  initial: number
  min: number
  max: number
}

/**
 * Width of a panel resized by dragging its left edge, saved in localStorage.
 * Dragging left widens the panel.
 */
export function useResizableWidth({ storageKey, initial, min, max }: Options) {
  const [width, setWidth] = useState<number>(initial)
  const [dragging, setDragging] = useState<boolean>(false)
  const start = useRef<{ x: number; width: number } | null>(null)

  const clamp = useCallback(
    (w: number): number =>
      Math.round(Math.max(min, Math.min(w, max, window.innerWidth - 480))),
    [min, max],
  )

  useEffect(() => {
    const saved = Number(localStorage.getItem(storageKey))
    if (saved > 0) setWidth(clamp(saved))
  }, [storageKey, clamp])

  const onPointerDown = (e: ReactPointerEvent<HTMLElement>): void => {
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    start.current = { x: e.clientX, width }
    setDragging(true)
  }

  const onPointerMove = (e: ReactPointerEvent<HTMLElement>): void => {
    if (!start.current) return
    setWidth(clamp(start.current.width + (start.current.x - e.clientX)))
  }

  const onPointerUp = (e: ReactPointerEvent<HTMLElement>): void => {
    if (!start.current) return
    e.currentTarget.releasePointerCapture(e.pointerId)
    start.current = null
    setDragging(false)
    setWidth((w) => {
      localStorage.setItem(storageKey, String(w))
      return w
    })
  }

  const reset = (): void => {
    setWidth(initial)
    localStorage.removeItem(storageKey)
  }

  return {
    width,
    dragging,
    handleProps: {
      onPointerDown,
      onPointerMove,
      onPointerUp,
      onPointerCancel: onPointerUp,
      onDoubleClick: reset,
    },
  }
}
