const fs = require("fs");
const vm = require("vm");
class FakeEl {
  constructor(){ this.children=[]; this.style={}; this.className=""; this.textContent=""; this.title=""; this.hidden=false; }
  appendChild(c){ this.children.push(c); return c; }
  addEventListener(){}
  remove(){}
  set innerHTML(v){ if(v==="") this.children=[]; }
  get innerHTML(){ return ""; }
  querySelector(){ return null; }
}
const elements = {};
const sandbox = {
  document: { createElement: () => new FakeEl(), createTextNode: (t)=>({text:t}), getElementById: (id) => elements[id] || (elements[id] = new FakeEl()), addEventListener(){} },
  console, setTimeout, clearTimeout, setInterval, clearInterval,
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  WebSocket: function(){ return { addEventListener(){}, close(){} }; },
};
sandbox.location = { protocol: "http:", host: "x" };
sandbox.window = sandbox;
vm.createContext(sandbox);
try {
  vm.runInContext(fs.readFileSync("C:/Workspace/AutoGPT/worker_ui/worker_ui/static/app.js", "utf8"), sandbox);
  vm.runInContext(`
    state.selectedId = "w1";
    renderTermEvent({worker_id:"w1", kind:"term_cmd", text:"git status"});
    renderTermEvent({worker_id:"w1", kind:"term_out", text:"line1; "});
    renderTermEvent({worker_id:"w1", kind:"term_out", text:"line2; "});
    renderTermEvent({worker_id:"w1", kind:"term_end", text:"exit code 0", ok:true});
    renderTermEvent({worker_id:"w1", kind:"term_end", text:"exit code 3", ok:false});
    renderTermEvent({worker_id:"w2", kind:"term_cmd", text:"other worker must not render"});
  `, sandbox);
  const rows = elements["term-body"].children;
  console.log("term rows:", rows.length, rows.map(r => r.className).join(" | "));
  rows.forEach((r, i) => console.log(i, JSON.stringify(r.className), JSON.stringify(r.textContent)));
  const ok = rows.length === 4
    && rows[0].className === "t-cmd" && rows[0].textContent === "$ git status"
    && rows[1].className === "t-out" && rows[1].textContent === "line1; line2; "
    && rows[2].className === "t-end"
    && rows[3].className === "t-end err";
  console.log(ok ? "TERMINAL RENDER PASS" : "TERMINAL RENDER FAIL");
  process.exit(ok ? 0 : 1);
} catch (e) { console.error("JS ERROR:", e.stack || e.message); process.exit(1); }
