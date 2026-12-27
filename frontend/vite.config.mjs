import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from 'node:fs';
const version=readFileSync(new URL('../live_monitor/__init__.py',import.meta.url),'utf8').match(/__version__\s*=\s*"([^"]+)"/)[1];

export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(version) },
  build: {
    outDir: "dist/client",
  },
  optimizeDeps: {
    include: ["react", "react-dom/client"],
  },
  server: {
    host: "0.0.0.0",
    allowedHosts: ["terminal.local"],
    proxy: {
      "/api": "http://127.0.0.1:8765",
      "/ws": { target: "ws://127.0.0.1:8765", ws: true },
    },
    warmup: {
      clientFiles: ["./src/main.jsx"],
    },
  },
  plugins: [react(),{name:'app-build-version',generateBundle(){this.emitFile({type:'asset',fileName:'build-info.json',source:JSON.stringify({version})});}}],
});
