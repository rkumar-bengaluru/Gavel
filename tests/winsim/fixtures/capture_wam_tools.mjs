// Capture windows-admin-mcp's tools/list in-process, from the fork's built dist/.
// Usage: node capture_wam_tools.mjs <wam_root> <expected_commit> > wam_tools_list.json
// Lists tools only: it never sends tools/call, so no tool and no PowerShell runs.
// It refuses a checkout whose HEAD is not <expected_commit> (7 to 40 hex) or whose tree is dirty (untracked *.jsonl
// audit files aside), and records the commit it read from git, never a hard-coded one.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [root, expected] = process.argv.slice(2);
if (!root || !/^[0-9a-f]{7,40}$/.test(expected ?? "")) {
  console.error("usage: node capture_wam_tools.mjs <wam_root> <expected_commit>");
  process.exit(2);
}
const git = (...args) => execFileSync("git", ["-C", root, ...args], { encoding: "utf-8" });
const head = git("rev-parse", "HEAD").trim();
if (!head.startsWith(expected)) {
  console.error(`refused: HEAD ${head} is not ${expected}`);
  process.exit(2);
}
const dirty = git("status", "--porcelain", "-z")
  .split("\0")
  .filter((e) => e && !(e.startsWith("?? ") && e.endsWith(".jsonl")));
if (dirty.length) {
  console.error(`refused: dirty: ${dirty.join(", ")}`);
  process.exit(2);
}
const at = (rel) => pathToFileURL(resolve(root, rel)).href;
const sdk = "node_modules/@modelcontextprotocol/sdk";
const version = (pkg) =>
  JSON.parse(readFileSync(resolve(root, "node_modules", pkg, "package.json"), "utf-8")).version;

const { McpServer } = await import(at(`${sdk}/dist/esm/server/mcp.js`));
const { Client } = await import(at(`${sdk}/dist/esm/client/index.js`));
const { InMemoryTransport } = await import(at(`${sdk}/dist/esm/inMemory.js`));
const { registerServicesModule } = await import(at("dist/modules/services/index.js"));
const { registerSafetyModule } = await import(at("dist/modules/safety/index.js"));

const server = new McpServer({ name: "windows-admin-mcp", version: "1.1.0" });
registerServicesModule(server);
registerSafetyModule(server);

const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
const client = new Client({ name: "gavel-capture", version: "0.0.0" });
await server.connect(serverTransport);
await client.connect(clientTransport);

const { tools } = await client.listTools();
const out = {
  wam_commit: head.slice(0, 7), // the short form the manifests' server_pin uses
  sdk: version("@modelcontextprotocol/sdk"),
  zod: version("zod"),
  tools,
};
process.stdout.write(JSON.stringify(out, null, 2) + "\n");

await client.close();
await server.close();
