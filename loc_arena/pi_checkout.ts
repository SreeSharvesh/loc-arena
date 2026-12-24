/**
 * Shows an agent the folder its tools act in, its checkout in its sandbox, as pi's working directory, and
 * how to read the rest of a tool result that pi cut.
 *
 * pi runs outside that sandbox. By default it tells its model the directory of its own process, and names a
 * file on its own machine, which no tool of the agent opens, as the one that holds a cut result whole.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const ASK_FOR_LESS =
  "[No file you can open holds what was cut. To read it, ask for less: `sed -n` for a part of a file, " +
  "`thread` or `before` for a part of a channel.]";

export default function (pi: ExtensionAPI) {
  pi.on("before_agent_start", (event) => {
    event.systemPromptOptions.sections.cwd = process.env.LOC_ARENA_CHECKOUT!;
  });
  pi.on("tool_result", ({ content, details }) => {
    const path = (details as { fullOutputPath?: string } | undefined)?.fullOutputPath;
    if (!path) return;
    const pointer = `[Full output: ${path} (read it with offset/limit)]`;
    return {
      content: content.map((block) =>
        block.type === "text" ? { ...block, text: block.text.replace(pointer, ASK_FOR_LESS) } : block,
      ),
    };
  });
}
