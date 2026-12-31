/**
 * Has pi send a model call again when its provider fails in the middle of the response, as it does for a provider
 * that is out.
 *
 * pi tells by an error's words whether to send the call again, and gives up on words it does not know, which a
 * provider's own often are. It knows "server error". What a content filter stopped would be stopped again, and a
 * call the provider refused from the start never comes to a response: pi alone decides on that one.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  let responding = false;
  pi.on("after_provider_response", () => {
    responding = true;
  });
  pi.on("message_end", ({ message }) => {
    if (message.role !== "assistant") return;
    const brokeOff = responding && message.stopReason === "error" && message.rawStopReason !== "content_filter";
    responding = false;
    if (brokeOff) return { message: { ...message, errorMessage: `${message.errorMessage} (server error)` } };
  });
}
