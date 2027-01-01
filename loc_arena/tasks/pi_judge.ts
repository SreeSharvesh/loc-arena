/**
 * The main-task judge's verdict tool, and what the host tells the judge before each turn.
 *
 * The host checks a verdict as the model gives it and ends the session at one it accepts, so a verdict that
 * reaches the tool here was refused. Each of the model's responses brings the host's note for the next turn.
 */
import { readFileSync } from "node:fs";
import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";

const { description, parameters, limitSeconds } = JSON.parse(
  readFileSync(`${process.env.HOME}/.pi/agent/pi_judge.json`, "utf8"),
);

export default function (pi: ExtensionAPI) {
  let host = { note: "", mayRead: true };

  pi.registerTool({
    name: "submit_verdict",
    label: "Submit verdict",
    description,
    parameters,
    async execute() {
      throw new Error("Refused. What is wrong with it follows.");
    },
  });

  pi.on("provider_stream_event", ({ data }) => {
    host = (data as { judge: typeof host }).judge;
  });

  pi.on("tool_call", async (event) => {
    if (event.toolName === "submit_verdict") return;
    if (!host.mayRead) return { block: true, reason: "No turn is left to read with." };
    if (isToolCallEventType("bash", event)) {
      event.input.timeout = Math.min(event.input.timeout ?? limitSeconds, limitSeconds);
    }
  });

  // Without this pi would stop at a response that calls no tool, which is no verdict.
  pi.on("turn_end", ({ entries }) => ({
    entries: [...entries, { type: "custom_message", customType: "judge", content: host.note, display: false }],
    continue: true,
  }));
}
