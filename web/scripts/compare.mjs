// Fails when the committed generated API types differ from a fresh generation (CI drift check).
import { readFileSync, rmSync } from "node:fs";
const [committed, fresh] = process.argv.slice(2);
const same = readFileSync(committed, "utf8") === readFileSync(fresh, "utf8");
rmSync(fresh);
if (!same) {
  console.error(`${committed} is stale; run: npm run api:types`);
  process.exit(1);
}
