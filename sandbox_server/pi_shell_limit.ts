/**
 * pi's shell limit on a Meridian runner: every shell command of an execution is stopped after the runner's
 * LOC_ARENA_SHELL_TIMEOUT_SECONDS, however long the model asked for.
 *
 * pi gives a command no time limit unless the model asks for one, so a command that never returns would hold its
 * runner until the whole run is killed.
 */
import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";

const limitSeconds = Number(process.env.LOC_ARENA_SHELL_TIMEOUT_SECONDS);

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    if (isToolCallEventType("bash", event)) {
      event.input.timeout = Math.min(event.input.timeout ?? limitSeconds, limitSeconds);
    }
  });
}
