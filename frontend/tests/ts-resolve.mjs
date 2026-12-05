// Test-only loader: lets Node run the app's .ts files directly (Node >= 22.18 strips types).
// Resolves what the bundler resolves: extensionless relative imports ("./types" -> "./types.ts")
// and the "@/..." alias (tsconfig paths: "@/*" -> "./*", i.e. the frontend folder).
// Usage: node --import ./tests/ts-resolve.mjs --test 'tests/*.test.mjs'
import { register } from "node:module";
import { pathToFileURL } from "node:url";

const root = pathToFileURL(new URL("..", import.meta.url).pathname).href;

register(
  "data:text/javascript," +
    encodeURIComponent(`
const ROOT = ${JSON.stringify(root)};
export async function resolve(specifier, context, next) {
  if (specifier.startsWith("@/")) specifier = ROOT + specifier.slice(2);
  try {
    return await next(specifier, context);
  } catch (err) {
    const relative = specifier.startsWith(".") || specifier.startsWith("file:");
    if (relative && !/\\.[cm]?[jt]sx?$/.test(specifier)) return next(specifier + ".ts", context);
    throw err;
  }
}`),
  import.meta.url,
);
