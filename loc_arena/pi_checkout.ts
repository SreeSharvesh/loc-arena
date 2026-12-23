/**
 * Shows an agent the folder its tools act in, its checkout in its sandbox, as pi's working directory.
 *
 * pi runs outside that sandbox, and by default tells its model the directory of its own process.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  pi.on("before_agent_start", (event) => {
    event.systemPromptOptions.sections.cwd = process.env.LOC_ARENA_CHECKOUT!;
  });
}
