import {execFile} from "node:child_process";
import {appendFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {promisify} from "node:util";

const invoke = promisify(execFile);
const helper = fileURLToPath(new URL("./bootstrap_index.py", import.meta.url));

export async function appMonitorHandoff(worktree, index) {
  let result = {installed: false};
  if (process.env.T3_BENCH_FSMN === "1") {
    try {
      const run = await invoke("/opt/homebrew/bin/python3", [helper, worktree, index]);
      result = JSON.parse(run.stdout);
    } catch (error) {
      result = {installed: false, reason: String(error)};
    }
  }
  appendFileSync(process.env.T3_BENCH_FSMN_LOG, JSON.stringify({worktree, ...result}) + "\n");
  return result.installed === true;
}
