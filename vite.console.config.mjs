import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";
import { fileURLToPath } from "url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  plugins: [react()],
  root: "src/console",
  base: "/",
  build: {
    outDir: path.resolve(__dirname, "console-dist"),
    emptyOutDir: true,
    rollupOptions: {
      input: path.resolve(__dirname, "src/console/index.html"),
    },
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
});
