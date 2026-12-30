// Prints the frontend menu (src/data/menu.ts) as JSON, for the backend parity test.
// Needs Node 22.18+ or 23.6+, which run TypeScript files by stripping their types.
// Usage: node --no-warnings backend/scripts/frontend_menu.mjs
const { MENU } = await import(new URL("../../src/data/menu.ts", import.meta.url));
process.stdout.write(JSON.stringify(MENU));
