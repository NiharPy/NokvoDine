import { DefaultChatTransport, type UIMessage } from "ai";

import type { Coords } from "@/lib/dine/places";

/**
 * Talks to FastAPI's `POST /api/chat`, which already speaks the AI SDK
 * UI-message-stream protocol (see backend/app/chat/api.py).
 *
 * THREE ADAPTATIONS, all here rather than in the backend.
 *
 * 1. BODY SHAPE. The SDK posts `UIMessage`s — `{id, role, parts: [...]}` —
 *    while `ChatRequest` in the backend takes `{role, content}`. Reshaping
 *    here keeps the backend contract stable for every other caller; changing
 *    the endpoint to match a frontend library's internal shape would be the
 *    tail wagging the dog, and `/api/chat` is consumed by more than this page.
 *
 * 2. CREDENTIALS. The session is an httpOnly cookie on a different origin
 *    (:3000 -> :8000), so it is not attached without `credentials: "include"`.
 *    `cors_origins` in backend/app/core/config.py must list this origin, and
 *    `allow_credentials` must be on, or the browser drops the response.
 *
 * 3. FAILURE KIND. The SDK's default fetch turns every non-2xx into one opaque
 *    `Error`, so a dead backend and a refused request arrive identically and
 *    the UI can only shrug at both. `chatFetch` classifies before the SDK sees
 *    it, and lifts FastAPI's `detail` out of the body so a 429 reads as the
 *    sentence the backend wrote rather than as a status code.
 *
 *    `credentials: "include"` is kept even though `/api/chat` is now public
 *    (README §31): the cookie is simply ignored, and dropping it would mean
 *    changing this again the day any authenticated chat surface appears.
 *
 * Protocol conformance was checked against the installed `ai` package with
 * `uiMessageChunkSchema`: every event the backend emits (`start`,
 * `data-routing`, `text-start`, `text-delta`, `text-end`, `data-served`,
 * `finish`, `error`) validates, so the v5-era emitter is wire-compatible with
 * the v6 client. That resolves the warning left in the backend module's
 * docstring on 2026-08-17.
 */

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type DineErrorKind = "offline" | "server";

export class DineChatError extends Error {
  readonly kind: DineErrorKind;

  constructor(kind: DineErrorKind, message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "DineChatError";
    this.kind = kind;
  }
}

/** Flatten a UIMessage's parts into the plain string the backend expects. */
function textOf(message: UIMessage): string {
  return message.parts
    .filter((part) => part.type === "text")
    .map((part) => (part as { text: string }).text)
    .join("");
}

async function chatFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (cause) {
    // An abort is the diner pressing stop, not a failure. Rethrowing it
    // unchanged is what lets `useChat` recognise it and stay quiet.
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new DineChatError(
      "offline",
      "Can't reach the kitchen. Check that the backend is running on port 8000.",
      { cause },
    );
  }

  if (response.ok) return response;

  // FastAPI puts the reason in `detail`; it is shown as-is rather than
  // swallowed, because the 429 from the public rate limit is already a
  // sentence written for a diner and nothing here can improve on it.
  const detail = await response
    .clone()
    .json()
    .then((body: { detail?: string }) => body?.detail)
    .catch(() => undefined);

  throw new DineChatError(
    "server",
    detail ?? `The assistant is unavailable (HTTP ${response.status}).`,
  );
}

/**
 * A new transport is built whenever `coords` changes, and that is safe rather
 * than merely tolerable: `useChat` stores whatever it was last given in a ref
 * and resolves it at send time, so replacing the object between turns rebinds
 * the next request without disturbing the thread. Late-binding it by hand —
 * passing a getter that reads a ref — would duplicate machinery the SDK
 * already has, and the React Compiler rejects reading a ref during render.
 */
export function dineTransport(coords: Coords | undefined) {
  return new DefaultChatTransport({
    api: `${API}/api/chat`,
    credentials: "include",
    fetch: chatFetch,
    prepareSendMessagesRequest: ({ messages }) => {
      return {
        body: {
          messages: messages.map((m) => ({
            role: m.role === "assistant" ? "assistant" : "user",
            content: textOf(m),
          })),
          // Sent only once granted, and stored nowhere: `/api/chat` is
          // stateless, so this travels with one request, resolves one set of
          // distances, and is gone.
          ...(coords ? { lat: coords.lat, lng: coords.lng } : {}),
        },
      };
    },
  });
}

/**
 * Recover the failure kind from whatever `useChat` hands back.
 *
 * The `instanceof` path is the one that normally fires. The string fallback
 * exists because the SDK is free to wrap a transport error on its way to
 * `error`, and losing the 401 to a rewrap would put a signed-out diner back in
 * front of a generic "something went wrong".
 */
export function describeError(error: Error): {
  kind: DineErrorKind;
  message: string;
} {
  if (error instanceof DineChatError) {
    return { kind: error.kind, message: error.message };
  }
  const text = error.message ?? "";
  if (/failed to fetch|networkerror|load failed/i.test(text)) {
    return {
      kind: "offline",
      message:
        "Can't reach the kitchen. Check that the backend is running on port 8000.",
    };
  }
  return { kind: "server", message: text || "Something went wrong." };
}

/** The shape backend/app/chat/api.py puts on its first data event. */
export type RoutingData = {
  intent?: string;
  model?: string;
  confidence?: number;
  latency_ms?: number;
  complexity?: string;
  source?: string;
  language?: string;
};

/**
 * The tappable answers, when the reply asked the diner something.
 *
 * Emitted after `text-end` and omitted entirely when the model asked nothing,
 * so an absent part means "no question was asked", not "options failed".
 */
export type OptionsData = {
  options?: string[];
  style?: "buttons" | "list";
};

/**
 * A request for the diner's delivery address, rendered as a form.
 *
 * Carries no payload: the field list belongs to the client, and a model
 * choosing the fields is a model inventing a form. The part's presence IS the
 * signal.
 */
export type AddressRequest = Record<string, never>;

/**
 * The kitchens found for this answer, streamed before the first token.
 *
 * The type itself lives in `lib/dine/places.ts` beside the client that
 * re-fetches it. Re-exported here so a caller reading the wire protocol finds
 * every part of it in one file, as it does for options and routing.
 */
export type { PlacesData } from "@/lib/dine/places";

/** …and on its last one, once a deployment has actually answered. */
export type ServedData = {
  served_by?: string;
  deployment?: string;
  fell_back?: boolean;
};
