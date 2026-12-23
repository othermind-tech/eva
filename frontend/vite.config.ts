import { defineConfig, loadEnv, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'
import { existsSync } from 'fs'
import { viteStaticCopy } from 'vite-plugin-static-copy'

// Every @fontsource @font-face lists a .woff after the .woff2 as a fallback for browsers without
// woff2. Chromium (so Electron) always takes the woff2 and never requests the .woff, but Vite still
// copies every .woff into dist - about 630 KB of files nothing loads. Drop the fallback at the source.
// Only the `, url(x.woff) format('woff')` part is removed; the woff2 src is untouched.
function dropWoffFallback(): Plugin {
  return {
    name: 'eva-drop-woff-fallback',
    enforce: 'pre',
    transform(code, id) {
      if (!/[\\/]node_modules[\\/]@fontsource[\\/].+\.css$/.test(id.split('?')[0])) return null
      return { code: code.replace(/,\s*url\([^)]*\.woff\)\s*format\(['"]woff['"]\)/g, ''), map: null }
    },
  }
}

// The in-app docs are copied into the build from this folder. A build can point EVA_DOCS_DIR at another, assembled docs folder; unset, it is the
// docs folder, as in development.
const DOCS_DIR = (process.env.EVA_DOCS_DIR || '../docs').replace(/\\/g, '/').replace(/\/+$/, '')

// EVA_BACKEND (in frontend/.env.local, not committed) points the dev proxy at another backend, for example a private test backend on another port.
// An alternative brand file (wording, notice, support address) replaces lib/brand.ts when EVA_EDITION=store and the file is present.
const ALT_BRAND = path.resolve(__dirname, './src/lib/brand.store.ts')

export default defineConfig(({ mode }) => ({
  plugins: [
    dropWoffFallback(),
    react(),
    tailwindcss(),
    viteStaticCopy({
      targets: [
        // always into dist/docs, whatever the source folder is called (the plugin keeps the source folder's own name, so strip it)
        { src: `${DOCS_DIR}/**/*`, dest: 'docs', rename: { stripBase: 1 } },  // subdirectory files
        { src: `${DOCS_DIR}/*.*`,  dest: 'docs', rename: { stripBase: 1 } },  // root-level files (CHANGELOG.md etc.)
      ],
    }),
  ],
  resolve: {
    alias: [
      // The alternative brand file, when asked for (see ALT_BRAND above). Before the '@' rule: first match wins.
      ...(loadEnv(mode, process.cwd(), '').EVA_EDITION === 'store' && existsSync(ALT_BRAND)
        ? [{ find: /^@\/lib\/brand$/, replacement: ALT_BRAND }]
        : []),
      { find: '@', replacement: path.resolve(__dirname, './src') },
    ],
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: loadEnv(mode, process.cwd(), '').EVA_BACKEND || 'http://127.0.0.1:8000',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
}))
