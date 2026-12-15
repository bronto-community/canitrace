import { loadConfig } from "./src/config.mjs";
import { run } from "./src/service.mjs";

process.exitCode = await run(loadConfig(), process.stdout, process.stderr);
