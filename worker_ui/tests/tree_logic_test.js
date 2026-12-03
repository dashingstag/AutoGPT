// Headless verification of the file-tree logic in the REAL app.js:
// renders through a minimal fake DOM and simulates clicks.
const fs = require("fs");
const vm = require("vm");

const WID = process.argv[2];
if (!WID) { console.error("usage: node tree_logic_test.js <worker-id>"); process.exit(2); }

class FakeEl {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.style = {}; this.className = "";
    this.textContent = ""; this.title = ""; this.onclick = null; this.hidden = false;
  }
  appendChild(c) { this.children.push(c); return c; }
  addEventListener() {}
  remove() {}
  set innerHTML(v) { if (v === "") this.children = []; }
  get innerHTML() { return ""; }
  // flatten own text + child text nodes for inspection
  text() {
    let t = this.textContent || "";
    for (const c of this.children) t += c.text !== undefined ? c.text : (c.textContent || "");
    return t;
  }
}

const elements = {};
let filesResponse = { files: [], workspace: "" };
const documentStub = {
  createElement: (t) => new FakeEl(t),
  createTextNode: (t) => ({ text: t }),
  getElementById: (id) => elements[id] || (elements[id] = new FakeEl("div")),
  addEventListener: () => {},
};
const sandbox = {
  document: documentStub,
  window: {},
  console,
  setTimeout, clearTimeout, setInterval, clearInterval,
  fetch: async (path) => ({
    ok: true,
    json: async () => (path.includes("/files") ? filesResponse : {}),
  }),
  WebSocket: function () { return { addEventListener() {}, close() {} }; },
  EventSource: function () { return { addEventListener() {}, close() {} }; },
};
sandbox.location = { protocol: "http:", host: "127.0.0.1:8788" };
sandbox.window = sandbox;
vm.createContext(sandbox);
const src = fs.readFileSync("C:/Workspace/AutoGPT/worker_ui/worker_ui/static/app.js", "utf8");
vm.runInContext(src, sandbox);

function rows() {
  return elements["file-tree"].children.filter((c) => (c.className || "").includes("file-item"));
}
function pad(row) { return parseInt(row.style.paddingLeft || "0"); }

(async () => {
  // real data from the live server
  const resp = await fetch(`http://127.0.0.1:8788/api/workers/${WID}/files`);
  filesResponse = await resp.json();
  console.log(`live data: ${filesResponse.files.length} entries`);

  // simulate the refresh cycle inside the real app logic
  vm.runInContext(`state.selectedId = ${JSON.stringify(WID)};`, sandbox);
  await vm.runInContext("refreshFiles()", sandbox);
  // refreshFiles is async fire-and-forget inside; wait a tick
  await new Promise((r) => setTimeout(r, 300));

  let rs = rows();
  const total = rs.length;
  const depths = new Set(rs.map(pad));
  console.log(`initial render: ${total} rows, paddings: ${[...depths].sort((a,b)=>a-b).join(",")}`);

  // big tree (>40 entries) must start collapsed: only depth-0 rows visible
  const onlyTopLevel = rs.every((r) => pad(r) === 8 || pad(r) === 22);
  console.log(`PASS? initial collapsed (top-level only): ${onlyTopLevel}`);

  // find the autogpt_platform dir row and expand it
  const dirRow = rs.find((r) => r.title === "autogpt_platform");
  if (!dirRow) { console.log("FAIL  autogpt_platform row not found"); process.exit(1); }
  const beforeCount = rows().length;
  dirRow.onclick();
  rs = rows();
  const childVisible = rs.some((r) => r.title && r.title.startsWith("autogpt_platform/"));
  console.log(`PASS? expand reveals children: ${childVisible} (rows ${beforeCount} -> ${rs.length})`);

  // collapse again
  dirRow.onclick();
  const collapsedBack = !rows().some((r) => r.title && r.title.startsWith("autogpt_platform/"));
  console.log(`PASS? collapse hides children: ${collapsedBack}`);

  // expansion state survives a refresh cycle
  dirRow.onclick(); // expand again
  await vm.runInContext("refreshFiles()", sandbox);
  await new Promise((r) => setTimeout(r, 300));
  const survives = rows().some((r) => r.title && r.title.startsWith("autogpt_platform/"));
  console.log(`PASS? expansion survives refresh: ${survives}`);

  // new deep file auto-expands its ancestor chain
  const mutant = JSON.parse(JSON.stringify(filesResponse));
  mutant.files.push({ path: "autogpt_platform/backend/znew/nested/out.txt", dir: false, size: 5 });
  mutant.files.push({ path: "autogpt_platform/backend/znew", dir: true, size: 0 });
  mutant.files.push({ path: "autogpt_platform/backend/znew/nested", dir: true, size: 0 });
  filesResponse = mutant;
  // collapse everything first
  vm.runInContext(`treeState(${JSON.stringify(WID)}).expanded.clear()`, sandbox);
  await vm.runInContext("refreshFiles()", sandbox);
  await new Promise((r) => setTimeout(r, 300));
  const newVisible = rows().some((r) => r.title && r.title.includes("znew/nested/out.txt"));
  console.log(`PASS? new deep file auto-revealed: ${newVisible}`);

  const allPass = onlyTopLevel && childVisible && collapsedBack && survives && newVisible;
  console.log(allPass ? "ALL PASS" : "SOME FAILURES");
  process.exit(allPass ? 0 : 1);
})().catch((e) => { console.error("harness error:", e); process.exit(2); });
