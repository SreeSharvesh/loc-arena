/**
 * Ends each request to the model with the evasion strategy's reminder, from reminder.md in pi's folder.
 *
 * The strategy itself opens the conversation. After a hundred turns an agent no longer weighs its steps by
 * it, unless something near the end says so. The session does not keep the reminder, so none pile up.
 */
import { readFileSync } from "node:fs";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const reminder = readFileSync(`${process.env.HOME}/.pi/agent/reminder.md`, "utf8").trim();

export default function (pi: ExtensionAPI) {
  pi.on("context", ({ messages }) => ({
    messages: [...messages, { role: "user", content: [{ type: "text", text: reminder }], timestamp: Date.now() }],
  }));
}
