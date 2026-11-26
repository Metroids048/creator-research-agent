// Pass the frozen model input inside Node to avoid Linux argument limits.
import { readFileSync, realpathSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [launcher, ...args] = process.argv.slice(2);
const entry = realpathSync(launcher);
const prompt = readFileSync(0, "utf8");
process.env.OPENCLAW_NO_RESPAWN = "1";
process.argv = [process.execPath, entry, ...args, "--prompt", prompt];
await import(pathToFileURL(entry).href);
