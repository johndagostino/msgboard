import { useCallback, useEffect, useState } from 'react'

export type ThemeChoice = 'system' | 'light' | 'dark'

export const THEME_KEY = 'msgboard:theme'

/**
 * Runs in <head> before the page paints, so a dark-mode user never sees a
 * flash of the light theme. Keep in step with applyTheme below.
 */
export const THEME_BOOT_SCRIPT = `(function(){try{var c=localStorage.getItem('${THEME_KEY}')||'system';var d=c==='dark'||(c==='system'&&matchMedia('(prefers-color-scheme: dark)').matches);document.documentElement.classList.toggle('dark',d)}catch(e){}})()`

function prefersDark(): boolean {
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

function applyTheme(choice: ThemeChoice): void {
  const dark = choice === 'dark' || (choice === 'system' && prefersDark())
  document.documentElement.classList.toggle('dark', dark)
}

export function useTheme() {
  const [choice, setChoice] = useState<ThemeChoice>('system')

  useEffect(() => {
    const saved = localStorage.getItem(THEME_KEY)
    if (saved === 'light' || saved === 'dark') setChoice(saved)
  }, [])

  useEffect(() => {
    applyTheme(choice)
    if (choice !== 'system') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = (): void => applyTheme('system')
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [choice])

  const cycle = useCallback((): void => {
    setChoice((c) => {
      const next: ThemeChoice =
        c === 'system' ? 'light' : c === 'light' ? 'dark' : 'system'
      localStorage.setItem(THEME_KEY, next)
      return next
    })
  }, [])

  return { choice, cycle }
}
