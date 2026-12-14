import { defineConfig } from 'vite'
import type { Plugin } from 'vite'

import { tanstackStart } from '@tanstack/react-start/plugin/vite'

import viteReact from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

import { attachMsgboardWs } from './src/server/ws-hub.ts'

/** Serves the live-update WebSocket (/ws) from the dev and preview servers. */
function msgboardLive(): Plugin {
  return {
    name: 'msgboard-live',
    configureServer(server) {
      if (server.httpServer) attachMsgboardWs(server.httpServer)
    },
    configurePreviewServer(server) {
      attachMsgboardWs(server.httpServer)
    },
  }
}

const config = defineConfig({
  resolve: { tsconfigPaths: true },
  plugins: [tailwindcss(), tanstackStart(), viteReact(), msgboardLive()],
})

export default config
