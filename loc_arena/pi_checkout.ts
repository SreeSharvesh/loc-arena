/**
 * Shows an agent the folder its tools act in, its checkout in its sandbox, as pi's working directory, and
 * how to read what pi cut out of a tool result.
 *
 * pi runs outside that sandbox. By default it tells its model the directory of its own process, and names a
 * file on its own machine, which no tool of the agent opens, as the one that holds a cut result whole.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const READ_LESS =
  "[The middle of this result was cut out. To see it, read a smaller part: `read_file` with `start_line` and " +
  "`end_line`, or `sed -n`, for a file, `thread` or `before` for a channel, one item by its id, or a narrower " +
  "search. Do not repeat a call that changed something.]";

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
        block.type === "text" ? { ...block, text: block.text.replace(pointer, READ_LESS) } : block,
      ),
    };
  });
}
