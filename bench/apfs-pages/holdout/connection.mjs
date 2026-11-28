// stdin is private to the controller. The ticket, token and WebSocket URL are never logged.
import { createInterface } from "node:readline";
import { performance } from "node:perf_hooks";

const lines = createInterface({input: process.stdin})[Symbol.asyncIterator]();
const {port, token} = JSON.parse((await lines.next()).value);
const origin = "http://127.0.0.1:" + port;
const res = await fetch(origin + "/api/auth/websocket-ticket", {
  method: "POST", headers: {authorization: "Bearer " + token}
});
if (!res.ok) throw Error("ticket failed: " + res.status);
const {ticket} = await res.json();
const ws = new WebSocket(origin.replace("http:", "ws:") + "/ws?orchestrationProtocol=2&wsTicket=" + encodeURIComponent(ticket));
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
console.log(JSON.stringify({ready:true, pid:process.pid}));
let seq = 0;
for (;;) {
  const line = await lines.next();
  if (line.done) break;
  const {tag, payload} = JSON.parse(line.value);
  const id = String(++seq);
  const t0 = performance.now();
  const exit = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error("deadline " + tag)), 60000);
    ws.onmessage = ({data}) => {
      const frame = JSON.parse(data);
      if (frame._tag === "Exit" && frame.requestId === id) {
        clearTimeout(timer);
        resolve(frame.exit);
      }
    };
    ws.onclose = () => { clearTimeout(timer); reject(Error("closed " + tag)); };
    ws.send(JSON.stringify({_tag:"Request", id, tag, payload, headers:[]}));
  });
  console.log(JSON.stringify({id, wall_ms:performance.now()-t0, exit}));
}
ws.close();
