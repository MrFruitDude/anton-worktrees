import {execFile} from "node:child_process";
import {appendFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {promisify} from "node:util";

const invoke = promisify(execFile);
const helper = fileURLToPath(new URL("./bootstrap_index.py", import.meta.url));

export async function appMonitorPrepare(staged, entry) {
  if (process.env.T3_BENCH_FSMN !== "witness") return;
  let result;
  try {
    const run = await invoke("/opt/homebrew/bin/python3", [
      helper, "--prepare", staged, entry, process.env.T3_BENCH_WITNESS_ROOT,
    ]);
    result = JSON.parse(run.stdout);
  } catch (error) {
    result = {prepared: false, reason: String(error)};
  }
  appendFileSync(process.env.T3_BENCH_FSMN_LOG + ".warm", JSON.stringify(result) + "\n");
}

export async function appMonitorHandoff(worktree, index, entry) {
  let result = {installed: false};
  if (process.env.T3_BENCH_FSMN !== "0") {
    try {
      const arguments_ = [helper, worktree, index];
      if (entry && process.env.T3_BENCH_FSMN === "witness") arguments_.push(entry);
      const run = await invoke("/opt/homebrew/bin/python3", arguments_);
      result = JSON.parse(run.stdout);
    } catch (error) {
      result = {installed: false, reason: String(error)};
    }
  }
  appendFileSync(process.env.T3_BENCH_FSMN_LOG, JSON.stringify({worktree, ...result}) + "\n");
  return result.installed === true;
}
