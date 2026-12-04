import type { ChatMessage, ServerEvent } from "./types";

/** Apply one server event to the streaming assistant message. */
export function applyEvent(message: ChatMessage, event: ServerEvent): ChatMessage {
  switch (event.event) {
    case "token":
      return { ...message, content: message.content + event.data.text };
    case "stage":
      return { ...message, stages: [...(message.stages ?? []), event.data] };
    case "tool":
      return { ...message, stages: [...(message.stages ?? []), { stage: "tool", label: "Running the extraction pipeline" }] };
    case "notice":
    case "batch_notice":
      return { ...message, notices: [...(message.notices ?? []), event.data.message] };
    case "batch_error":
      return { ...message, notices: [...(message.notices ?? []), `A record failed: ${event.data.message}`] };
    case "result":
      return { ...message, results: [...message.results, event.data.result] };
    case "batch": {
      const batch = event.data.batch;
      const others = message.batches.filter((b) => b.id !== batch.id);
      return { ...message, batches: [...others, { ...message.batches.find((b) => b.id === batch.id), ...batch }] };
    }
    case "question":
      return { ...message, question: event.data.question };
    case "error":
      return { ...message, error: event.data.message };
    case "assistant_message":
      return { ...message, id: event.data.id };
    default:
      return message;
  }
}
