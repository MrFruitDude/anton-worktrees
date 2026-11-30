import { createInterface } from "node:readline";

const lines = createInterface({input: process.stdin})[Symbol.asyncIterator]();
const {debugPort, pairing, startupTimeoutMs} = JSON.parse((await lines.next()).value);
const tabs = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
const page = tabs.find(tab => tab.type === "page");
if (!page) throw Error("Chrome page unavailable");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let seq = 0;
const waiting = new Map();
ws.onmessage = event => {
  const data = JSON.parse(event.data);
  if (waiting.has(data.id)) {
    const callback = waiting.get(data.id);
    waiting.delete(data.id);
    callback(data);
  }
};
function cdp(method, params, timeoutMs = 16000) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    const timeout = setTimeout(() => reject(Error("CDP timeout: " + method)), timeoutMs);
    waiting.set(id, data => {
      clearTimeout(timeout);
      if (data.error) reject(Error(data.error.message));
      else resolve(data.result);
    });
    ws.send(JSON.stringify({id, method, params}));
  });
}
await cdp("Page.navigate", {url: pairing}, startupTimeoutMs);
const deadline = Date.now() + (startupTimeoutMs ?? 14000);
let ready = false;
while (Date.now() < deadline && !ready) {
  try {
    const reply = await cdp("Runtime.evaluate", {
      expression:'location.pathname !== "/pair" && document.body?.innerText.includes("Synthetic thread 0")',
      returnByValue:true,
    });
    ready = reply.result.value === true;
  } catch (error) {
    if (!String(error).includes("navigated")) throw error;
  }
  if (!ready) await new Promise(resolve => setTimeout(resolve,75));
}
if (!ready) {
  const info = await cdp("Runtime.evaluate", {
    expression:'({path:location.pathname, text:document.body?.innerText.slice(0,400)})', returnByValue:true,
  });
  throw Error("Sidebar did not load: " + JSON.stringify(info.result.value));
}
console.log(JSON.stringify({ready: true}));
function click(number, index) {
  return new Promise(resolve => {
    const title = "Synthetic thread " + number;
    const marker = "Fixture transcript " + number + " message " + String(index).padStart(4,"0");
    const deadline = performance.now() + 12000;
    const visible = element => {
      const box = element.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && box.bottom > 0 &&
        box.top < innerHeight && getComputedStyle(element).visibility === "visible";
    };
    const exact = text => [...document.querySelectorAll("body *")].find(element =>
      element.childElementCount === 0 && element.textContent.trim() === text && visible(element));
    function locate() {
      const label = exact(title);
      if (!label) {
        if (performance.now() < deadline) return requestAnimationFrame(locate);
        return resolve({error:"Missing sidebar label", body:document.body.innerText.slice(0, 600)});
      }
      const row = label.closest("a,button,[role=button]");
      if (!row) return resolve({error:"Sidebar label has no clickable ancestor"});
      if (location.pathname.endsWith("/fixture-" + number)) return resolve({error:"Thread already open"});
      const start = performance.now();
      row.click();
      function check() {
        const now = performance.now();
        if (exact(marker) && location.pathname.endsWith("/fixture-" + number)) {
          return resolve({ms:now-start, start_epoch_ms:performance.timeOrigin+start,
            end_epoch_ms:performance.timeOrigin+now, path:location.pathname, marker});
        }
        if (now < deadline) return requestAnimationFrame(check);
        return resolve({error:"Transcript or URL missing", path:location.pathname});
      }
      requestAnimationFrame(check);
    }
    locate();
  });
}
for (;;) {
  const line = await lines.next();
  if (line.done) break;
  const [number, index] = JSON.parse(line.value);
  const result = await cdp("Runtime.evaluate", {
    expression:`(${click.toString()})(${number},${index})`, awaitPromise:true, returnByValue:true
  });
  console.log(JSON.stringify(result.result.value ?? {error:"CDP evaluation failed"}));
}
ws.close();
