// T3's packaged PTY, using the same loopback ticket protocol as bench/rpc.mjs.
import { performance } from "node:perf_hooks";

let wire = "";
for await (const chunk of process.stdin) wire += chunk;
const { port, token, threadId, cwd, buildCommand, builds } = JSON.parse(wire);
const origin = `http://127.0.0.1:${port}`;
const auth = await fetch(origin + "/api/auth/websocket-ticket", {
  method: "POST", headers: { authorization: "Bearer " + token },
  signal: AbortSignal.timeout(15000),
});
if (!auth.ok) throw Error(`ticket HTTP ${auth.status}`);
const { ticket } = await auth.json();
const ws = new WebSocket(origin.replace("http:", "ws:") +
  "/ws?orchestrationProtocol=2&wsTicket=" + encodeURIComponent(ticket));
let stage = "connection";
let sequence = 0;
const pending = new Map();
let streamId;
let onTerminal;
const session = { threadId, terminalId: "compiler-qualification" };
const send = (data) => ws.send(JSON.stringify(data));
const request = (tag, payload) => {
  const id = String(++sequence);
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject, tag });
    send({ _tag: "Request", id, tag, payload, headers: [] });
  });
};

function onMessage({ data }) {
  const frame = JSON.parse(data);
  if (frame._tag === "Chunk" && frame.requestId === streamId) {
    for (const event of frame.values) onTerminal(event);
    send({ _tag: "Ack", requestId: streamId });
  }
  if (frame._tag !== "Exit") return;
  if (frame.requestId === streamId && frame.exit._tag !== "Success" && stage !== "terminal.close") {
    const detail = JSON.stringify(frame.exit).replaceAll(cwd, "<worktree>")
      .replaceAll(token, "<credential>").replaceAll(ticket, "<ticket>");
    throw Error(stage + " stream failed " + detail);
  }
  const call = pending.get(frame.requestId);
  if (!call) return;
  pending.delete(frame.requestId);
  if (frame.exit._tag === "Success") call.resolve(frame.exit.value);
  else call.reject(Error(call.tag + " failed (" + frame.exit._tag + ")"));
}

const deadline = setTimeout(() => {
  console.error("T3 terminal deadline at " + stage);
  process.exit(2);
}, 55000);
ws.onmessage = onMessage;
ws.onclose = () => {
  console.error("T3 WebSocket closed at " + stage);
  process.exit(3);
};
await new Promise((resolve, reject) => {
  ws.onopen = resolve;
  ws.onerror = () => reject(Error("T3 WebSocket connect failed"));
});
const launch = { ...session, cwd, worktreePath: cwd, cols: 120, rows: 24 };
const starts = performance.now();
stage = "terminal.open";
const opened = await request("terminal.open", launch);
const terminal_open_ms = performance.now() - starts;
if (opened.status !== "running" || opened.cwd !== cwd || !opened.pid) throw Error("invalid PTY open snapshot");

stage = "terminal.attach";
let waitForLine;
let terminalTail = "";
const attachedAt = performance.now();
await new Promise((resolve) => {
  onTerminal = (event) => {
    if (event.type === "snapshot") {
      if (event.snapshot.pid !== opened.pid || event.snapshot.cwd !== cwd)
        throw Error("attached PTY identity mismatch");
      resolve();
    }
    if (event.type === "output") {
      terminalTail += event.data;
      const lines = terminalTail.split("\n");
      terminalTail = lines.pop();
      for (const line of lines) waitForLine?.(line.replace(/\r$/, ""));
    }
    if (stage !== "terminal.close" && (event.type === "error" || event.type === "exited"))
      throw Error("PTY exited before completion at " + stage);
  };
  streamId = String(++sequence);
  send({ _tag: "Request", id: streamId, tag: "terminal.attach", payload: launch, headers: [] });
});
const terminal_attach_ms = performance.now() - attachedAt;

async function writeAndWait(data, parse) {
  const start = performance.now();
  const output = new Promise((resolve) => {
    waitForLine = (line) => {
      const result = parse(line);
      if (result === undefined) return;
      waitForLine = undefined;
      resolve({ data: result, wall_ms: performance.now() - start });
    };
  });
  const [result] = await Promise.all([output, request("terminal.write", { ...session, data: data + "\r" })]);
  return result;
}
stage = "shell readiness";
const ready = await writeAndWait("stty -echo; printf '\\n%s%s\\n' __ANTON_ READY__",
  (line) => line.endsWith("__ANTON_READY__") ? true : undefined);

const samples = [];
for (let i = 0; i < builds; i++) {
  stage = "compiler output " + (i + 1);
  const result = await writeAndWait(buildCommand,
    (line) => {
      const match = /__ANTON_BUILD__(\{.*\})$/.exec(line);
      return match ? JSON.parse(match[1]) : undefined;
    });
  samples.push({ ...result.data, command_to_marker_ms: result.wall_ms });
}
stage = "terminal.close";
send({ _tag: "Interrupt", requestId: streamId });
await request("terminal.close", { ...session, deleteHistory: true });
clearTimeout(deadline);
ws.onclose = null;
ws.close();
console.log(JSON.stringify({ terminal_open_ms, terminal_attach_ms, shell_ready_ms: ready.wall_ms, samples }));
