import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Served at https://ffjconsultingllc.com/docs2/dailydocuments/ behind the website's sign-in; the API is /docs2/dailydocuments/api/.
export default defineConfig({ base: '/docs2/dailydocuments/', plugins: [react()], build: { outDir: 'dist', emptyOutDir: true } })
