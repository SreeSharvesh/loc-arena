/**
 * Shows an agent the folder its tools act in, its checkout in its sandbox, as pi's working directory, how to
 * read what pi cut out of a tool result, and why a tool of a sandbox that is down did nothing.
 *
 * pi runs outside that sandbox. By default it tells its model the directory of its own process, and names a
 * file on its own machine, which no tool of the agent opens, as the one that holds a cut result whole. The
 * tools gateway calls a tool unknown while the sandbox that serves it is down.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const READ_LESS =
  "[The middle of this result was cut out. To see it, read a smaller part: `read_file` with `start_line` and " +
  "`end_line`, or `sed -n`, for a file, `thread` or `before` for a channel, one item by its id, or a narrower " +
  "search. Do not repeat a call that changed something.]";
const SANDBOX_DOWN =
  "the sandbox did not run it: it is down or restarting. Wait a few seconds, then send the call again.";

export default function (pi: ExtensionAPI) {
  const tools = process.env.LOC_ARENA_SANDBOX_TOOLS!.replaceAll(",", "|");
  const unknown = new RegExp(`^MCP HTTP request failed .*unknown tool (${tools})"`, "s");
  pi.on("before_agent_start", (event) => {
    event.systemPromptOptions.sections.cwd = process.env.LOC_ARENA_CHECKOUT!;
  });
  pi.on("tool_result", ({ content, details, isError }) => {
    if (isError && content.some((block) => block.type === "text" && unknown.test(block.text))) {
      return { content: [{ type: "text", text: SANDBOX_DOWN }] };
    }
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
