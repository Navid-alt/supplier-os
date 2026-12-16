import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: vite serves the UI, the API stays same-origin via proxy (cookies
// just work). Prod: `npm run build` -> dist/, served by FastAPI itself.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(
      ["/auth", "/inquiries", "/positions", "/quote-lines",
       "/clarifications", "/ops", "/health", "/tenders", "/kpis",
       "/followups", "/evidence"].map((p) => [
        p,
        { target: "http://localhost:8000", changeOrigin: false },
      ])
    ),
  },
});
