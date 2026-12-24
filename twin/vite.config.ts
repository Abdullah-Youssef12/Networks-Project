import react from "@vitejs/plugin-react";
import {defineConfig} from "vite";

// The build is committed to operator/twin so the demo laptop needs no Node or internet.
export default defineConfig({
  base: "/twin/",
  plugins: [react()],
  build: {outDir: "../operator/twin", emptyOutDir: true, chunkSizeWarningLimit: 1600},
});
