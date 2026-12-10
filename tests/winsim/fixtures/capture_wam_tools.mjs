// Capture windows-admin-mcp's tools/list in-process, from the fork's built dist/.
// Usage: node capture_wam_tools.mjs <wam_root> > wam_tools_list.json
// Lists tools only: it never sends tools/call, so no tool and no PowerShell runs.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.argv[2];
if (!root) {
  console.error("usage: node capture_wam_tools.mjs <wam_root>");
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
  wam_commit: "35b2c93",
  sdk: version("@modelcontextprotocol/sdk"),
  zod: version("zod"),
  tools,
};
process.stdout.write(JSON.stringify(out, null, 2) + "\n");

await client.close();
await server.close();
