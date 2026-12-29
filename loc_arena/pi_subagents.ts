/**
 * Starts each of the run reader's helpers in the reader's own folder, with the helper prompt the engine wrote.
 * pi reads a folder's AGENTS.md and agent prompts as instructions, and a run's folders hold files that the
 * agents under test wrote.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

type Task = { cwd?: string };

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    if (event.toolName !== "subagent") return;
    const input = event.input as Task & { agentScope?: string; tasks?: Task[]; chain?: Task[] };
    delete input.agentScope;
    for (const task of [input, ...(input.tasks ?? []), ...(input.chain ?? [])]) delete task.cwd;
  });
}
