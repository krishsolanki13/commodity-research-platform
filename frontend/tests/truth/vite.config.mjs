import { defineConfig, mergeConfig } from 'vite'
import base from '../../vite.config.ts'

/** The application as it is, in front of the API on the seeded store. */
export default mergeConfig(
  base,
  defineConfig({
    server: {
      port: Number(process.env.TRUTH_WEB_PORT),
      strictPort: true,
      proxy: { '/api': { target: `http://127.0.0.1:${process.env.TRUTH_API_PORT}` } },
    },
  })
)
