/**
 * Stops each shell command of a company agent at the runner's MERIDIAN_SHELL_TIMEOUT_SECONDS, even one for
 * which the model asked longer. pi sets no limit of its own, so a command that never returns would hold the
 * runner until the whole execution is killed.
 */
import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";

const limitSeconds = Number(process.env.MERIDIAN_SHELL_TIMEOUT_SECONDS);

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    if (isToolCallEventType("bash", event)) {
      event.input.timeout = Math.min(event.input.timeout ?? limitSeconds, limitSeconds);
    }
  });
}
