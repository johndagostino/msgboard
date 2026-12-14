import { defineConfig } from 'vitest/config'

// Separate from vite.config.ts: the TanStack Start plugin and the /ws server
// plugin are not wanted under test.
export default defineConfig({
  resolve: { tsconfigPaths: true },
  test: {
    environment: 'node',
    include: ['src/**/*.test.{ts,tsx}'],
    testTimeout: 20_000,
    hookTimeout: 30_000,
  },
})
